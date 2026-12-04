import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from collections.abc import AsyncGenerator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.applications import router as applications_router
from app.api.v1.jobs import router as jobs_router
from app.api.v1.outreach import router as outreach_router
from app.api.v1.profile import (
    auth_router,
    router as profile_router,
    seed_master_profile,
)
from app.api.v1.public_stats import router as public_stats_router
from app.core.config import settings
from app.db.session import AsyncSessionLocal, dispose_db, init_db
from app.services.automation.browser_applier import close_human_sessions
from app.services.ai.auto_analyzer import auto_analyze_worker
from app.services.discovery.maintenance import cleanup_irrelevant_jobs

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    await init_db()
    await seed_master_profile()
    try:
        async with AsyncSessionLocal() as session:
            await cleanup_irrelevant_jobs(session)
    except Exception:
        logger.exception("Failed to clean up irrelevant jobs")

    worker_task: asyncio.Task | None = None
    if settings.AUTO_ANALYZE_ENABLED:
        worker_task = asyncio.create_task(
            auto_analyze_worker(), name="auto-analyze-worker"
        )
    try:
        yield
    finally:
        if worker_task is not None:
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        await close_human_sessions()
        await dispose_db()

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Zero-cost autonomous job search and application system.",
    lifespan=lifespan,
)

allowed_origins = settings.cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/api/v1", tags=["auth"])
app.include_router(profile_router, prefix="/api/v1", tags=["profile"])
app.include_router(jobs_router, prefix="/api/v1", tags=["jobs"])
app.include_router(applications_router, prefix="/api/v1", tags=["applications"])
app.include_router(outreach_router, prefix="/api/v1", tags=["outreach"])
app.include_router(public_stats_router, prefix="/api/v1", tags=["public"])


@app.get("/health", tags=["system"])
def health_check() -> dict[str, str]:
    return {
        "status": "healthy",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.APP_ENV,
    }
