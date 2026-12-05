import asyncio
import logging
import re
import uuid
from datetime import date, datetime, timezone, tzinfo
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.profile import get_current_admin
from app.core.config import settings
from app.db.models import (
    Application,
    ApplicationStatus,
    EmailStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
    OutreachEmail,
)
from app.db.session import get_db
from app.schemas.ai_outputs import OutreachDraftResult, TailoredDocumentResult
from app.schemas.profile import Profile
from app.services.ai.doc_generator import (
    generate_cold_email,
    generate_tailored_document,
)
from app.services.application_dispatch import (
    ApplicationDispatchError,
    ensure_application_documents,
    send_email_message,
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
from app.services.discovery.hr_email_finder import find_hr_email_for_job
from app.services.outreach.reporting import (
    application_sheet_entry,
    applied_rows_csv,
    get_application_hr_emails,
    load_all_tracking_rows,
    load_applied_rows,
    local_day_bounds_utc,
    push_application_to_google_sheet,
    send_daily_summary_email,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_cold_mail_lock = asyncio.Lock()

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
    hr_email: Optional[str] = None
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


class ColdMailBatchItem(BaseModel):
    application: ApplicationRead
    status: str
    hr_email: Optional[str] = None
    reason: Optional[str] = None


class ColdMailBatchResponse(BaseModel):
    total: int
    sent: int
    skipped: int
    items: list[ColdMailBatchItem]


class DailySummaryEmailResponse(BaseModel):
    status: str
    recipient: str
    date: date
    count: int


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
    if method == "cold_email":
        return "cold_email"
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


async def _push_application_to_sheet(
    session: AsyncSession,
    application: Application,
    hr_email: Optional[str] = None,
) -> None:
    if not settings.GOOGLE_SHEET_WEBHOOK_URL:
        return
    if hr_email is None:
        hr_emails = await get_application_hr_emails(
            session, [application.id], sent_only=True
        )
        hr_email = hr_emails.get(application.id)
    await push_application_to_google_sheet(
        application_sheet_entry(application, application.job, hr_email)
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
        await _push_application_to_sheet(session, application)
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
    hr_emails = await get_application_hr_emails(
        session,
        [application.id for application, _, _ in rows],
        sent_only=True,
    )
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
            hr_email=hr_emails.get(application.id),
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
    "/applications/daily-log/send-email",
    response_model=DailySummaryEmailResponse,
)
async def email_daily_summary(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> DailySummaryEmailResponse:
    try:
        result = await send_daily_summary_email(session)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ApplicationDispatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return DailySummaryEmailResponse(status="sent", **result)


@router.get("/applications/daily-log/export.csv")
async def export_applied_jobs_csv(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> Response:
    rows = await load_all_tracking_rows(session)
    return Response(
        content=applied_rows_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="jobpilot-applied-jobs.csv"'
        },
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
    "/applications/cold-mail-batch",
    response_model=ColdMailBatchResponse,
)
async def cold_mail_batch(
    limit: int = Query(default=5, ge=1, le=5),
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> ColdMailBatchResponse:
    async with _cold_mail_lock:
        today = _to_local(datetime.now(timezone.utc)).date()
        start, end = local_day_bounds_utc(today)
        already_sent = (
            await session.scalar(
                select(func.count())
                .select_from(Application)
                .where(
                    Application.application_method == "cold_email",
                    Application.applied_at >= start,
                    Application.applied_at <= end,
                )
            )
            or 0
        )
        remaining = max(settings.COLD_EMAIL_DAILY_LIMIT - already_sent, 0)
        if remaining == 0:
            return ColdMailBatchResponse(total=0, sent=0, skipped=0, items=[])

        profile = await session.scalar(
            select(MasterProfile)
            .where(MasterProfile.is_active.is_(True))
            .order_by(MasterProfile.created_at.desc())
            .limit(1)
        )
        if profile is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No active master profile is available",
            )
        candidate = Profile.model_validate(profile.parsed_json)
        applications = (
            await session.scalars(
                select(Application)
                .join(MatchAnalysis, Application.analysis_id == MatchAnalysis.id)
                .options(
                    selectinload(Application.job),
                    selectinload(Application.analysis),
                )
                .where(
                    Application.status == ApplicationStatus.SHORTLISTED,
                    MatchAnalysis.profile_id == profile.id,
                )
                .order_by(Application.updated_at.desc())
                .limit(50)
            )
        ).all()
        application_ids = [application.id for application in applications]
        outreach_rows = (
            await session.scalars(
                select(OutreachEmail)
                .where(
                    OutreachEmail.application_id.in_(application_ids),
                    OutreachEmail.hr_email.is_not(None),
                )
                .order_by(OutreachEmail.created_at.desc())
            )
        ).all() if application_ids else []
        known_emails: dict[uuid.UUID, str] = {}
        sent_application_ids: set[uuid.UUID] = set()
        verification_sources: dict[uuid.UUID, Optional[str]] = {}
        for outreach in outreach_rows:
            if outreach.email_status is EmailStatus.SENT:
                sent_application_ids.add(outreach.application_id)
            if outreach.application_id not in known_emails and outreach.hr_email:
                known_emails[outreach.application_id] = outreach.hr_email
                verification_sources[outreach.application_id] = (
                    outreach.source_verification
                )

        results: list[ColdMailBatchItem] = []
        sent = 0
        skipped = 0
        for application in applications:
            if sent >= min(limit, remaining):
                break
            if application.id in sent_application_ids:
                skipped += 1
                continue

            hr_email = known_emails.get(application.id)
            if hr_email and (
                not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", hr_email)
                or hr_email.split("@", 1)[0].casefold()
                in {"noreply", "no-reply", "donotreply", "support"}
            ):
                hr_email = None
            if not hr_email:
                hr_email = await find_hr_email_for_job(application.job)
            if not hr_email:
                skipped += 1
                continue

            try:
                await ensure_application_documents(
                    application, application.job, candidate
                )
                resume_path = resolve_resume_pdf_path(
                    application.resume_version_path
                )
                if resume_path is None:
                    raise FileNotFoundError(
                        "A tailored resume PDF could not be prepared"
                    )
                await session.commit()
                draft: OutreachDraftResult = generate_cold_email(
                    candidate, application.job
                )
                delivery_reference = await send_email_message(
                    hr_email,
                    draft.subject,
                    draft.body_text,
                    reply_to=candidate.basics.email,
                    attachment=resume_path.read_bytes(),
                    filename=resume_path.name,
                )
            except (ApplicationDispatchError, OSError, ValueError) as exc:
                logger.warning(
                    "Cold email failed for application %s: %s",
                    application.id,
                    exc,
                )
                results.append(
                    ColdMailBatchItem(
                        application=_to_application_read(
                            application, application.job, application.analysis
                        ),
                        status="error",
                        hr_email=hr_email,
                        reason=str(exc),
                    )
                )
                skipped += 1
                continue

            sent_at = datetime.now(timezone.utc)
            application.status = ApplicationStatus.APPLIED
            application.application_method = "cold_email"
            application.applied_at = sent_at
            session.add(
                OutreachEmail(
                    application_id=application.id,
                    hr_email=hr_email,
                    source_verification=(
                        verification_sources.get(application.id)
                        or application.job.apply_url
                        or application.job.job_url
                    ),
                    subject=draft.subject,
                    body_text=draft.body_text,
                    email_status=EmailStatus.SENT,
                    sent_at=sent_at,
                )
            )
            application.confirmation_reference = delivery_reference
            await session.commit()
            await push_application_to_google_sheet(
                application_sheet_entry(
                    application, application.job, hr_email
                )
            )
            results.append(
                ColdMailBatchItem(
                    application=_to_application_read(
                        application, application.job, application.analysis
                    ),
                    status="sent",
                    hr_email=hr_email,
                )
            )
            sent += 1

        return ColdMailBatchResponse(
            total=len(results),
            sent=sent,
            skipped=skipped,
            items=results,
        )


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
    await _push_application_to_sheet(
        session, application, dispatch.recipient
    )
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
    await _push_application_to_sheet(session, application)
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
