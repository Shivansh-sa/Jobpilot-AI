import base64
import csv
import json
import uuid
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from io import StringIO
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reportlab.pdfgen.canvas import Canvas

from app.api.v1 import applications as applications_api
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
from app.services import application_dispatch
from app.services.discovery import hr_email_finder
from app.services.documents.pdf_builder import build_resume_pdf
from app.services.gmail.client import GmailClient, GmailError
from app.services.outreach import reporting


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
async def api_client(session_factory, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_SHEET_WEBHOOK_URL", None)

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


def test_ai_and_auto_analyzer_defaults_are_quota_conscious() -> None:
    config = Settings(_env_file=None)

    assert config.OPENROUTER_MODEL == "openrouter/free"
    assert config.AUTO_ANALYZE_INTERVAL_SECONDS == 120
    assert config.AUTO_ANALYZE_BATCH_SIZE == 1


@pytest.mark.asyncio
async def test_hr_email_finder_extracts_hiring_address_not_support() -> None:
    job = make_job(
        description_clean=(
            "For technical help email support@example.test. "
            "Applications: careers@example.test or noreply@example.test."
        )
    )

    assert (
        await hr_email_finder.find_hr_email_for_job(job)
        == "careers@example.test"
    )


@pytest.mark.asyncio
async def test_hr_email_finder_extracts_hiring_address_from_apply_url() -> None:
    job = make_job(apply_url="mailto:talent@example.test")

    assert await hr_email_finder.find_hr_email_for_job(job) == "talent@example.test"


@pytest.mark.asyncio
async def test_hr_email_finder_scrapes_career_contact_page(monkeypatch) -> None:
    async def public_url(_url: str) -> bool:
        return True

    async def fetch(_client, url: str):
        if url.endswith("/contact"):
            return "<p>Recruiting: recruiting@company.test</p>", url
        return '<a href="/contact">Contact our team</a>', url

    monkeypatch.setattr(hr_email_finder, "_is_public_url", public_url)
    monkeypatch.setattr(hr_email_finder, "_fetch_html", fetch)
    job = make_job(
        description_clean="For help, contact support@example.test.",
        apply_url="https://company.test/apply",
        job_url="https://company.test/jobs/role",
    )

    assert (
        await hr_email_finder.find_hr_email_for_job(job)
        == "recruiting@company.test"
    )


@pytest.mark.asyncio
async def test_hr_email_finder_uses_mx_checked_careers_fallback(
    monkeypatch,
) -> None:
    async def public_url(_url: str) -> bool:
        return True

    async def no_page(_client, _url: str):
        return None

    async def has_mx(_domain: str) -> bool:
        return True

    monkeypatch.setattr(hr_email_finder, "_is_public_url", public_url)
    monkeypatch.setattr(hr_email_finder, "_fetch_html", no_page)
    monkeypatch.setattr(hr_email_finder, "_has_mx_record", has_mx)
    job = make_job(apply_url="https://company.test/apply")

    assert (
        await hr_email_finder.find_hr_email_for_job(job)
        == "careers@company.test"
    )


@pytest.mark.asyncio
async def test_google_sheet_webhook_posts_expected_entry(
    monkeypatch,
) -> None:
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url: str, *, json: dict):
            captured["url"] = url
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr(
        settings, "GOOGLE_SHEET_WEBHOOK_URL", "https://hooks.example.test/jobpilot"
    )
    monkeypatch.setattr(
        reporting.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeClient(),
    )

    await reporting.push_application_to_google_sheet(
        {
            "date": "2026-12-04",
            "company": "Example Corp",
            "role": "Backend Developer",
            "hr_email": "careers@example.test",
            "apply_link": "https://example.test/apply",
            "channel": "cold_email",
            "status": "Applied",
            "ignored": "extra",
        }
    )

    assert captured["url"] == "https://hooks.example.test/jobpilot"
    assert captured["json"] == {
        "date": "2026-12-04",
        "company": "Example Corp",
        "role": "Backend Developer",
        "hr_email": "careers@example.test",
        "apply_link": "https://example.test/apply",
        "channel": "cold_email",
        "status": "Applied",
    }


