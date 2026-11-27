import secrets
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import TokenError, decode_access_token
from app.db.models import Job
from app.db.session import get_db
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


class JobListResponse(BaseModel):
    total: int
    items: list[JobRead]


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
    items = [JobRead.model_validate(job) for job in result.scalars().all()]
    return JobListResponse(total=total, items=items)


@router.post("/jobs/discover", response_model=DiscoveryResult)
async def discover_jobs(
    session: AsyncSession = Depends(get_db),
    _: str = Depends(require_admin_or_cron),
) -> DiscoveryResult:
    return await run_discovery(session)
