import asyncio
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.profile import get_current_admin
from app.db.models import (
    Application,
    ApplicationStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
)
from app.db.session import get_db
from app.schemas.ai_outputs import TailoredDocumentResult
from app.schemas.profile import Profile
from app.services.ai.doc_generator import generate_tailored_document
from app.services.documents.pdf_builder import build_resume_pdf

router = APIRouter()

_POST_APPLICATION_STATES = {
    ApplicationStatus.APPLIED,
    ApplicationStatus.HR_CONTACTED,
    ApplicationStatus.INTERVIEW,
    ApplicationStatus.APPLICATION_FAILED,
    ApplicationStatus.REJECTED,
    ApplicationStatus.SELECTED,
    ApplicationStatus.WITHDRAWN,
}
_PROGRESS_TRANSITIONS = {
    ApplicationStatus.APPLIED: {
        ApplicationStatus.APPLICATION_FAILED,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.REJECTED,
        ApplicationStatus.SELECTED,
        ApplicationStatus.WITHDRAWN,
    },
    ApplicationStatus.HR_CONTACTED: {
        ApplicationStatus.APPLICATION_FAILED,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.REJECTED,
        ApplicationStatus.SELECTED,
        ApplicationStatus.WITHDRAWN,
    },
    ApplicationStatus.INTERVIEW: {
        ApplicationStatus.REJECTED,
        ApplicationStatus.SELECTED,
        ApplicationStatus.WITHDRAWN,
    },
}


class ApplicationRead(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    job_title: str
    company_name: str
    match_score: int
    status: str
    resume_version_path: Optional[str] = None
    cover_letter_text: Optional[str] = None
    confirmation_reference: Optional[str] = None
    applied_at: Optional[datetime] = None
    follow_up_date: Optional[date] = None
    notes: Optional[str] = None


class ApplicationListResponse(BaseModel):
    total: int
    items: list[ApplicationRead]


class ApplicationApproval(BaseModel):
    confirmation_reference: str = Field(min_length=1, max_length=255)

    @field_validator("confirmation_reference")
    @classmethod
    def confirmation_reference_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("confirmation_reference must not be blank")
        return value


class ApplicationProgressUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Optional[ApplicationStatus] = None
    notes: Optional[str] = None
    follow_up_date: Optional[date] = None


async def _load_application(
    session: AsyncSession,
    application_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Application:
    statement = (
        select(Application)
        .options(
            selectinload(Application.job),
            selectinload(Application.analysis),
        )
        .where(Application.id == application_id)
    )
    if for_update:
        statement = statement.with_for_update()
    application = await session.scalar(statement)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        )
    return application


def _to_application_read(
    application: Application,
    job: Job,
    analysis: MatchAnalysis,
) -> ApplicationRead:
    return ApplicationRead(
        id=application.id,
        job_id=job.id,
        job_title=job.job_title,
        company_name=job.company_name,
        match_score=analysis.match_score,
        status=application.status.value,
        resume_version_path=application.resume_version_path,
        cover_letter_text=application.cover_letter_text,
        confirmation_reference=application.confirmation_reference,
        applied_at=application.applied_at,
        follow_up_date=application.follow_up_date,
        notes=application.notes,
    )


@router.get(
    "/applications",
    response_model=ApplicationListResponse,
)
async def list_applications(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ApplicationListResponse:
    rows = (
        await session.execute(
            select(Application, Job, MatchAnalysis)
            .join(Job, Application.job_id == Job.id)
            .join(MatchAnalysis, Application.analysis_id == MatchAnalysis.id)
            .order_by(Application.updated_at.desc())
        )
    ).all()
    return ApplicationListResponse(
        total=len(rows),
        items=[
            _to_application_read(application, job, analysis)
            for application, job, analysis in rows
        ],
    )


@router.post(
    "/applications/{application_id}/prepare",
    response_model=ApplicationRead,
)
async def prepare_application(
    application_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ApplicationRead:
    application = await _load_application(
        session, application_id, for_update=True
    )
    if application.status is not ApplicationStatus.SHORTLISTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only shortlisted applications can be prepared for approval",
        )
    profile = await session.get(MasterProfile, application.analysis.profile_id)
    if profile is None or not profile.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The analysis profile is no longer active",
        )
    candidate = Profile.model_validate(profile.parsed_json)
    tailored: TailoredDocumentResult = await generate_tailored_document(
        candidate, application.job
    )
    resume_path = await asyncio.to_thread(
        build_resume_pdf,
        tailored,
        candidate,
        str(application.id),
    )
    application.resume_version_path = resume_path
    application.cover_letter_text = tailored.cover_letter_text
    application.status = ApplicationStatus.PENDING_APPROVAL
    await session.commit()
    return _to_application_read(
        application, application.job, application.analysis
    )


@router.post(
    "/applications/{application_id}/approve",
    response_model=ApplicationRead,
)
async def approve_application(
    application_id: uuid.UUID,
    approval: ApplicationApproval,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ApplicationRead:
    application = await _load_application(
        session, application_id, for_update=True
    )
    if application.status is not ApplicationStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending-approval applications can be approved",
        )
    application.status = ApplicationStatus.APPLIED
    application.confirmation_reference = approval.confirmation_reference
    application.applied_at = datetime.now(timezone.utc)
    await session.commit()
    return _to_application_read(
        application, application.job, application.analysis
    )


@router.patch(
    "/applications/{application_id}/status",
    response_model=ApplicationRead,
)
async def update_application_status(
    application_id: uuid.UUID,
    update: ApplicationProgressUpdate,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ApplicationRead:
    if not update.model_fields_set or (
        update.model_fields_set == {"status"} and update.status is None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one application update is required",
        )
    application = await _load_application(
        session, application_id, for_update=True
    )
    if application.status not in _POST_APPLICATION_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only post-application records can be updated",
        )
    if update.status is not None:
        next_status = update.status
        if next_status not in _PROGRESS_TRANSITIONS.get(application.status, set()):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid application status transition: "
                    f"{application.status.value} -> {next_status.value}"
                ),
            )
        application.status = next_status
    if "notes" in update.model_fields_set:
        application.notes = update.notes
    if "follow_up_date" in update.model_fields_set:
        application.follow_up_date = update.follow_up_date
    await session.commit()
    return _to_application_read(
        application, application.job, application.analysis
    )
