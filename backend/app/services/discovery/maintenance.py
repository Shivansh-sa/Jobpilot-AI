import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, MatchAnalysis
from app.schemas.profile import Profile
from app.services.discovery.relevance import (
    build_relevance_keywords,
    evaluate_relevance,
)
from app.services.discovery.runner import load_active_profile

logger = logging.getLogger(__name__)


async def cleanup_irrelevant_jobs(
    session: AsyncSession,
    profile: Optional[Profile] = None,
) -> int:
    """Delete unanalyzed jobs that fail the relevance/seniority gate."""
    if profile is None:
        profile = await load_active_profile(session)
    keywords = build_relevance_keywords(
        getattr(profile, "target_roles", None),
        getattr(profile, "skills", None),
    )

    unanalyzed = (
        await session.scalars(
            select(Job).where(
                ~select(MatchAnalysis.id)
                .where(MatchAnalysis.job_id == Job.id)
                .exists()
            )
        )
    ).all()

    removed = 0
    for job in unanalyzed:
        reasons = evaluate_relevance(
            title=job.job_title,
            company_name=job.company_name,
            apply_url=job.apply_url,
            job_url=job.job_url,
            description=job.description_clean or job.description_raw,
            experience_min_years=job.experience_min_years,
            keywords=keywords,
        )
        if reasons:
            await session.delete(job)
            removed += 1

    if removed:
        await session.commit()
        logger.info("Removed %s irrelevant unanalyzed jobs", removed)
    return removed
