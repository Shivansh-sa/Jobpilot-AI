import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.security import TokenError, create_access_token, decode_access_token
from app.schemas.profile import Profile
from app.services.profile_parser import parse_master_profile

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


def _load_profile() -> Profile:
    global _profile_store
    if _profile_store is None:
        _profile_store = parse_master_profile()
    return _profile_store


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
def get_profile(_: str = Depends(get_current_admin)) -> Profile:
    return _load_profile()


@router.put("/profile", response_model=Profile)
def update_profile(
    profile: Profile,
    _: str = Depends(get_current_admin),
) -> Profile:
    global _profile_store
    _profile_store = profile
    return _profile_store