@pytest.mark.asyncio
async def test_google_sheet_webhook_failure_does_not_raise(
    monkeypatch,
    caplog,
) -> None:
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url: str, *, json: dict):
            request = httpx.Request("POST", url)
            response = httpx.Response(503, request=request)
            raise httpx.HTTPStatusError(
                "webhook unavailable",
                request=request,
                response=response,
            )

    monkeypatch.setattr(
        settings, "GOOGLE_SHEET_WEBHOOK_URL", "https://hooks.example.test/jobpilot"
    )
    monkeypatch.setattr(
        reporting.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeClient(),
    )

    await reporting.push_application_to_google_sheet({"company": "Example Corp"})

    assert "Google Sheets webhook sync failed" in caplog.text


def test_daily_log_timezone_falls_back_to_utc(monkeypatch) -> None:
    monkeypatch.setattr(settings, "APPLIED_LOG_TIMEZONE", "Invalid/Timezone")

    assert applications_api._local_timezone() is timezone.utc
    assert applications_api._local_timezone_name() == "UTC"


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

    async def cleanup(_session):
        called.append("cleanup")

    async def dispose():
        called.append("dispose")

    monkeypatch.setattr("app.main.init_db", initialize)
    monkeypatch.setattr("app.main.seed_master_profile", seed)
    monkeypatch.setattr("app.main.cleanup_irrelevant_jobs", cleanup)
    monkeypatch.setattr("app.main.dispose_db", dispose)
    monkeypatch.setattr(settings, "AUTO_ANALYZE_ENABLED", False)

    async with lifespan(app):
        assert called == ["initialize", "seed", "cleanup"]
    assert called == ["initialize", "seed", "cleanup", "dispose"]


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


@pytest.mark.asyncio
async def test_doc_generator_builds_verified_fallback_when_llms_fail(
    monkeypatch,
    caplog,
) -> None:
    async def fail(**_kwargs):
        raise RuntimeError("all configured providers exhausted")

    monkeypatch.setattr(doc_generator, "generate_structured", fail)
    profile = make_profile()
    job = make_job()

    result = await doc_generator.generate_tailored_document(profile, job)

    assert result.selected_skills == ["Python"]
    assert result.tailored_experience[0]["role"] == "Backend Intern"
    assert result.tailored_projects[0]["name"] == "Verified API"
    assert "Python Backend Developer" in result.professional_summary
    assert "Example Corp" in result.professional_summary
    assert "Python Backend Developer" in result.cover_letter_text
    assert "Example Corp" in result.cover_letter_text
    assert result.cover_letter_text.endswith("Sincerely,\nTest Candidate")
    assert "using verified profile fallback" in caplog.text


