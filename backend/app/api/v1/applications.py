import asyncio
import re
import uuid
from datetime import date, datetime, timezone, tzinfo
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.profile import get_current_admin
from app.core.config import settings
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
from app.services.application_dispatch import (
    ApplicationDispatchError,
    send_application_email,
)
from app.services.automation.browser_applier import (
    BrowserApplyError,
    apply_via_browser,
)
from app.services.documents.pdf_builder import (
    build_resume_pdf,
    resolve_resume_pdf_path,
)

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
    application_method: Optional[str] = None
    apply_url: Optional[str] = None
    channel: Optional[str] = None
    confirmation_reference: Optional[str] = None
    applied_at: Optional[datetime] = None
    follow_up_date: Optional[date] = None
    notes: Optional[str] = None


class ApplicationListResponse(BaseModel):
    total: int
    items: list[ApplicationRead]


class DailyLogItem(BaseModel):
    id: uuid.UUID
    job_title: str
    company: str
    match_score: int
    channel: str
    status: str
    apply_url: Optional[str] = None
    applied_at: datetime


class DailyLogGroup(BaseModel):
    date: date
    count: int
    items: list[DailyLogItem]


class DailyLogResponse(BaseModel):
    timezone: str
    today: date
    total: int
    groups: list[DailyLogGroup]


class BrowserApplyResponse(BaseModel):
    application: ApplicationRead
    status: str
    channel: Optional[str] = None
    reason: Optional[str] = None
    screenshot_path: Optional[str] = None


class BrowserApplyBatchResponse(BaseModel):
    total: int
    items: list[BrowserApplyResponse]


class ApplicationApproval(BaseModel):
    confirmation_reference: Optional[str] = Field(
        default=None, max_length=255
    )
    recipient_email: Optional[str] = Field(default=None, max_length=255)

    @field_validator("confirmation_reference", "recipient_email")
    @classmethod
    def strip_optional_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


