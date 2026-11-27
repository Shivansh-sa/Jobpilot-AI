import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.profile import get_current_admin
from app.db.models import (
    Application,
    ApplicationStatus,
    EmailStatus,
    MasterProfile,
    OutreachEmail,
)
from app.db.session import get_db
from app.schemas.profile import Profile
from app.services.ai.outreach_writer import write_outreach_draft
from app.services.gmail.client import GmailClient, GmailError

router = APIRouter()

_DAILY_SEND_CAP = 15
_daily_send_lock = asyncio.Lock()
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class OutreachDraftRequest(BaseModel):
    application_id: uuid.UUID
    hr_name: str = Field(min_length=1, max_length=255)
    hr_role: Optional[str] = Field(default=None, max_length=255)
    hr_email: str = Field(min_length=3, max_length=255)
    source_verification: AnyHttpUrl

    @field_validator("hr_name")
    @classmethod
    def hr_name_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("hr_name must not be blank")
        return value

    @field_validator("hr_email")
    @classmethod
    def hr_email_must_be_valid(cls, value: str) -> str:
        value = value.strip()
        if not _EMAIL_PATTERN.fullmatch(value):
            raise ValueError("hr_email must be a valid email address")
        return value


class OutreachRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    hr_name: Optional[str]
    hr_role: Optional[str]
    hr_email: Optional[str]
    source_verification: Optional[str]
    gmail_draft_id: Optional[str]
    gmail_message_id: Optional[str]
    subject: Optional[str]
    body_text: Optional[str]
    email_status: str
    sent_at: Optional[datetime]


async def _load_outreach(
    session: AsyncSession,
    outreach_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> OutreachEmail:
    statement = (
        select(OutreachEmail)
        .options(selectinload(OutreachEmail.application))
        .where(OutreachEmail.id == outreach_id)
    )
    if for_update:
        statement = statement.with_for_update()
    outreach = await session.scalar(statement)
    if outreach is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Outreach email not found",
        )
    return outreach


@router.post("/outreach/draft", response_model=OutreachRead)
async def create_outreach_draft(
    payload: OutreachDraftRequest,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> OutreachRead:
    application = await session.scalar(
        select(Application)
        .options(
            selectinload(Application.job),
            selectinload(Application.analysis),
        )
        .where(Application.id == payload.application_id)
    )
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        )
    profile = await session.get(MasterProfile, application.analysis.profile_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The analysis profile is unavailable",
        )
    candidate = Profile.model_validate(profile.parsed_json)
    known_skills = {skill.casefold(): skill for skill in candidate.skills}
    verified_skills = list(
        dict.fromkeys(
            known_skills[skill.casefold()]
            for skill in application.analysis.matched_skills
            if skill.casefold() in known_skills
        )
    )
    draft = await write_outreach_draft(
        profile=candidate,
        job=application.job,
        verified_skills=verified_skills,
        hr_name=payload.hr_name,
        hr_role=payload.hr_role,
    )

    gmail_draft_id = None
    gmail_client = GmailClient()
    if gmail_client.is_configured:
        try:
            gmail_draft = await gmail_client.create_draft(
                to=payload.hr_email,
                subject=draft.subject,
                body_text=draft.body_text,
            )
        except (GmailError, httpx.HTTPError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Gmail could not create the outreach draft",
            ) from exc
        gmail_draft_id = gmail_draft["id"]

    outreach = OutreachEmail(
        application_id=application.id,
        hr_name=payload.hr_name,
        hr_role=payload.hr_role,
        hr_email=payload.hr_email,
        source_verification=str(payload.source_verification),
        gmail_draft_id=gmail_draft_id,
        subject=draft.subject,
        body_text=draft.body_text,
        email_status=EmailStatus.DRAFT,
    )
    session.add(outreach)
    await session.commit()
    return OutreachRead.model_validate(outreach)


@router.post("/outreach/{outreach_id}/approve", response_model=OutreachRead)
async def approve_outreach_draft(
    outreach_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> OutreachRead:
    outreach = await _load_outreach(session, outreach_id, for_update=True)
    if outreach.email_status is not EmailStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only draft outreach emails can be approved",
        )
    outreach.email_status = EmailStatus.APPROVED
    await session.commit()
    return OutreachRead.model_validate(outreach)


@router.post("/outreach/{outreach_id}/send", response_model=OutreachRead)
async def send_outreach_email(
    outreach_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> OutreachRead:
    async with _daily_send_lock:
        outreach = await _load_outreach(session, outreach_id, for_update=True)
        if outreach.email_status is not EmailStatus.APPROVED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Outreach must be explicitly approved before sending",
            )
        if not outreach.gmail_draft_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No Gmail draft exists for this outreach email",
            )

        await session.scalar(
            select(MasterProfile.id)
            .where(MasterProfile.is_active.is_(True))
            .order_by(MasterProfile.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        sent_count = (
            await session.scalar(
                select(func.count())
                .select_from(OutreachEmail)
                .where(
                    OutreachEmail.email_status == EmailStatus.SENT,
                    OutreachEmail.sent_at >= cutoff,
                )
            )
            or 0
        )
        if sent_count >= _DAILY_SEND_CAP:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="The daily outreach limit of 15 sent emails has been reached",
            )

        gmail_client = GmailClient()
        if not gmail_client.is_configured:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Gmail OAuth2 credentials are not configured",
            )
        try:
            sent_message = await gmail_client.send_draft(outreach.gmail_draft_id)
        except (GmailError, httpx.HTTPError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Gmail could not send the approved outreach draft",
            ) from exc
        outreach.gmail_message_id = sent_message["id"]
        outreach.email_status = EmailStatus.SENT
        outreach.sent_at = datetime.now(timezone.utc)
        if outreach.application.status is ApplicationStatus.APPLIED:
            outreach.application.status = ApplicationStatus.HR_CONTACTED
        await session.commit()
        return OutreachRead.model_validate(outreach)
