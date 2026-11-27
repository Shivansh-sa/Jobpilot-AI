from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Application,
    ApplicationStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
)
from app.db.session import get_db

router = APIRouter()


class PublicStatsResponse(BaseModel):
    total_jobs_discovered: int
    jobs_analyzed: int
    eligible_jobs: int
    ineligible_jobs: int
    average_match_score: Optional[float]
    status_funnel: dict[str, int]
    source_breakdown: dict[str, int]


@router.get("/public/stats", response_model=PublicStatsResponse)
async def public_stats(
    session: AsyncSession = Depends(get_db),
) -> PublicStatsResponse:
    total_jobs = await session.scalar(select(func.count()).select_from(Job)) or 0

    active_profile_id = await session.scalar(
        select(MasterProfile.id)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    jobs_analyzed = 0
    eligible_jobs = 0
    ineligible_jobs = 0
    average_match_score = None
    if active_profile_id is not None:
        jobs_analyzed = (
            await session.scalar(
                select(func.count(func.distinct(MatchAnalysis.job_id))).where(
                    MatchAnalysis.profile_id == active_profile_id
                )
            )
            or 0
        )
        eligible_jobs = (
            await session.scalar(
                select(func.count(func.distinct(MatchAnalysis.job_id))).where(
                    MatchAnalysis.profile_id == active_profile_id,
                    MatchAnalysis.is_eligible.is_(True),
                )
            )
            or 0
        )
        ineligible_jobs = (
            await session.scalar(
                select(func.count(func.distinct(MatchAnalysis.job_id))).where(
                    MatchAnalysis.profile_id == active_profile_id,
                    MatchAnalysis.is_eligible.is_(False),
                )
            )
            or 0
        )
        average_match_score = await session.scalar(
            select(func.avg(MatchAnalysis.match_score)).where(
                MatchAnalysis.profile_id == active_profile_id
            )
        )

    status_funnel = {application_status.value: 0 for application_status in ApplicationStatus}
    status_rows = await session.execute(
        select(Application.status, func.count(Application.id)).group_by(
            Application.status
        )
    )
    for application_status, count in status_rows:
        status_funnel[application_status.value] = count

    source_rows = await session.execute(
        select(Job.source, func.count(Job.id)).group_by(Job.source)
    )
    source_breakdown = {
        source: count for source, count in source_rows if source is not None
    }

    return PublicStatsResponse(
        total_jobs_discovered=total_jobs,
        jobs_analyzed=jobs_analyzed,
        eligible_jobs=eligible_jobs,
        ineligible_jobs=ineligible_jobs,
        average_match_score=(
            float(average_match_score)
            if average_match_score is not None
            else None
        ),
        status_funnel=status_funnel,
        source_breakdown=source_breakdown,
    )
