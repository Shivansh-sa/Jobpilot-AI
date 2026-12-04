from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.profile import reset_profile_store
from app.core.config import settings
from app.core.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    decrypt_oauth_token,
    encrypt_oauth_token,
    verify_access_token,
)
from app.db.base import Base
from app.db.session import create_db_engine, get_db
from app.main import app
from app.services.profile_parser import parse_master_profile, parse_profile_text


@pytest.fixture(autouse=True)
def reset_profile() -> Iterator[None]:
    reset_profile_store()
    yield
    reset_profile_store()


@pytest_asyncio.fixture
async def client():
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def auth_headers(client: httpx.AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": settings.ADMIN_USERNAME,
            "password": settings.ADMIN_PASSWORD,
        },
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.asyncio
async def test_health_check(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["app"] == settings.APP_NAME


@pytest.mark.asyncio
async def test_login_success(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": settings.ADMIN_USERNAME,
            "password": settings.ADMIN_PASSWORD,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert verify_access_token(body["access_token"]) == settings.ADMIN_USERNAME


@pytest.mark.asyncio
async def test_login_rejects_wrong_password(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": settings.ADMIN_USERNAME, "password": "wrong-password"},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_profile_requires_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/profile")).status_code == 401
    payload = parse_master_profile().model_dump()
    assert (await client.put("/api/v1/profile", json=payload)).status_code == 401


@pytest.mark.asyncio
async def test_get_profile_returns_master_facts(client: httpx.AsyncClient) -> None:
    response = await client.get(
        "/api/v1/profile", headers=await auth_headers(client)
    )
    assert response.status_code == 200
    profile = response.json()
    assert profile["basics"]["name"] == "Shivansh Srivastava"
    assert profile["basics"]["location"] == "Varanasi, Uttar Pradesh, India"
    assert len(profile["target_roles"]) == 8
    assert len(profile["skills"]) == 20
    assert profile["preferences"]["relocation"] is False
    assert profile["preferences"]["salary_min"] == 20000
    assert profile["preferences"]["salary_max"] == 25000
    assert len(profile["experience"]) == 1
    assert len(profile["projects"]) == 3
    assert len(profile["education"]) == 1


@pytest.mark.asyncio
async def test_put_profile_updates_profile(client: httpx.AsyncClient) -> None:
    headers = await auth_headers(client)
    profile = (await client.get("/api/v1/profile", headers=headers)).json()
    profile["basics"]["headline"] = "Python Backend Developer"
    profile["skills"].append("Pytest")

    response = await client.put("/api/v1/profile", json=profile, headers=headers)
    assert response.status_code == 200
    assert response.json()["basics"]["headline"] == "Python Backend Developer"

    updated = await client.get("/api/v1/profile", headers=headers)
    assert updated.status_code == 200
    assert updated.json()["basics"]["headline"] == "Python Backend Developer"
    assert "Pytest" in updated.json()["skills"]


@pytest.mark.asyncio
async def test_put_profile_accepts_sparse_payload(client: httpx.AsyncClient) -> None:
    headers = await auth_headers(client)
    payload = {
        "basics": {"name": "Shivansh Srivastava"},
        "target_roles": ["Python Backend Developer"],
        "skills": ["Python"],
        "experience": [],
        "projects": [],
        "education": [
            {
                "institution": "KMCLU",
                "degree": "B.Tech",
                "year": 2027,
            }
        ],
        "certifications": ["AWS"],
    }

    response = await client.put(
        "/api/v1/profile", json=payload, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["preferences"]["work_mode"] == "Remote"
    assert body["preferences"]["employment_type"] == "Full-time"
    assert body["preferences"]["target_salary"] == "Negotiable"
    assert body["education"][0]["year"] == "2027"
    assert body["certifications"][0]["name"] == "AWS"

    payload["preferences"] = {
        "target_salary": "INR 20000",
        "employment_type": None,
        "work_mode": None,
    }
    response = await client.put(
        "/api/v1/profile", json=payload, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["preferences"]["employment_type"] == "Full-time"
    assert body["preferences"]["work_mode"] == "Remote"


def test_parser_matches_verified_master_facts() -> None:
    profile = parse_master_profile()

    assert profile.basics.name == "Shivansh Srivastava"
    assert profile.basics.location == "Varanasi, Uttar Pradesh, India"

    assert profile.target_roles == [
        "Python Backend Developer",
        "Django Developer",
        "Full Stack Developer",
        "AI/ML Engineer",
        "Junior ML Engineer",
        "AI Agent Developer",
        "Prompt Engineer",
        "Software Developer",
    ]

    assert profile.preferences.work_mode == "Remote only"
    assert profile.preferences.employment_type == "Full-time"
    assert profile.preferences.relocation is False
    assert profile.preferences.target_salary == "INR 20,000-25,000/month"
    assert profile.preferences.salary_min == 20000
    assert profile.preferences.salary_max == 25000
    assert profile.preferences.currency == "INR"

    assert profile.skills == [
        "Python",
        "C",
        "SQL",
        "JavaScript",
        "Flask",
        "FastAPI",
        "REST APIs",
        "React",
        "Node.js",
        "PostgreSQL",
        "Supabase",
        "Machine Learning",
        "Deep Learning",
        "TensorFlow",
        "Keras",
        "OpenCV",
        "YOLOv8",
        "Docker",
        "AWS",
        "Git",
    ]

    assert len(profile.experience) == 1
    experience = profile.experience[0]
    assert experience.role == "Software & Automation Intern"
    assert experience.company == "Propques Services"
    assert len(experience.description) == 2

    assert [project.name for project in profile.projects] == [
        "Sresti News",
        "Custom LLM Integration",
        "Team Meghdrishti",
    ]
    assert profile.projects[0].technologies == [
        "Flask",
        "Python",
        "Supabase",
        "UptimeRobot",
        "Render",
    ]

    assert len(profile.education) == 1
    education = profile.education[0]
    assert education.institution == "Khwaja Moinuddin Chishti Language University"
    assert education.degree == "B.Tech"
    assert education.field_of_study == "CSE (AI & Data Science)"
    assert education.year == "4th Year"
    assert education.location == "Lucknow"

    assert profile.certifications == []


def test_parser_is_deterministic() -> None:
    text = Path(settings.MASTER_PROFILE_PATH).read_text(encoding="utf-8")
    first = parse_profile_text(text)
    second = parse_profile_text(text)
    assert first.model_dump() == second.model_dump()


def test_jwt_roundtrip() -> None:
    token = create_access_token("admin")
    assert verify_access_token(token) == "admin"
    assert decode_access_token(token)["sub"] == "admin"


@pytest.mark.asyncio
async def test_invalid_and_expired_jwt_are_rejected(
    client: httpx.AsyncClient,
) -> None:
    with pytest.raises(TokenError):
        decode_access_token("not-a-valid-token")

    expired = create_access_token("admin", expires_delta=timedelta(minutes=-1))
    with pytest.raises(TokenError):
        decode_access_token(expired)

    response = await client.get(
        "/api/v1/profile",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401


def test_oauth_token_encryption_roundtrip() -> None:
    secret = "oauth-access-token-value"
    encrypted = encrypt_oauth_token(secret)
    assert encrypted != secret
    assert decrypt_oauth_token(encrypted) == secret