def test_cold_email_is_personalized_and_within_requested_word_count() -> None:
    draft = doc_generator.generate_cold_email(make_profile(), make_job())

    assert "Python Backend Developer" in draft.subject
    assert "Example Corp" in draft.subject
    assert "Python, FastAPI, and AI" in draft.body_text
    assert "Propques CRM" in draft.body_text
    assert "ISRO Hackathon" in draft.body_text
    assert "brief conversation next week" in draft.body_text
    assert 120 <= len(draft.body_text.split()) <= 160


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
async def test_application_approval_requires_preparation_and_email_recipient(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(settings, "APPLICATION_EMAIL_TO", "")
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "APPLICATION_FROM_EMAIL", "")
    monkeypatch.setattr(settings, "SMTP_HOST", "")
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

    missing_recipient = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={},
        headers=headers,
    )
    assert missing_recipient.status_code == 400

    approved = await api_client.post(
        f"/api/v1/applications/{application_id}/mark-applied",
        json={"confirmation_reference": "submitted-123"},
        headers=headers,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == ApplicationStatus.APPLIED.value
    assert approved.json()["channel"] == "portal"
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
async def test_resume_download_is_authenticated_scoped_and_returns_pdf(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_id, _, _ = await add_application(
        session_factory, ApplicationStatus.PENDING_APPROVAL
    )
    resume_dir = tmp_path / "generated_resumes"
    resume_dir.mkdir()
    monkeypatch.setattr(
        "app.services.documents.pdf_builder.GENERATED_RESUMES_DIR",
        resume_dir,
    )
    missing = await api_client.get(
        f"/api/v1/applications/{application_id}/resume",
        headers=admin_headers(),
    )
    assert missing.status_code == 404
    resume_path = resume_dir / "tailored_resume.pdf"
    resume_path.write_bytes(b"%PDF tailored")
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application is not None
        application.resume_version_path = str(resume_path)
        await session.commit()

    response = await api_client.get(
        f"/api/v1/applications/{application_id}/resume",
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == b"%PDF tailored"
    assert "Example_Corp_Python_Backend_Developer_resume.pdf" in response.headers[
        "content-disposition"
    ]

    outside_path = tmp_path / "outside.pdf"
    outside_path.write_bytes(b"%PDF outside")
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application is not None
        application.resume_version_path = str(outside_path)
        await session.commit()
    rejected = await api_client.get(
        f"/api/v1/applications/{application_id}/resume",
        headers=admin_headers(),
    )
    assert rejected.status_code == 404


@pytest.mark.asyncio
async def test_approve_records_auto_email_dry_run_and_daily_log(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
    caplog,
) -> None:
    caplog.set_level("INFO", logger="app.services.application_dispatch")
    application_id, _, _ = await add_application(
        session_factory, ApplicationStatus.PENDING_APPROVAL
    )
    resume_dir = tmp_path / "generated_resumes"
    resume_dir.mkdir()
    monkeypatch.setattr(
        "app.services.documents.pdf_builder.GENERATED_RESUMES_DIR",
        resume_dir,
    )
    resume_path = resume_dir / "tailored_resume.pdf"
    resume_path.write_bytes(b"%PDF tailored")
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "APPLICATION_FROM_EMAIL", "")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application is not None
        application.resume_version_path = str(resume_path)
        session.add(
            OutreachEmail(
                application_id=application_id,
                hr_email="recruiter@example.test",
                email_status=EmailStatus.DRAFT,
            )
        )
        await session.commit()

    response = await api_client.post(
        f"/api/v1/applications/{application_id}/approve",
        json={},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.json()["status"] == ApplicationStatus.APPLIED.value
    assert response.json()["application_method"] == "auto_email"
    assert response.json()["channel"] == "auto_email"
    assert response.json()["applied_at"]
    assert "attachment=True" in caplog.text

    log = await api_client.get(
        "/api/v1/applications/daily-log",
        headers=admin_headers(),
    )
    assert log.status_code == 200
    today = next(group for group in log.json()["groups"] if group["date"] == log.json()["today"])
    assert today["count"] == 1
    assert today["items"][0]["id"] == str(application_id)
    assert today["items"][0]["channel"] == "auto_email"
    assert today["items"][0]["company"] == "Example Corp"
    assert today["items"][0]["match_score"] == 90


@pytest.mark.asyncio
async def test_mark_applied_records_portal_and_daily_groups_start_today(
    api_client,
    session_factory,
) -> None:
    today_id, _, _ = await add_application(
        session_factory, ApplicationStatus.PENDING_APPROVAL
    )
    older_id, _, _ = await add_application(
        session_factory, ApplicationStatus.PENDING_APPROVAL
    )
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        today_application = await session.get(Application, today_id)
        older_application = await session.get(Application, older_id)
        assert today_application is not None and older_application is not None
        older_application.applied_at = now - timedelta(days=1)
        older_application.application_method = "auto_email"
        older_application.status = ApplicationStatus.INTERVIEW
        await session.commit()

    marked = await api_client.post(
        f"/api/v1/applications/{today_id}/mark-applied",
        json={},
        headers=admin_headers(),
    )
    assert marked.status_code == 200
    assert marked.json()["status"] == ApplicationStatus.APPLIED.value
    assert marked.json()["channel"] == "portal"
    assert marked.json()["applied_at"]

    log = await api_client.get(
        "/api/v1/applications/daily-log",
        headers=admin_headers(),
    )
    assert log.status_code == 200
    groups = log.json()["groups"]
    assert groups[0]["date"] == log.json()["today"]
    assert groups[0]["count"] == 1
    assert groups[0]["items"][0]["channel"] == "portal"
    assert groups[1]["date"] < groups[0]["date"]
    assert groups[1]["items"][0]["status"] == ApplicationStatus.INTERVIEW.value


@pytest.mark.asyncio
async def test_daily_summary_email_includes_hr_email_and_apply_link(
    session_factory,
    monkeypatch,
) -> None:
    application_id, job_id, _ = await add_application(
        session_factory, ApplicationStatus.APPLIED
    )
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        job = await session.get(Job, job_id)
        assert application is not None and job is not None
        application.status = ApplicationStatus.HR_CONTACTED
        application.application_method = "cold_email"
        application.applied_at = now
        job.apply_url = "https://example.test/role/apply"
        session.add(
            OutreachEmail(
                application_id=application_id,
                hr_email="careers@example.test",
                subject="Application",
                body_text="Cold email",
                email_status=EmailStatus.SENT,
                sent_at=now,
            )
        )
        await session.commit()

    captured: dict = {}

    async def send_email(
        recipient: str,
        subject: str,
        body_text: str,
        *,
        body_html: str | None = None,
    ) -> str:
        captured.update(
            {
                "recipient": recipient,
                "subject": subject,
                "text": body_text,
                "html": body_html,
            }
        )
        return "mock-delivery"

    monkeypatch.setattr(reporting, "send_email_message", send_email)
    target_date = reporting._to_local(now).date()
    async with session_factory() as session:
        result = await reporting.send_daily_summary_email(
            session,
            target_date=target_date,
            recipient="reports@example.test",
        )

    assert result == {
        "recipient": "reports@example.test",
        "date": target_date.isoformat(),
        "count": 1,
    }
    assert "careers@example.test" in captured["text"]
    assert "https://example.test/role/apply" in captured["text"]
    assert "<table" in captured["html"]
    assert "careers@example.test" in captured["html"]
    assert '<a href="https://example.test/role/apply">' in captured["html"]


@pytest.mark.asyncio
async def test_daily_summary_email_endpoint_returns_send_result(
    api_client,
    monkeypatch,
) -> None:
    report_date = datetime.now(timezone.utc).date().isoformat()

    async def send_summary(_session):
        return {
            "recipient": "reports@example.test",
            "date": report_date,
            "count": 3,
        }

    monkeypatch.setattr(
        applications_api, "send_daily_summary_email", send_summary
    )
    response = await api_client.post(
        "/api/v1/applications/daily-log/send-email",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "sent",
        "recipient": "reports@example.test",
        "date": report_date,
        "count": 3,
    }


@pytest.mark.asyncio
async def test_applied_jobs_csv_export_includes_hr_and_apply_link(
    api_client,
    session_factory,
) -> None:
    application_id, job_id, _ = await add_application(
        session_factory, ApplicationStatus.APPLIED
    )
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        job = await session.get(Job, job_id)
        assert application is not None and job is not None
        application.application_method = "cold_email"
        application.applied_at = now
        job.apply_url = "https://example.test/apply-now"
        session.add(
            OutreachEmail(
                application_id=application_id,
                hr_email="talent@example.test",
                subject="Application",
                body_text="Cold email",
                email_status=EmailStatus.SENT,
                sent_at=now,
            )
        )
        await session.commit()

    response = await api_client.get(
        "/api/v1/applications/daily-log/export.csv",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.DictReader(StringIO(response.text.lstrip("\ufeff"))))
    assert rows[0]["Company"] == "Example Corp"
    assert rows[0]["Role"] == "Python Backend Developer"
    assert rows[0]["HR Email"] == "talent@example.test"
    assert rows[0]["Apply Link"] == "https://example.test/apply-now"
    assert rows[0]["Channel"] == "cold_email"


@pytest.mark.asyncio
async def test_browser_agent_submission_updates_application_and_daily_log(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_id, _, _ = await add_application(
        session_factory, ApplicationStatus.PENDING_APPROVAL
    )
    resume = tmp_path / "tailored.pdf"
    resume.write_bytes(b"%PDF")
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application is not None
        application.resume_version_path = str(resume)
        await session.commit()

    monkeypatch.setattr(
        applications_api,
        "resolve_resume_pdf_path",
        lambda _path: resume,
    )

    async def needs_human(_job, _application, _profile, _resume_pdf_path):
        return {
            "status": "needs_human_input",
            "reason": "CAPTCHA requires manual verification.",
            "screenshot_path": str(tmp_path / "needs-human.png"),
        }

    monkeypatch.setattr(applications_api, "apply_via_browser", needs_human)
    paused = await api_client.post(
        f"/api/v1/applications/{application_id}/auto-apply-browser",
        headers=admin_headers(),
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "needs_human_input"
    assert paused.json()["reason"] == "CAPTCHA requires manual verification."
    assert paused.json()["application"]["status"] == ApplicationStatus.PENDING_APPROVAL.value
    assert paused.json()["application"]["applied_at"] is None

    async def submitted(_job, _application, _profile, resume_pdf_path):
        assert resume_pdf_path == str(resume)
        return {
            "status": "submitted",
            "channel": "browser_agent",
            "screenshot_path": str(tmp_path / "submitted.png"),
        }

    monkeypatch.setattr(applications_api, "apply_via_browser", submitted)
    response = await api_client.post(
        f"/api/v1/applications/{application_id}/auto-apply-browser",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "submitted"
    assert response.json()["application"]["status"] == ApplicationStatus.APPLIED.value
    assert response.json()["application"]["channel"] == "browser_agent"
    assert response.json()["application"]["applied_at"]

    daily_log = await api_client.get(
        "/api/v1/applications/daily-log",
        headers=admin_headers(),
    )
    today = next(
        group for group in daily_log.json()["groups"]
        if group["date"] == daily_log.json()["today"]
    )
    assert today["count"] == 1
    assert today["items"][0]["id"] == str(application_id)
    assert today["items"][0]["channel"] == "browser_agent"


@pytest.mark.asyncio
async def test_browser_agent_reuses_existing_resume_and_cover_letter(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_id, _, _ = await add_application(session_factory)
    resume = tmp_path / "existing-tailored.pdf"
    resume.write_bytes(b"%PDF")
    existing_cover_letter = "Existing tailored cover letter."
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application is not None
        application.resume_version_path = str(resume)
        application.cover_letter_text = existing_cover_letter
        await session.commit()

    monkeypatch.setattr(
        applications_api,
        "resolve_resume_pdf_path",
        lambda _path: resume,
    )

    async def unexpected_generation(_profile, _job):
        raise AssertionError("existing documents should be reused")

    async def pause_with_existing_documents(
        _job,
        application,
        _profile,
        resume_pdf_path,
    ):
        assert resume_pdf_path == str(resume)
        assert application.cover_letter_text == existing_cover_letter
        return {
            "status": "needs_human_input",
            "reason": "Manual review required.",
            "screenshot_path": str(tmp_path / "manual-review.png"),
        }

    monkeypatch.setattr(
        applications_api, "generate_tailored_document", unexpected_generation
    )
    monkeypatch.setattr(
        applications_api, "apply_via_browser", pause_with_existing_documents
    )

    response = await api_client.post(
        f"/api/v1/applications/{application_id}/auto-apply-browser",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "needs_human_input"
    assert response.json()["application"]["status"] == ApplicationStatus.PENDING_APPROVAL.value
    assert response.json()["application"]["cover_letter_text"] == existing_cover_letter


@pytest.mark.asyncio
async def test_cold_mail_batch_sends_attachment_marks_applied_and_syncs_sheet(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_id, job_id, _ = await add_application(session_factory)
    resume = tmp_path / "tailored-resume.pdf"
    resume.write_bytes(b"%PDF cold-mail attachment")
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        job = await session.get(Job, job_id)
        assert application is not None and job is not None
        application.resume_version_path = str(resume)
        application.cover_letter_text = "Existing tailored cover letter."
        job.apply_url = "https://example.test/jobs/apply"
        await session.commit()

    sent: dict = {}
    sheet_entries: list[dict] = []

    async def find_email(_job) -> str:
        return "careers@example.test"

    async def send_email(
        recipient: str,
        subject: str,
        body_text: str,
        **kwargs,
    ) -> str:
        sent.update(
            {
                "recipient": recipient,
                "subject": subject,
                "body": body_text,
                **kwargs,
            }
        )
        return "mail-reference-123"

    async def push_sheet(entry: dict) -> None:
        sheet_entries.append(entry)

    monkeypatch.setattr(
        application_dispatch, "_resume_path", lambda _application: resume
    )
    monkeypatch.setattr(
        applications_api, "resolve_resume_pdf_path", lambda _path: resume
    )
    monkeypatch.setattr(applications_api, "find_hr_email_for_job", find_email)
    monkeypatch.setattr(applications_api, "send_email_message", send_email)
    monkeypatch.setattr(
        applications_api, "push_application_to_google_sheet", push_sheet
    )

    response = await api_client.post(
        "/api/v1/applications/cold-mail-batch?limit=1",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json()["sent"] == 1
    assert response.json()["items"][0]["status"] == "sent"
    assert response.json()["items"][0]["application"]["channel"] == "cold_email"
    assert sent["recipient"] == "careers@example.test"
    assert sent["attachment"] == b"%PDF cold-mail attachment"
    assert "Propques CRM" in sent["body"]
    assert "ISRO Hackathon" in sent["body"]
    assert 120 <= len(sent["body"].split()) <= 160
    assert sheet_entries[0]["hr_email"] == "careers@example.test"
    assert sheet_entries[0]["channel"] == "cold_email"

    async with session_factory() as session:
        application = await session.get(Application, application_id)
        outreach = await session.scalar(
            select(OutreachEmail).where(
                OutreachEmail.application_id == application_id,
                OutreachEmail.email_status == EmailStatus.SENT,
            )
        )
        assert application is not None
        assert application.status is ApplicationStatus.APPLIED
        assert application.confirmation_reference == "mail-reference-123"
        assert outreach is not None
        assert outreach.hr_email == "careers@example.test"

    daily_log = await api_client.get(
        "/api/v1/applications/daily-log",
        headers=admin_headers(),
    )
    today = next(
        group for group in daily_log.json()["groups"]
        if group["date"] == daily_log.json()["today"]
    )
    assert today["items"][0]["hr_email"] == "careers@example.test"
    assert today["items"][0]["apply_url"] == "https://example.test/jobs/apply"


@pytest.mark.asyncio
async def test_browser_agent_batch_processes_at_most_three(
    api_client,
    session_factory,
    monkeypatch,
    tmp_path,
) -> None:
    application_ids = []
    for _ in range(4):
        application_id, _, _ = await add_application(
            session_factory, ApplicationStatus.PENDING_APPROVAL
        )
        application_ids.append(application_id)

    resume = tmp_path / "tailored.pdf"
    resume.write_bytes(b"%PDF")
    async with session_factory() as session:
        for application_id in application_ids:
            application = await session.get(Application, application_id)
            assert application is not None
            application.resume_version_path = str(resume)
        await session.commit()

    monkeypatch.setattr(
        applications_api,
        "resolve_resume_pdf_path",
        lambda _path: resume,
    )
    applied_ids = []

    async def submitted(_job, application, _profile, _resume_pdf_path):
        applied_ids.append(application.id)
        return {
            "status": "submitted",
            "channel": "browser_agent",
            "screenshot_path": str(tmp_path / "submitted.png"),
        }

    monkeypatch.setattr(applications_api, "apply_via_browser", submitted)
    response = await api_client.post(
        "/api/v1/applications/auto-apply-batch",
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert len(applied_ids) == 3
    assert set(applied_ids).issubset(set(application_ids))
    async with session_factory() as session:
        applications = [
            await session.get(Application, application_id)
            for application_id in application_ids
        ]
    assert sum(
        application.status is ApplicationStatus.APPLIED
        for application in applications
    ) == 3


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