class MarkAppliedRequest(BaseModel):
    confirmation_reference: Optional[str] = Field(
        default=None, max_length=255
    )

    @field_validator("confirmation_reference")
    @classmethod
    def strip_reference(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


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


def _application_channel(application: Application) -> str:
    method = (application.application_method or "").lower()
    if method == "browser_agent":
        return "browser_agent"
    if method in {"auto_email", "resend", "smtp", "dry_run"} or method.startswith(
        "auto"
    ):
        return "auto_email"
    return "portal"


def _apply_url(job: Job) -> Optional[str]:
    return job.apply_url or job.job_url


def _local_timezone() -> tzinfo:
    try:
        return ZoneInfo(settings.APPLIED_LOG_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return timezone.utc


def _local_timezone_name() -> str:
    return getattr(_local_timezone(), "key", "UTC")


def _to_local(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_local_timezone())


def _resume_filename(job: Job) -> str:
    raw = f"{job.company_name}_{job.job_title}_resume.pdf"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
    return cleaned or "resume.pdf"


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
        application_method=application.application_method,
        apply_url=_apply_url(job),
        channel=_application_channel(application),
        confirmation_reference=application.confirmation_reference,
        applied_at=application.applied_at,
        follow_up_date=application.follow_up_date,
        notes=application.notes,
    )


async def _run_browser_apply(
    session: AsyncSession,
    application: Application,
) -> BrowserApplyResponse:
    if application.status not in {
        ApplicationStatus.SHORTLISTED,
        ApplicationStatus.PENDING_APPROVAL,
    }:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only shortlisted or pending-approval applications can use the browser agent",
        )

    profile = await session.get(MasterProfile, application.analysis.profile_id)
    if profile is None or not profile.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The analysis profile is no longer active",
        )
    candidate = Profile.model_validate(profile.parsed_json)
    resume_path = resolve_resume_pdf_path(application.resume_version_path)
    if resume_path is None:
        tailored: TailoredDocumentResult = await generate_tailored_document(
            candidate, application.job
        )
        resume_path_value = await asyncio.to_thread(
            build_resume_pdf,
            tailored,
            candidate,
            str(application.id),
        )
        resume_path = resolve_resume_pdf_path(resume_path_value)
        if resume_path is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Could not prepare a safe tailored resume PDF",
            )
        application.resume_version_path = str(resume_path)
        application.cover_letter_text = tailored.cover_letter_text
        application.status = ApplicationStatus.PENDING_APPROVAL
    elif application.status is ApplicationStatus.SHORTLISTED:
        application.status = ApplicationStatus.PENDING_APPROVAL

    await session.commit()
    try:
        result = await apply_via_browser(
            application.job,
            application,
            candidate,
            str(resume_path),
        )
    except BrowserApplyError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    if result.get("status") == "submitted":
        application.status = ApplicationStatus.APPLIED
        application.application_method = "browser_agent"
        application.applied_at = datetime.now(timezone.utc)
        await session.commit()
    elif result.get("status") != "needs_human_input":
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Browser agent returned an unsupported result",
        )

    return BrowserApplyResponse(
        application=_to_application_read(
            application, application.job, application.analysis
        ),
        status=str(result["status"]),
        channel=result.get("channel"),
        reason=result.get("reason"),
        screenshot_path=result.get("screenshot_path"),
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


@router.get(
    "/applications/daily-log",
    response_model=DailyLogResponse,
)
async def get_daily_log(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> DailyLogResponse:
    rows = (
        await session.execute(
            select(Application, Job, MatchAnalysis)
            .join(Job, Application.job_id == Job.id)
            .join(MatchAnalysis, Application.analysis_id == MatchAnalysis.id)
            .where(Application.applied_at.is_not(None))
            .order_by(Application.applied_at.desc())
        )
    ).all()

    today = _to_local(datetime.now(timezone.utc)).date()
    grouped: dict[date, list[DailyLogItem]] = {today: []}
    for application, job, analysis in rows:
        if application.applied_at is None:
            continue
        local_applied_at = _to_local(application.applied_at)
        item = DailyLogItem(
            id=application.id,
            job_title=job.job_title,
            company=job.company_name,
            match_score=analysis.match_score,
            channel=_application_channel(application),
            status=application.status.value,
            apply_url=_apply_url(job),
            applied_at=local_applied_at,
        )
        grouped.setdefault(local_applied_at.date(), []).append(item)

    groups = [
        DailyLogGroup(date=day, count=len(items), items=items)
        for day, items in sorted(grouped.items(), reverse=True)
    ]
    return DailyLogResponse(
        timezone=_local_timezone_name(),
        today=today,
        total=sum(group.count for group in groups),
        groups=groups,
    )


@router.post(
    "/applications/auto-apply-batch",
    response_model=BrowserApplyBatchResponse,
)
async def auto_apply_batch(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> BrowserApplyBatchResponse:
    applications = (
        await session.scalars(
            select(Application)
            .options(
                selectinload(Application.job),
                selectinload(Application.analysis),
            )
            .where(
                Application.status.in_(
                    [
                        ApplicationStatus.SHORTLISTED,
                        ApplicationStatus.PENDING_APPROVAL,
                    ]
                )
            )
            .order_by(Application.updated_at.desc())
            .limit(3)
        )
    ).all()
    results: list[BrowserApplyResponse] = []
    for application in applications:
        try:
            result = await _run_browser_apply(session, application)
        except HTTPException as exc:
            result = BrowserApplyResponse(
                application=_to_application_read(
                    application, application.job, application.analysis
                ),
                status="error",
                reason=str(exc.detail),
            )
            results.append(result)
            if exc.status_code >= 500:
                break
            continue
        results.append(result)
        if result.status == "needs_human_input":
            break
    return BrowserApplyBatchResponse(total=len(results), items=results)


@router.post(
    "/applications/{application_id}/auto-apply-browser",
    response_model=BrowserApplyResponse,
)
async def auto_apply_browser(
    application_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> BrowserApplyResponse:
    application = await _load_application(
        session, application_id, for_update=True
    )
    return await _run_browser_apply(session, application)


@router.get(
    "/applications/{application_id}/resume",
)
async def download_application_resume(
    application_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> FileResponse:
    application = await _load_application(session, application_id)
    if not application.resume_version_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resume PDF has not been generated for this application",
        )
    path = resolve_resume_pdf_path(application.resume_version_path)
    if path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resume PDF file is missing or unavailable",
        )
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=_resume_filename(application.job),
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
    profile = await session.get(MasterProfile, application.analysis.profile_id)
    if profile is None or not profile.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The analysis profile is no longer active",
        )
    candidate = Profile.model_validate(profile.parsed_json)
    try:
        dispatch = await send_application_email(
            session,
            application,
            application.job,
            candidate,
            approval.recipient_email,
        )
    except ApplicationDispatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Application email delivery failed",
        ) from exc

    if not dispatch.recipient:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "No recruiter email is available for auto-send; "
                "use the portal action instead"
            ),
        )
    application.status = ApplicationStatus.APPLIED
    application.application_method = "auto_email"
    application.applied_at = dispatch.applied_at
    application.confirmation_reference = (
        approval.confirmation_reference
        or dispatch.confirmation_reference
    )

    await session.commit()
    return _to_application_read(
        application, application.job, application.analysis
    )


@router.post(
    "/applications/{application_id}/mark-applied",
    response_model=ApplicationRead,
)
async def mark_application_applied(
    application_id: uuid.UUID,
    update: MarkAppliedRequest,
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ApplicationRead:
    application = await _load_application(
        session, application_id, for_update=True
    )
    if (
        application.status is ApplicationStatus.APPLIED
        and (application.application_method or "").lower() == "portal"
    ):
        return _to_application_read(
            application, application.job, application.analysis
        )
    if application.status is not ApplicationStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending-approval applications can be marked applied",
        )
    application.status = ApplicationStatus.APPLIED
    application.application_method = "portal"
    application.applied_at = datetime.now(timezone.utc)
    if update.confirmation_reference:
        application.confirmation_reference = update.confirmation_reference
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
