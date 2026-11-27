import uuid

import pytest
import pytest_asyncio
from sqlalchemy import CheckConstraint, UniqueConstraint, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
from app.db.session import create_db_engine

EXPECTED_TABLES = {
    "master_profiles": {
        "id",
        "version_tag",
        "raw_markdown",
        "parsed_json",
        "is_active",
        "created_at",
    },
    "jobs": {
        "id",
        "fingerprint",
        "source",
        "external_id",
        "company_name",
        "job_title",
        "job_url",
        "apply_url",
        "location_raw",
        "is_remote",
        "salary_min",
        "salary_max",
        "salary_currency",
        "experience_min_years",
        "description_raw",
        "description_clean",
        "applicant_count",
        "applicant_count_is_estimate",
        "posted_at",
        "discovered_at",
    },
    "match_analyses": {
        "id",
        "job_id",
        "profile_id",
        "match_score",
        "match_tier",
        "is_eligible",
        "ineligibility_reasons",
        "matched_skills",
        "missing_skills",
        "score_explanation",
        "analyzed_at",
    },
    "applications": {
        "id",
        "job_id",
        "analysis_id",
        "status",
        "resume_version_path",
        "cover_letter_text",
        "application_method",
        "confirmation_reference",
        "applied_at",
        "follow_up_date",
        "notes",
        "updated_at",
    },
    "outreach_emails": {
        "id",
        "application_id",
        "hr_name",
        "hr_role",
        "hr_email",
        "source_verification",
        "gmail_draft_id",
        "gmail_message_id",
        "subject",
        "body_text",
        "email_status",
        "sent_at",
        "created_at",
    },
}


@pytest_asyncio.fixture
async def engine():
    test_engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield test_engine
    await test_engine.dispose()


@pytest_asyncio.fixture
async def session(engine):
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as db_session:
        yield db_session


def make_profile() -> MasterProfile:
    return MasterProfile(
        version_tag="v1",
        raw_markdown="# Master Profile",
        parsed_json={"basics": {"name": "Shivansh Srivastava"}},
    )


def make_job(
    fingerprint: str = "a" * 64,
    job_url: str = "https://example.com/jobs/1",
    **overrides,
) -> Job:
    values = {
        "fingerprint": fingerprint,
        "source": "test-source",
        "external_id": "ext-1",
        "company_name": "Acme Corp",
        "job_title": "Python Backend Developer",
        "job_url": job_url,
        "is_remote": True,
    }
    values.update(overrides)
    return Job(**values)


async def add_full_chain(session: AsyncSession):
    profile = make_profile()
    job = make_job()
    session.add_all([profile, job])
    await session.flush()

    analysis = MatchAnalysis(
        job_id=job.id,
        profile_id=profile.id,
        match_score=90,
        match_tier=MatchTier.STRONG,
        is_eligible=True,
        ineligibility_reasons=[],
        matched_skills=["Python", "FastAPI"],
        missing_skills=["Django"],
        score_explanation="Strong backend and API match.",
    )
    session.add(analysis)
    await session.flush()

    application = Application(
        job_id=job.id,
        analysis_id=analysis.id,
        status=ApplicationStatus.PENDING_APPROVAL,
    )
    session.add(application)
    await session.flush()

    outreach = OutreachEmail(
        application_id=application.id,
        hr_name="Jane Doe",
        hr_role="Recruiter",
        hr_email="jane@example.com",
        email_status=EmailStatus.DRAFT,
        subject="Application for Python Backend Developer",
        body_text="Hello Jane,",
    )
    session.add(outreach)
    await session.commit()
    return profile, job, analysis, application, outreach


def test_all_models_register_expected_tables_and_columns() -> None:
    assert set(Base.metadata.tables) == set(EXPECTED_TABLES)
    for table_name, expected_columns in EXPECTED_TABLES.items():
        actual_columns = set(Base.metadata.tables[table_name].columns.keys())
        assert actual_columns == expected_columns


