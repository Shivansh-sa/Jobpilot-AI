import secrets
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import TokenError, decode_access_token
from app.db.models import Job, MasterProfile, MatchAnalysis
from app.db.session import get_db
from app.services.ai.matcher import (
    ActiveProfileNotFoundError,
    analyze_pending_jobs,
)
from app.services.discovery.runner import DiscoveryResult, run_discovery

router = APIRouter()
bearer_scheme = HTTPBearer(auto_error=False)


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fingerprint: str
    source: str
    external_id: Optional[str]
    company_name: str
    job_title: str
    job_url: str
    apply_url: Optional[str]
    location_raw: Optional[str]
    is_remote: bool
    salary_min: Optional[int]
    salary_max: Optional[int]
    salary_currency: Optional[str]
    experience_min_years: Optional[float]
    description_clean: Optional[str]
    applicant_count: Optional[int]
    applicant_count_is_estimate: bool
    posted_at: Optional[datetime]
    discovered_at: datetime
    match_score: Optional[int] = None
    match_tier: Optional[str] = None
    is_eligible: Optional[bool] = None
    ineligibility_reasons: list[str] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    score_explanation: Optional[str] = None


class JobListResponse(BaseModel):
    total: int
    items: list[JobRead]


class JobAnalysisBatchResult(BaseModel):
    analyzed_count: int
    shortlisted_count: int
    job_ids: list[uuid.UUID]


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _validate_jwt(
    credentials: Optional[HTTPAuthorizationCredentials],
) -> str:
    if credentials is None:
        raise _unauthorized()
    try:
        payload = decode_access_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized("Invalid or expired token") from exc
    subject = payload.get("sub")
    if not subject or not secrets.compare_digest(
        str(subject), settings.ADMIN_USERNAME
    ):
        raise _unauthorized("Invalid token subject")
    return str(subject)


def get_current_admin(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    return _validate_jwt(credentials)


def require_admin_or_cron(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    provided = request.headers.get("X-CRON-SECRET") or request.headers.get(
        "CRON_SECRET"
    )
    if (
        provided
        and settings.CRON_SECRET
        and secrets.compare_digest(provided, settings.CRON_SECRET)
    ):
        return "cron"
    return _validate_jwt(credentials)


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    source: Optional[str] = Query(default=None),
    is_remote: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db),
    _: str = Depends(get_current_admin),
) -> JobListResponse:
    statement = select(Job)
    if source:
        statement = statement.where(Job.source == source)
    if is_remote is not None:
        statement = statement.where(Job.is_remote.is_(is_remote))
    if search:
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                Job.job_title.ilike(pattern),
                Job.company_name.ilike(pattern),
                Job.description_clean.ilike(pattern),
            )
        )

    total = (
        await session.scalar(
            select(func.count()).select_from(statement.subquery())
        )
        or 0
    )
    result = await session.execute(
        statement.order_by(Job.discovered_at.desc())
        .offset(offset)
        .limit(limit)
    )
    jobs = result.scalars().all()
    active_profile_id = await session.scalar(
        select(MasterProfile.id)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    analysis_by_job: dict[uuid.UUID, MatchAnalysis] = {}
    if active_profile_id and jobs:
        analyses = await session.scalars(
            select(MatchAnalysis)
            .where(
                MatchAnalysis.profile_id == active_profile_id,
                MatchAnalysis.job_id.in_([job.id for job in jobs]),
            )
            .order_by(MatchAnalysis.analyzed_at.desc())
        )
        for analysis in analyses:
            analysis_by_job.setdefault(analysis.job_id, analysis)

    items = []
    for job in jobs:
        item = JobRead.model_validate(job)
        analysis = analysis_by_job.get(job.id)
        if analysis is not None:
            item = item.model_copy(
                update={
                    "match_score": analysis.match_score,
                    "match_tier": analysis.match_tier.value,
                    "is_eligible": analysis.is_eligible,
                    "ineligibility_reasons": analysis.ineligibility_reasons,
                    "matched_skills": analysis.matched_skills,
                    "missing_skills": analysis.missing_skills,
                    "score_explanation": analysis.score_explanation,
                }
            )
        items.append(item)
    return JobListResponse(total=total, items=items)


@router.post("/jobs/discover", response_model=DiscoveryResult)
async def discover_jobs(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(require_admin_or_cron),
) -> DiscoveryResult:
    return await run_discovery(session)


@router.post("/jobs/analyze", response_model=JobAnalysisBatchResult)
async def analyze_jobs(
    limit: int = Query(default=20, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    _: str = Depends(require_admin_or_cron),
) -> JobAnalysisBatchResult:
    try:
        analyses = await analyze_pending_jobs(session, limit=limit)
    except ActiveProfileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JobAnalysisBatchResult(
        analyzed_count=len(analyses),
        shortlisted_count=sum(
            analysis.is_eligible and analysis.match_score >= 75
            for analysis in analyses
        ),
        job_ids=[analysis.job_id for analysis in analyses],
    )
