import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import Base
from app.db.models import (
    Application,
    ApplicationStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
    MatchTier,
)
from app.db.session import create_db_engine
from app.schemas.ai_outputs import JobMatchResult
from app.schemas.profile import Profile
from app.services.ai import llm_router
from app.services.ai.matcher import analyze_pending_jobs


@pytest_asyncio.fixture
async def session():
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as db_session:
        yield db_session
    await engine.dispose()


def make_profile() -> MasterProfile:
    profile = Profile(
        basics={
            "name": "Test Candidate",
            "location": "India",
            "email": "private@example.test",
            "phone": "+1-555-0100",
        },
        target_roles=["Python Backend Developer"],
        preferences={"target_salary": "INR 20,000"},
        skills=["Python", "FastAPI", "PostgreSQL"],
        projects=[
            {
                "name": "API project",
                "description": "Built a REST API.",
                "technologies": ["Python", "FastAPI"],
            }
        ],
        education=[{"institution": "Test University", "degree": "B.Tech"}],
    )
    return MasterProfile(
        version_tag="test-v1",
        raw_markdown="# Test profile",
        parsed_json=profile.model_dump(mode="json"),
        is_active=True,
    )


def make_job(**overrides) -> Job:
    values = {
        "fingerprint": uuid.uuid4().hex,
        "source": "tests",
        "company_name": "Example Corp",
        "job_title": "Python Backend Developer",
        "job_url": f"https://example.com/jobs/{uuid.uuid4()}",
        "is_remote": True,
        "description_clean": "Build Python APIs with FastAPI and PostgreSQL.",
    }
    values.update(overrides)
    return Job(**values)


def strong_result() -> JobMatchResult:
    return JobMatchResult(
        match_score=92,
        match_tier="Strong",
        is_eligible=True,
        ineligibility_reasons=[],
        matched_skills=["Python", "FastAPI", "PostgreSQL"],
        missing_skills=[],
        score_explanation="The verified project and skills match the API requirements.",
    )


@pytest.mark.asyncio
async def test_strong_match_is_saved_and_shortlisted(session, monkeypatch) -> None:
    profile = make_profile()
    job = make_job()
    session.add_all([profile, job])
    await session.commit()

    async def generate(**kwargs):
        assert kwargs["response_model"] is JobMatchResult
        assert "private@example.test" not in kwargs["prompt"]
        assert "+1-555-0100" not in kwargs["prompt"]
        assert "Test Candidate" not in kwargs["prompt"]
        assert '"location": "India"' not in kwargs["prompt"]
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    assert len(analyses) == 1
    analysis = analyses[0]
    assert analysis.match_score == 92
    assert analysis.match_tier is MatchTier.STRONG
    assert analysis.is_eligible is True
    application = await session.scalar(
        select(Application).where(Application.job_id == job.id)
    )
    assert application is not None
    assert application.status is ApplicationStatus.SHORTLISTED
    assert application.analysis_id == analysis.id


@pytest.mark.asyncio
async def test_us_only_restriction_overrides_model_eligibility(
    session, monkeypatch
) -> None:
    profile = make_profile()
    job = make_job(
        description_clean="This position is open to US citizens only."
    )
    session.add_all([profile, job])
    await session.commit()

    async def generate(**kwargs):
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    analysis = analyses[0]
    assert analysis.match_tier is MatchTier.INELIGIBLE
    assert analysis.is_eligible is False
    assert any("restricts hiring" in reason for reason in analysis.ineligibility_reasons)
    application = await session.scalar(
        select(Application).where(Application.job_id == job.id)
    )
    assert application is not None
    assert application.status is ApplicationStatus.ANALYZED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("job_overrides", "reason_fragment"),
    [
        ({"experience_min_years": 3}, "years of experience"),
        (
            {
                "description_clean": "Must work onsite.",
                "location_raw": "New York, USA",
                "is_remote": False,
            },
            "outside india",
        ),
        (
            {"description_clean": "Must be authorized to work in the US."},
            "unconfirmed",
        ),
    ],
)
async def test_mandatory_eligibility_rules_override_model(
    session, monkeypatch, job_overrides, reason_fragment
) -> None:
    session.add_all([make_profile(), make_job(**job_overrides)])
    await session.commit()

    async def generate(**kwargs):
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    assert analyses[0].is_eligible is False
    assert analyses[0].match_tier is MatchTier.INELIGIBLE
    assert any(
        reason_fragment in reason.lower()
        for reason in analyses[0].ineligibility_reasons
    )


@pytest.mark.asyncio
async def test_onsite_india_role_remains_eligible(session, monkeypatch) -> None:
    job = make_job(
        location_raw="Lucknow, India",
        is_remote=False,
        description_clean="Must work onsite in Lucknow. Build Python APIs.",
    )
    session.add_all([make_profile(), job])
    await session.commit()

    async def generate(**kwargs):
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    assert analyses[0].is_eligible is True
    assert analyses[0].match_tier is MatchTier.STRONG
    application = await session.scalar(
        select(Application).where(Application.job_id == job.id)
    )
    assert application is not None
    assert application.status is ApplicationStatus.SHORTLISTED