def test_unique_constraints_are_registered() -> None:
    jobs = Base.metadata.tables["jobs"]
    job_unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in jobs.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("fingerprint",) in job_unique_columns
    assert ("job_url",) in job_unique_columns

    applications = Base.metadata.tables["applications"]
    application_unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in applications.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("job_id",) in application_unique_columns

    match_analyses = Base.metadata.tables["match_analyses"]
    check_expressions = [
        str(constraint.sqltext)
        for constraint in match_analyses.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert any("match_score" in expression for expression in check_expressions)


def test_foreign_keys_are_registered() -> None:
    expected_foreign_keys = {
        "match_analyses": {
            ("job_id", "jobs"),
            ("profile_id", "master_profiles"),
        },
        "applications": {
            ("job_id", "jobs"),
            ("analysis_id", "match_analyses"),
        },
        "outreach_emails": {("application_id", "applications")},
    }
    for table_name, expected in expected_foreign_keys.items():
        actual = {
            (foreign_key.parent.name, foreign_key.column.table.name)
            for foreign_key in Base.metadata.tables[table_name].foreign_keys
        }
        assert expected <= actual


@pytest.mark.asyncio
async def test_tables_exist_in_sqlite(engine) -> None:
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table'")
        )
        table_names = {row[0] for row in result}
    assert set(EXPECTED_TABLES) <= table_names


@pytest.mark.asyncio
async def test_sqlite_foreign_keys_are_enabled(session) -> None:
    result = await session.execute(text("PRAGMA foreign_keys"))
    assert result.scalar_one() == 1


@pytest.mark.asyncio
async def test_unique_fingerprint_constraint(session) -> None:
    session.add(make_job(fingerprint="f" * 64, job_url="https://example.com/jobs/1"))
    await session.commit()

    session.add(make_job(fingerprint="f" * 64, job_url="https://example.com/jobs/2"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


@pytest.mark.asyncio
async def test_unique_job_url_constraint(session) -> None:
    session.add(make_job(fingerprint="1" * 64, job_url="https://example.com/jobs/same"))
    await session.commit()

    session.add(make_job(fingerprint="2" * 64, job_url="https://example.com/jobs/same"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


@pytest.mark.asyncio
async def test_foreign_keys_are_enforced(session) -> None:
    orphan_analysis = MatchAnalysis(
        job_id=uuid.uuid4(),
        profile_id=uuid.uuid4(),
        match_score=50,
        match_tier=MatchTier.WEAK,
        is_eligible=False,
    )
    session.add(orphan_analysis)
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


@pytest.mark.asyncio
async def test_related_records_and_enum_values(session) -> None:
    _, job, analysis, application, outreach = await add_full_chain(session)

    assert await session.scalar(select(func.count()).select_from(MasterProfile)) == 1
    assert await session.scalar(select(func.count()).select_from(Job)) == 1
    assert await session.scalar(select(func.count()).select_from(MatchAnalysis)) == 1
    assert await session.scalar(select(func.count()).select_from(Application)) == 1
    assert await session.scalar(select(func.count()).select_from(OutreachEmail)) == 1

    stored_tier = await session.scalar(text("SELECT match_tier FROM match_analyses"))
    stored_status = await session.scalar(text("SELECT status FROM applications"))
    stored_email_status = await session.scalar(
        text("SELECT email_status FROM outreach_emails")
    )
    assert stored_tier == "Strong"
    assert stored_status == "Pending Approval"
    assert stored_email_status == "Draft"

    assert analysis.job_id == job.id
    assert application.analysis_id == analysis.id
    assert outreach.application_id == application.id


@pytest.mark.asyncio
async def test_match_score_range_constraint(session) -> None:
    profile = make_profile()
    job = make_job()
    session.add_all([profile, job])
    await session.flush()

    invalid_analysis = MatchAnalysis(
        job_id=job.id,
        profile_id=profile.id,
        match_score=101,
        match_tier=MatchTier.STRONG,
        is_eligible=True,
    )
    session.add(invalid_analysis)
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


@pytest.mark.asyncio
async def test_database_cascade_delete(session) -> None:
    _, job, _, _, _ = await add_full_chain(session)

    await session.execute(delete(Job).where(Job.id == job.id))
    await session.commit()

    assert await session.scalar(select(func.count()).select_from(MatchAnalysis)) == 0
    assert await session.scalar(select(func.count()).select_from(Application)) == 0
    assert await session.scalar(select(func.count()).select_from(OutreachEmail)) == 0
