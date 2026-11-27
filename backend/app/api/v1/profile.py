import secrets
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import TokenError, create_access_token, decode_access_token
from app.db.models import MasterProfile
from app.db.session import AsyncSessionLocal, get_db
from app.schemas.profile import Profile
from app.services.profile_parser import parse_profile_text

bearer_scheme = HTTPBearer(auto_error=False)

auth_router = APIRouter()
router = APIRouter()

_profile_store: Optional[Profile] = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


def reset_profile_store() -> None:
    global _profile_store
    _profile_store = None


async def seed_master_profile(
    session: Optional[AsyncSession] = None,
) -> MasterProfile:
    if session is not None:
        return await _seed_master_profile(session)
    async with AsyncSessionLocal() as db_session:
        return await _seed_master_profile(db_session)


async def _seed_master_profile(session: AsyncSession) -> MasterProfile:
    active_profile = await session.scalar(
        select(MasterProfile)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    if active_profile is not None:
        return active_profile

    profile_path = Path(settings.MASTER_PROFILE_PATH)
    raw_markdown = profile_path.read_text(encoding="utf-8")
    parsed_profile = parse_profile_text(raw_markdown)
    active_profile = MasterProfile(
        version_tag="seed-v1",
        raw_markdown=raw_markdown,
        parsed_json=parsed_profile.model_dump(mode="json"),
        is_active=True,
    )
    session.add(active_profile)
    await session.commit()
    return active_profile


async def get_active_master_profile(session: AsyncSession) -> MasterProfile:
    active_profile = await session.scalar(
        select(MasterProfile)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    if active_profile is None:
        active_profile = await _seed_master_profile(session)
    return active_profile


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def authenticate_admin(username: str, password: str) -> bool:
    username_ok = secrets.compare_digest(username, settings.ADMIN_USERNAME)
    password_ok = secrets.compare_digest(password, settings.ADMIN_PASSWORD)
    return username_ok and password_ok


def get_current_admin(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    if credentials is None:
        raise _unauthorized()
    try:
        payload = decode_access_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized("Invalid or expired token") from exc
    subject = payload.get("sub")
    if not subject or not secrets.compare_digest(str(subject), settings.ADMIN_USERNAME):
        raise _unauthorized("Invalid token subject")
    return str(subject)


@auth_router.post("/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest) -> TokenResponse:
    if not authenticate_admin(payload.username, payload.password):
        raise _unauthorized("Invalid username or password")
    return TokenResponse(access_token=create_access_token(payload.username))


@router.get("/profile", response_model=Profile)
async def get_profile(
    _: str = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db),
) -> Profile:
    global _profile_store
    active_profile = await get_active_master_profile(session)
    _profile_store = Profile.model_validate(active_profile.parsed_json)
    return _profile_store


@router.put("/profile", response_model=Profile)
async def update_profile(
    profile: Profile,
    _: str = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db),
) -> Profile:
    global _profile_store
    active_profiles = await session.scalars(
        select(MasterProfile).where(MasterProfile.is_active.is_(True))
    )
    for active_profile in active_profiles:
        active_profile.is_active = False

    raw_profile = profile.model_dump_json(indent=2)
    session.add(
        MasterProfile(
            version_tag=f"v-{uuid.uuid4().hex[:16]}",
            raw_markdown=raw_profile,
            parsed_json=profile.model_dump(mode="json"),
            is_active=True,
        )
    )
    await session.commit()
    _profile_store = profile
    return _profile_store