@pytest.mark.asyncio
async def test_worldwide_remote_role_remains_eligible(session, monkeypatch) -> None:
    job = make_job(location_raw="Worldwide", is_remote=True)
    session.add_all([make_profile(), job])
    await session.commit()

    async def generate(**kwargs):
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    assert analyses[0].is_eligible is True
    assert analyses[0].match_tier is MatchTier.STRONG


@pytest.mark.asyncio
async def test_score_of_60_is_shortlisted(session, monkeypatch) -> None:
    job = make_job()
    session.add_all([make_profile(), job])
    await session.commit()

    result = strong_result()
    result.match_score = 60
    result.match_tier = "Moderate"

    async def generate(**kwargs):
        return result

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session)

    assert analyses[0].is_eligible is True
    application = await session.scalar(
        select(Application).where(Application.job_id == job.id)
    )
    assert application is not None
    assert application.status is ApplicationStatus.SHORTLISTED


@pytest.mark.asyncio
async def test_keyword_matched_jobs_are_analyzed_before_older_unrelated_jobs(
    session, monkeypatch
) -> None:
    profile = make_profile()
    older_unrelated = make_job(
        job_title="Account Manager",
        description_clean="Manage client accounts and email campaigns.",
        discovered_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    newer_matching = make_job(
        job_title="Backend Engineer",
        description_clean="Build Python services with FastAPI and PostgreSQL.",
        discovered_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
    )
    session.add_all([profile, older_unrelated, newer_matching])
    await session.commit()

    async def generate(**kwargs):
        return strong_result()

    monkeypatch.setattr("app.services.ai.matcher.generate_structured", generate)
    analyses = await analyze_pending_jobs(session, limit=1)

    assert len(analyses) == 1
    assert analyses[0].job_id == newer_matching.id
    assert analyses[0].job_id != older_unrelated.id


@pytest.mark.asyncio
async def test_gemini_failure_falls_back_to_openrouter(monkeypatch) -> None:
    calls: list[str] = []

    async def gemini(*args):
        calls.append("gemini")
        raise TimeoutError("simulated Gemini timeout")

    async def openrouter(*args):
        calls.append("openrouter")
        return strong_result()

    async def no_wait():
        return None

    async def no_backoff(_attempt):
        return None

    monkeypatch.setattr(llm_router.settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(
        llm_router.settings, "OPENROUTER_API_KEY", "test-openrouter-key"
    )
    monkeypatch.setattr(llm_router, "_generate_with_gemini", gemini)
    monkeypatch.setattr(llm_router, "_generate_with_openrouter", openrouter)
    monkeypatch.setattr(llm_router, "_wait_for_rate_limit", no_wait)
    monkeypatch.setattr(llm_router, "_exponential_backoff", no_backoff)

    result = await llm_router.generate_structured(
        prompt="test",
        system_instruction="test",
        response_model=JobMatchResult,
    )

    assert result.match_score == 92
    assert calls == ["gemini", "gemini", "gemini", "openrouter"]


@pytest.mark.asyncio
async def test_gemini_quota_error_tries_secondary_model_before_openrouter(
    monkeypatch,
) -> None:
    calls: list[str] = []

    class QuotaError(Exception):
        status_code = 429

        def __str__(self) -> str:
            return "RESOURCE_EXHAUSTED"

    async def gemini(*args):
        model = args[4]
        calls.append(model)
        if model == "gemini-primary-test":
            raise QuotaError()
        return strong_result()

    async def no_wait():
        return None

    async def no_backoff(_attempt):
        return None

    monkeypatch.setattr(llm_router.settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(llm_router.settings, "GEMINI_MODEL", "gemini-primary-test")
    monkeypatch.setattr(llm_router.settings, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(llm_router, "_generate_with_gemini", gemini)
    monkeypatch.setattr(llm_router, "_wait_for_rate_limit", no_wait)
    monkeypatch.setattr(llm_router, "_exponential_backoff", no_backoff)

    result = await llm_router.generate_structured(
        prompt="test",
        system_instruction="test",
        response_model=JobMatchResult,
    )

    assert result.match_score == 92
    assert calls == ["gemini-primary-test", "gemini-2.5-flash"]


@pytest.mark.asyncio
async def test_openrouter_404_and_429_fall_back_through_free_models(
    monkeypatch,
) -> None:
    calls: list[str] = []

    class ProviderError(Exception):
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

        def __str__(self) -> str:
            return f"HTTP {self.status_code}"

    async def openrouter(*args):
        model = args[4]
        calls.append(model)
        if model == "openrouter/free":
            raise ProviderError(404)
        if model == "meta-llama/llama-3.3-70b-instruct:free":
            raise ProviderError(429)
        return strong_result()

    async def no_wait():
        return None

    async def no_backoff(_attempt):
        return None

    monkeypatch.setattr(llm_router.settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(
        llm_router.settings, "OPENROUTER_API_KEY", "test-openrouter-key"
    )
    monkeypatch.setattr(llm_router.settings, "OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.setattr(llm_router, "_generate_with_openrouter", openrouter)
    monkeypatch.setattr(llm_router, "_wait_for_rate_limit", no_wait)
    monkeypatch.setattr(llm_router, "_exponential_backoff", no_backoff)

    result = await llm_router.generate_structured(
        prompt="test",
        system_instruction="test",
        response_model=JobMatchResult,
    )

    assert result.match_score == 92
    assert calls == [
        "openrouter/free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-3-27b-it:free",
    ]
