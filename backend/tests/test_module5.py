import base64
import json
import uuid
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reportlab.pdfgen.canvas import Canvas

from app.api.v1.profile import seed_master_profile
from app.core.config import Settings, settings
from app.core.security import create_access_token
from app.db.base import Base
from app.db.models import (
    Application,
    ApplicationStatus,
    EmailStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
    MatchTier,
    OutreachEmail,
)
from app.db.session import create_db_engine, get_db
from app.main import app, lifespan
from app.schemas.ai_outputs import OutreachDraftResult, TailoredDocumentResult
from app.schemas.profile import Profile
from app.services.ai import doc_generator
from app.services.documents.pdf_builder import build_resume_pdf
from app.services.gmail.client import GmailClient, GmailError


@pytest_asyncio.fixture
async def session_factory():
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def api_client(session_factory):
    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)


def admin_headers() -> dict[str, str]:
    token = create_access_token(settings.ADMIN_USERNAME)
    return {"Authorization": f"Bearer {token}"}


def make_profile() -> Profile:
    return Profile(
        basics={
            "name": "Test Candidate",
            "location": "Remote",
            "email": "candidate@example.test",
        },
        target_roles=["Python Backend Developer"],
        preferences={"target_salary": "INR 20,000"},
        skills=["Python", "SQL", "FastAPI"],
        experience=[
            {
                "role": "Backend Intern",
                "company": "Verified Co",
                "description": ["Built API endpoints."],
                "start_date": "2024",
                "end_date": "2025",
            }
        ],
        projects=[
            {
                "name": "Verified API",
                "description": "Built a service with FastAPI.",
                "technologies": ["Python", "FastAPI"],
            }
        ],
        education=[
            {
                "institution": "Test University",
                "degree": "B.Tech",
                "field_of_study": "Computer Science",
                "year": "2025",
            }
        ],
    )


def make_job(**overrides) -> Job:
    values = {
        "fingerprint": uuid.uuid4().hex,
        "source": "greenhouse",
        "company_name": "Example Corp",
        "job_title": "Python Backend Developer",
        "job_url": f"https://example.test/jobs/{uuid.uuid4()}",
        "is_remote": True,
        "description_clean": "Build Python APIs.",
    }
    values.update(overrides)
    return Job(**values)


async def add_application(
    session_factory,
    application_status: ApplicationStatus = ApplicationStatus.SHORTLISTED,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    profile_data = make_profile()
    profile = MasterProfile(
        version_tag="test-v1",
        raw_markdown="# Test profile",
        parsed_json=profile_data.model_dump(mode="json"),
        is_active=True,
    )
    job = make_job()
    async with session_factory() as session:
        session.add_all([profile, job])
        await session.flush()
        analysis = MatchAnalysis(
            job_id=job.id,
            profile_id=profile.id,
            match_score=90,
            match_tier=MatchTier.STRONG,
            is_eligible=True,
            matched_skills=["Python", "FastAPI"],
            missing_skills=[],
            ineligibility_reasons=[],
            score_explanation="Verified skills match the role.",
        )
        session.add(analysis)
        await session.flush()
        application = Application(
            job_id=job.id,
            analysis_id=analysis.id,
            status=application_status,
        )
        session.add(application)
        await session.commit()
        return application.id, job.id, profile.id


def tailored_result() -> TailoredDocumentResult:
    return TailoredDocumentResult(
        professional_summary="Backend developer with verified API project work.",
        selected_skills=["Python", "FastAPI"],
        tailored_experience=[
            {
                "role": "Backend Intern",
                "company": "Verified Co",
                "start_date": "2024",
                "end_date": "2025",
                "bullets": ["Built API endpoints."],
            }
        ],
        tailored_projects=[
            {
                "name": "Verified API",
                "description": "Built a service with FastAPI.",
                "technologies": ["Python", "FastAPI"],
            }
        ],
        cover_letter_text="I am interested in the Python Backend Developer role.",
    )


def test_cors_origins_include_local_and_comma_separated_frontends() -> None:
    config = Settings(
        FRONTEND_ORIGIN="https://portfolio.example, https://admin.example/",
        CORS_ORIGINS="https://legacy.example,https://portfolio.example,*",
    )

    assert config.cors_origins == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://portfolio.example",
        "https://admin.example",
        "https://legacy.example",
    ]


