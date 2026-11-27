from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
from app.main import app
from app.services.profile_parser import parse_master_profile, parse_profile_text

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_profile() -> None:
    reset_profile_store()
    yield
    reset_profile_store()


def auth_headers() -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={
            "username": settings.ADMIN_USERNAME,
            "password": settings.ADMIN_PASSWORD,
        },
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_health_check() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["app"] == settings.APP_NAME


def test_login_success() -> None:
    response = client.post(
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


def test_login_rejects_wrong_password() -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": settings.ADMIN_USERNAME, "password": "wrong-password"},
    )
    assert response.status_code == 401


def test_profile_requires_authentication() -> None:
    assert client.get("/api/v1/profile").status_code == 401
    payload = parse_master_profile().model_dump()
    assert client.put("/api/v1/profile", json=payload).status_code == 401


def test_get_profile_returns_master_facts() -> None:
    response = client.get("/api/v1/profile", headers=auth_headers())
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


def test_put_profile_updates_profile() -> None:
    headers = auth_headers()
    profile = client.get("/api/v1/profile", headers=headers).json()
    profile["basics"]["headline"] = "Python Backend Developer"
    profile["skills"].append("Pytest")

    response = client.put("/api/v1/profile", json=profile, headers=headers)
    assert response.status_code == 200
    assert response.json()["basics"]["headline"] == "Python Backend Developer"

    updated = client.get("/api/v1/profile", headers=headers)
    assert updated.status_code == 200
    assert updated.json()["basics"]["headline"] == "Python Backend Developer"
    assert "Pytest" in updated.json()["skills"]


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


def test_invalid_and_expired_jwt_are_rejected() -> None:
    with pytest.raises(TokenError):
        decode_access_token("not-a-valid-token")

    expired = create_access_token("admin", expires_delta=timedelta(minutes=-1))
    with pytest.raises(TokenError):
        decode_access_token(expired)

    response = client.get(
        "/api/v1/profile",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401


def test_oauth_token_encryption_roundtrip() -> None:
    secret = "oauth-access-token-value"
    encrypted = encrypt_oauth_token(secret)
    assert encrypted != secret
    assert decrypt_oauth_token(encrypted) == secret
