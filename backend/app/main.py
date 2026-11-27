from contextlib import asynccontextmanager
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
from app.db.session import dispose_db, init_db


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    await init_db()
    await seed_master_profile()
    yield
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