def test_gmail_client_loads_oauth_token_from_environment(monkeypatch) -> None:
    monkeypatch.setattr(
        settings,
        "GMAIL_TOKEN_JSON",
        json.dumps(
            {
                "client_id": "json-client",
                "client_secret": "json-secret",
                "refresh_token": "json-refresh",
                "token_uri": "https://oauth.example.test/token",
            }
        ),
    )
    monkeypatch.setattr(settings, "GMAIL_CLIENT_ID", "")
    monkeypatch.setattr(settings, "GMAIL_CLIENT_SECRET", "")
    monkeypatch.setattr(settings, "GMAIL_REFRESH_TOKEN", "")

    gmail = GmailClient()

    assert gmail.is_configured
    assert gmail.client_id == "json-client"
    assert gmail.client_secret == "json-secret"
    assert gmail.refresh_token == "json-refresh"
    assert gmail.token_uri == "https://oauth.example.test/token"


def test_gmail_client_loads_oauth_token_from_local_file(
    monkeypatch,
    tmp_path,
) -> None:
    token_file = tmp_path / "token.json"
    token_file.write_text(
        json.dumps(
            {
                "client_id": "file-client",
                "client_secret": "file-secret",
                "refresh_token": "file-refresh",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "app.services.gmail.client._TOKEN_FILE_PATH",
        token_file,
    )
    monkeypatch.setattr(settings, "GMAIL_TOKEN_JSON", "")
    monkeypatch.setattr(settings, "GMAIL_CLIENT_ID", "")
    monkeypatch.setattr(settings, "GMAIL_CLIENT_SECRET", "")
    monkeypatch.setattr(settings, "GMAIL_REFRESH_TOKEN", "")

    gmail = GmailClient()

    assert gmail.is_configured
    assert gmail.client_id == "file-client"
    assert gmail.client_secret == "file-secret"
    assert gmail.refresh_token == "file-refresh"


def test_gmail_client_reports_invalid_environment_token_json(monkeypatch) -> None:
    monkeypatch.setattr(settings, "GMAIL_TOKEN_JSON", "{invalid")

    with pytest.raises(GmailError, match="GMAIL_TOKEN_JSON"):
        GmailClient()


@pytest.mark.asyncio
async def test_profile_seed_is_idempotent(session_factory) -> None:
    async with session_factory() as session:
        seeded = await seed_master_profile(session)
        seeded_again = await seed_master_profile(session)
        count = await session.scalar(
            select(func.count()).select_from(MasterProfile)
        )
        active_count = await session.scalar(
            select(func.count())
            .select_from(MasterProfile)
            .where(MasterProfile.is_active.is_(True))
        )

    assert seeded.id == seeded_again.id
    assert seeded.raw_markdown.strip()
    assert seeded.parsed_json["skills"]
    assert count == 1
    assert active_count == 1


@pytest.mark.asyncio
async def test_lifespan_initializes_database_then_seeds_profile(monkeypatch) -> None:
    called: list[str] = []

    async def initialize():
        called.append("initialize")

    async def seed():
        called.append("seed")

    async def dispose():
        called.append("dispose")

    monkeypatch.setattr("app.main.init_db", initialize)
    monkeypatch.setattr("app.main.seed_master_profile", seed)
    monkeypatch.setattr("app.main.dispose_db", dispose)

    async with lifespan(app):
        assert called == ["initialize", "seed"]
    assert called == ["initialize", "seed", "dispose"]


@pytest.mark.asyncio
async def test_profile_routes_persist_and_archive_versions(
    api_client, session_factory
) -> None:
    headers = admin_headers()
    first = await api_client.get("/api/v1/profile", headers=headers)
    assert first.status_code == 200
    original = first.json()

    updated = {**original, "skills": [*original["skills"], "Verified New Skill"]}
    response = await api_client.put(
        "/api/v1/profile",
        json=updated,
        headers=headers,
    )
    assert response.status_code == 200
    assert "Verified New Skill" in response.json()["skills"]

    async with session_factory() as session:
        profiles = list(
            (
                await session.scalars(
                    select(MasterProfile).order_by(MasterProfile.created_at)
                )
            ).all()
        )
    assert len(profiles) == 2
    assert [profile.is_active for profile in profiles] == [False, True]


@pytest.mark.asyncio
async def test_doc_generator_removes_hallucinated_skills(monkeypatch) -> None:
    profile = make_profile()
    job = make_job()

    async def generate(**kwargs):
        assert kwargs["temperature"] == 0.1
        return tailored_result().model_copy(
            update={"selected_skills": ["python", "Invented Framework", "SQL"]}
        )

    monkeypatch.setattr(doc_generator, "generate_structured", generate)
    result = await doc_generator.generate_tailored_document(profile, job)

    assert result.selected_skills == ["Python", "SQL"]
    assert result.cover_letter_text.endswith("Sincerely,\nTest Candidate")


def test_pdf_builder_creates_single_page_pdf(tmp_path, monkeypatch) -> None:
    page_count = 0

    class CountingCanvas(Canvas):
        def showPage(self) -> None:
            nonlocal page_count
            page_count += 1
            super().showPage()

    monkeypatch.setattr(
        "app.services.documents.pdf_builder.Canvas", CountingCanvas
    )
    output_path = Path(
        build_resume_pdf(
            tailored_result(),
            make_profile(),
            str(uuid.uuid4()),
            output_dir=tmp_path,
        )
    )

    assert output_path.is_file()
    pdf_bytes = output_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF")
    assert page_count == 1


@pytest.mark.asyncio
async def test_job_listing_includes_analysis_details(
    api_client,
    session_factory,
) -> None:
    _, job_id, _ = await add_application(session_factory)

    response = await api_client.get(
        "/api/v1/jobs",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    job = next(item for item in response.json()["items"] if item["id"] == str(job_id))
    assert job["matched_skills"] == ["Python", "FastAPI"]
    assert job["missing_skills"] == []
    assert job["ineligibility_reasons"] == []
    assert job["score_explanation"] == "Verified skills match the role."


@pytest.mark.asyncio
async def test_application_approval_requires_preparation_and_reference(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_id, _, _ = await add_application(session_factory)
    headers = admin_headers()

    listed = await api_client.get("/api/v1/applications", headers=headers)
    assert listed.status_code == 200
    application_item = listed.json()["items"][0]
    assert application_item["job_title"] == "Python Backend Developer"
    assert application_item["company_name"] == "Example Corp"
    assert application_item["match_score"] == 90

    premature = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={"confirmation_reference": "submitted-123"},
        headers=headers,
    )
    assert premature.status_code == 400

    async def generate(_profile, _job):
        return tailored_result()

    def build(_result, _profile, app_id):
        path = tmp_path / f"{app_id}_resume.pdf"
        path.write_bytes(b"%PDF mock")
        return str(path)

    monkeypatch.setattr(
        "app.api.v1.applications.generate_tailored_document", generate
    )
    monkeypatch.setattr("app.api.v1.applications.build_resume_pdf", build)
    prepared = await api_client.post(
        f"/api/v1/applications/{application_id}/prepare",
        headers=headers,
    )
    assert prepared.status_code == 200
    assert prepared.json()["status"] == ApplicationStatus.PENDING_APPROVAL.value

    invalid_jump = await api_client.patch(
        f"/api/v1/applications/{application_id}/status",
        json={"status": ApplicationStatus.APPLIED.value},
        headers=headers,
    )
    assert invalid_jump.status_code == 400

    missing_reference = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={},
        headers=headers,
    )
    assert missing_reference.status_code == 422

    approved = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={"confirmation_reference": "submitted-123"},
        headers=headers,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == ApplicationStatus.APPLIED.value
    assert approved.json()["confirmation_reference"] == "submitted-123"
    assert approved.json()["applied_at"]

    advanced = await api_client.patch(
        f"/api/v1/applications/{application_id}/status",
        json={
            "status": ApplicationStatus.INTERVIEW.value,
            "notes": "Interview scheduled",
            "follow_up_date": "2026-12-01",
        },
        headers=headers,
    )
    assert advanced.status_code == 200
    assert advanced.json()["status"] == ApplicationStatus.INTERVIEW.value
    assert advanced.json()["notes"] == "Interview scheduled"

    duplicate_approval = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={"confirmation_reference": "submitted-456"},
        headers=headers,
    )
    assert duplicate_approval.status_code == 400


@pytest.mark.asyncio
async def test_daily_outreach_cap_returns_429_without_sending(
    api_client,
    session_factory,
    monkeypatch,
) -> None:
    application_id, _, _ = await add_application(
        session_factory, ApplicationStatus.APPLIED
    )
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add_all(
            [
                OutreachEmail(
                    application_id=application_id,
                    email_status=EmailStatus.SENT,
                    sent_at=now - timedelta(hours=12),
                    gmail_message_id=f"sent-{index}",
                )
                for index in range(15)
            ]
        )
        pending = OutreachEmail(
            application_id=application_id,
            email_status=EmailStatus.APPROVED,
            gmail_draft_id="gmail-draft-id",
            hr_email="hr@example.test",
        )
        session.add(pending)
        await session.commit()
        outreach_id = pending.id

    class GmailMustNotSend:
        is_configured = True

        async def send_draft(self, _draft_id):
            pytest.fail("Gmail must not be called after the daily cap is reached")

    monkeypatch.setattr(
        "app.api.v1.outreach.GmailClient", lambda: GmailMustNotSend()
    )
    response = await api_client.post(
        f"/api/v1/outreach/{outreach_id}/send",
        headers=admin_headers(),
    )

    assert response.status_code == 429


@pytest.mark.asyncio
async def test_outreach_draft_is_saved_without_unconfigured_gmail(
    api_client,
    session_factory,
    monkeypatch,
) -> None:
    application_id, _, _ = await add_application(
        session_factory, ApplicationStatus.APPLIED
    )

    async def write_draft(**_kwargs):
        return OutreachDraftResult(
            subject="Python role",
            body_text="I am interested in the backend role.",
        )

    class UnconfiguredGmail:
        is_configured = False

        async def create_draft(self, **_kwargs):
            pytest.fail("Unconfigured Gmail should be skipped")

    monkeypatch.setattr(
        "app.api.v1.outreach.write_outreach_draft", write_draft
    )
    monkeypatch.setattr(
        "app.api.v1.outreach.GmailClient", lambda: UnconfiguredGmail()
    )
    response = await api_client.post(
        "/api/v1/outreach/draft",
        headers=admin_headers(),
        json={
            "application_id": str(application_id),
            "hr_name": "Taylor Recruiter",
            "hr_role": "Hiring Manager",
            "hr_email": "taylor@example.test",
            "source_verification": "https://example.test/team",
        },
    )

    assert response.status_code == 200
    assert response.json()["email_status"] == EmailStatus.DRAFT.value
    assert response.json()["gmail_draft_id"] is None
    assert response.json()["source_verification"] == "https://example.test/team"


@pytest.mark.asyncio
async def test_public_stats_returns_only_aggregate_metrics(
    api_client, session_factory
) -> None:
    profile_data = make_profile()
    profile = MasterProfile(
        version_tag="stats-v1",
        raw_markdown="# Stats profile",
        parsed_json=profile_data.model_dump(mode="json"),
        is_active=True,
    )
    eligible_job = make_job(source="greenhouse")
    ineligible_job = make_job(source="lever")
    async with session_factory() as session:
        session.add_all([profile, eligible_job, ineligible_job])
        await session.flush()
        eligible_analysis = MatchAnalysis(
            job_id=eligible_job.id,
            profile_id=profile.id,
            match_score=80,
            match_tier=MatchTier.STRONG,
            is_eligible=True,
        )
        ineligible_analysis = MatchAnalysis(
            job_id=ineligible_job.id,
            profile_id=profile.id,
            match_score=30,
            match_tier=MatchTier.INELIGIBLE,
            is_eligible=False,
        )
        session.add_all([eligible_analysis, ineligible_analysis])
        await session.flush()
        session.add_all(
            [
                Application(
                    job_id=eligible_job.id,
                    analysis_id=eligible_analysis.id,
                    status=ApplicationStatus.SHORTLISTED,
                ),
                Application(
                    job_id=ineligible_job.id,
                    analysis_id=ineligible_analysis.id,
                    status=ApplicationStatus.ANALYZED,
                ),
            ]
        )
        await session.commit()

    response = await api_client.get("/api/v1/public/stats")
    assert response.status_code == 200
    stats = response.json()
    assert stats == {
        "total_jobs_discovered": 2,
        "jobs_analyzed": 2,
        "eligible_jobs": 1,
        "ineligible_jobs": 1,
        "average_match_score": 55.0,
        "status_funnel": {
            "Discovered": 0,
            "Analyzed": 1,
            "Shortlisted": 1,
            "Pending Approval": 0,
            "Applied": 0,
            "Application Failed": 0,
            "HR Contacted": 0,
            "Interview": 0,
            "Rejected": 0,
            "Selected": 0,
            "Withdrawn": 0,
        },
        "source_breakdown": {"greenhouse": 1, "lever": 1},
    }
    assert "candidate@example.test" not in response.text


@pytest.mark.asyncio
async def test_gmail_client_creates_and_sends_draft_with_mock_transport() -> None:
    calls: list[tuple[str, str, dict]] = []

    async def handle_request(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth.example.test":
            return httpx.Response(
                200, json={"access_token": "test-token", "expires_in": 3600}
            )
        payload = json.loads(request.content.decode("utf-8"))
        calls.append((request.method, request.url.path, payload))
        if request.url.path.endswith("/drafts"):
            return httpx.Response(200, json={"id": "draft-1"})
        return httpx.Response(200, json={"id": "message-1"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle_request)
    ) as client:
        gmail = GmailClient(
            client_id="client",
            client_secret="secret",
            refresh_token="refresh",
            token_uri="https://oauth.example.test/token",
            client=client,
        )
        draft = await gmail.create_draft(
            "hr@example.test",
            "Hello",
            "A short message",
        )
        sent = await gmail.send_draft(draft["id"])

    assert sent["id"] == "message-1"
    assert calls[0][1].endswith("/drafts")
    raw_message = calls[0][2]["message"]["raw"]
    decoded_message = base64.urlsafe_b64decode(raw_message)
    parsed_message = message_from_bytes(decoded_message)
    assert parsed_message["To"] == "hr@example.test"
    assert parsed_message["Subject"] == "Hello"
    assert calls[1] == (
        "POST",
        "/gmail/v1/users/me/drafts/send",
        {"id": "draft-1"},
    )
