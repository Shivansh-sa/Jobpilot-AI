from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.jobs import router as jobs_router
from app.api.v1.profile import auth_router, router as profile_router
from app.core.config import settings

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Zero-cost autonomous job search and application system.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/api/v1", tags=["auth"])
app.include_router(profile_router, prefix="/api/v1", tags=["profile"])
app.include_router(jobs_router, prefix="/api/v1", tags=["jobs"])


@app.get("/health", tags=["system"])
def health_check() -> dict[str, str]:
    return {
        "status": "healthy",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.APP_ENV,
    }
