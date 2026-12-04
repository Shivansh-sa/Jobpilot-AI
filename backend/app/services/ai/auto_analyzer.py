import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Job, MasterProfile, MatchAnalysis
from app.db.session import AsyncSessionLocal
from app.services.ai.matcher import ActiveProfileNotFoundError, analyze_pending_jobs

logger = logging.getLogger(__name__)


async def count_pending_jobs(session: AsyncSession) -> int:
    active_profile_id = await session.scalar(
        select(MasterProfile.id)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    if active_profile_id is None:
        return 0
    analyzed = select(MatchAnalysis.id).where(
        MatchAnalysis.job_id == Job.id,
        MatchAnalysis.profile_id == active_profile_id,
    )
    return (
        await session.scalar(
            select(func.count()).select_from(Job).where(~analyzed.exists())
        )
        or 0
    )


async def auto_analyze_worker() -> None:
    logger.info(
        "Auto-analysis worker started (batch=%s, concurrency=%s, interval=%ss)",
        settings.AUTO_ANALYZE_BATCH_SIZE,
        settings.AUTO_ANALYZE_CONCURRENCY,
        settings.AUTO_ANALYZE_INTERVAL_SECONDS,
    )
    while True:
        try:
            if settings.AUTO_ANALYZE_ENABLED:
                async with AsyncSessionLocal() as session:
                    pending = await count_pending_jobs(session)
                    if pending > 0:
                        await analyze_pending_jobs(
                            session,
                            limit=settings.AUTO_ANALYZE_BATCH_SIZE,
                            concurrency=settings.AUTO_ANALYZE_CONCURRENCY,
                        )
            await asyncio.sleep(settings.AUTO_ANALYZE_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except ActiveProfileNotFoundError:
            await asyncio.sleep(settings.AUTO_ANALYZE_INTERVAL_SECONDS)
        except Exception:
            logger.exception("Auto-analysis cycle failed")
            await asyncio.sleep(settings.AUTO_ANALYZE_INTERVAL_SECONDS)
