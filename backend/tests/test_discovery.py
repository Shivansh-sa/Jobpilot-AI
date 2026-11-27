import base64
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import jobs as jobs_api
from app.core.config import settings
from app.core.security import create_access_token
from app.db.base import Base
from app.db.models import Job
from app.db.session import create_db_engine, get_db
from app.main import app
from app.services.discovery import runner as discovery_runner
from app.services.discovery.ats_feeds import (
    GreenhouseAdapter,
    LeverAdapter,
    RemoteOKAdapter,
    WeWorkRemotelyAdapter,
)
from app.services.discovery.base import JobSourceAdapter, NormalizedJob
from app.services.discovery.deduplicator import (
    clean_html,
    deduplicate_jobs,
    detect_country_block,
    generate_fingerprint,
    infer_experience_min_years,
    prefilter_job,
)
from app.services.discovery.gmail_alerts import (
    GmailAlertsAdapter,
    clean_url,
    parse_alert_email,
)
from app.services.discovery.runner import (
    DiscoveryResult,
    load_company_boards,
    run_discovery,
)
from app.services.gmail.client import GmailClient


def make_job(**overrides) -> NormalizedJob:
    values = {
        "source": "test",
        "company_name": "Acme AI",
        "job_title": "Python Backend Developer",
        "job_url": "https://example.com/jobs/1",
        "location_raw": "Remote",
        "is_remote": True,
        "description_clean": "Remote role. 2+ years of experience.",
    }
    values.update(overrides)
    return NormalizedJob(**values)


def b64url(value: str) -> str:
    return (
        base64.urlsafe_b64encode(value.encode("utf-8"))
        .decode("ascii")
        .rstrip("=")
    )


def make_gmail_message(
    message_id: str, html_body: str, sender: str, subject: str
) -> dict:
    return {
        "id": message_id,
        "threadId": message_id,
        "labelIds": ["UNREAD"],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {"data": b64url("Job alert")},
                },
                {
                    "mimeType": "text/html",
                    "body": {"data": b64url(html_body)},
                },
            ],
        },
    }


LINKEDIN_ALERT_HTML = """
<html><body>
<div>LinkedIn Job Alerts</div>
<table>
  <tr class="job-card">
    <td>
      <a href="https://www.linkedin.com/comm/jobs/view/111?trackingId=abc&trk=email">Python Backend Developer</a>
      <span class="company-name">Acme AI</span>
      <span class="location">Remote</span>
      <div class="job-snippet">Remote role. 3+ years of experience.</div>
    </td>
  </tr>
  <tr class="job-card">
    <td>
      <a href="https://www.linkedin.com/comm/jobs/view/222?trackingId=def&trk=email">Machine Learning Engineer</a>
      <span class="company-name">Beta Labs</span>
      <span class="location">Remote - India</span>
      <div class="job-snippet">Remote role. 1+ years of experience.</div>
    </td>
  </tr>
</table>
</body></html>
"""

INDEED_ALERT_HTML = """
<html><body>
<div class="job_seen_beacon">
  <h2 class="jobTitle"><a href="https://www.indeed.com/rc/clk?jk=abc123&from=email">Backend Python Engineer</a></h2>
  <span class="companyName">Gamma Systems</span>
  <div class="companyLocation">Remote</div>
  <div class="job-snippet">Remote role. 2+ years of experience.</div>
</div>
</body></html>
"""

NAUKRI_ALERT_HTML = """
<html><body>
<div class="jobTuple">
  <a class="title" href="https://www.naukri.com/job-listings-python-backend-developer-acme-123?src=email">Python Backend Developer</a>
  <span class="company">Acme India</span>
  <span class="location">Remote</span>
  <div class="job-snippet">Remote role. 1+ years of experience.</div>
</div>
</body></html>
"""

WELLFOUND_ALERT_HTML = """
<html><body>
<div class="job">
  <a href="https://wellfound.com/jobs/12345-python-engineer?utm_source=email">Python Engineer</a>
  <span class="company-name">Delta AI</span>
  <span class="location">Remote</span>
  <div class="job-snippet">Remote role. 2+ years of experience.</div>
</div>
</body></html>
"""

WWR_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>We Work Remotely</title>
    <item>
      <title>Acme AI: Python Backend Developer</title>
      <link>https://weworkremotely.com/remote-jobs/acme-python-backend</link>
      <description><![CDATA[<p>Remote role. 2+ years of experience.</p>]]></description>
      <pubDate>Thu, 02 Jan 2026 03:04:05 GMT</pubDate>
      <guid>wwr-1</guid>
    </item>
  </channel>
</rss>
"""


def test_company_boards_contains_twenty_ats_entries() -> None:
    boards = load_company_boards()
    entries = boards.get("greenhouse", []) + boards.get("lever", [])
    assert len(entries) == 20
    assert all(entry.get("slug") for entry in entries)


def test_clean_html_removes_scripts_and_escaped_markup() -> None:
    escaped = (
        "&lt;div&gt;Hello &lt;script&gt;alert(1)&lt;/script&gt;"
        "&lt;style&gt;body{}&lt;/style&gt; World&lt;/div&gt;"
    )
    assert clean_html(escaped) == "Hello World"


def test_fingerprint_is_deterministic_and_normalized() -> None:
    first = generate_fingerprint(
        "Acme AI", "Python Backend Developer", "Remote"
    )
    second = generate_fingerprint(
        "  acme ai!! ", "python-backend developer", "REMOTE"
    )
    third = generate_fingerprint(
        "Acme AI", "Python Backend Developer", "Bengaluru"
    )
    assert first == second
    assert first != third
    assert len(first) == 64


def test_experience_inference() -> None:
    assert infer_experience_min_years("3+ years of experience required") == 3.0
    assert infer_experience_min_years("2-4 years of experience") == 2.0
    assert infer_experience_min_years("No experience required") is None


def test_prefilter_rejects_over_two_years() -> None:
    job = make_job(description_clean="Remote role. Requires 3+ years of experience.")
    result = prefilter_job(job)
    assert result.is_eligible is False
    assert any(">2 years" in reason for reason in result.reasons)


def test_prefilter_rejects_non_remote() -> None:
    job = make_job(
        is_remote=False,
        location_raw="New York, NY",
        description_clean="Onsite only. Join our team.",
    )
    result = prefilter_job(job)
    assert result.is_eligible is False
    assert "Non-remote/onsite-only role" in result.reasons


def test_prefilter_rejects_country_blocks() -> None:
    us_only = make_job(description_clean="Remote. US Citizens Only.")
    us_result = prefilter_job(us_only)
    assert us_result.is_eligible is False
    assert any(
        "country restriction" in reason for reason in us_result.reasons
    )

    assert detect_country_block("Must reside in US/UK/EU") == (
        "Must reside in US/UK/EU"
    )
    residence = make_job(
        description_clean="Remote. Must reside in US/UK/EU."
    )
    residence_result = prefilter_job(residence)
    assert residence_result.is_eligible is False
    assert any(
        "country restriction" in reason for reason in residence_result.reasons
    )


def test_prefilter_accepts_eligible_remote_job() -> None:
    job = make_job(
        description_clean=(
            "Remote role. 2+ years of experience. Work from anywhere."
        )
    )
    result = prefilter_job(job)
    assert result.is_eligible is True
    assert result.reasons == []


def test_deduplicate_jobs_by_fingerprint_and_url() -> None:
    first = make_job()
    duplicate = make_job(
        company_name="  ACME AI! ",
        job_title="python backend developer",
        location_raw="remote",
        job_url="https://example.com/jobs/1?utm_source=email",
    )
    different = make_job(
        company_name="Other Co",
        job_title="Other Role",
        job_url="https://example.com/jobs/2",
    )
    unique = deduplicate_jobs([first, duplicate, different])
    assert len(unique) == 2
    assert unique[0].fingerprint == generate_fingerprint(
        "Acme AI", "Python Backend Developer", "Remote"
    )


def test_clean_url_removes_tracking_parameters() -> None:
    assert clean_url(
        "https://www.linkedin.com/jobs/view/111"
        "?refId=email&trk=foo&currentJobId=111"
    ) == "https://www.linkedin.com/jobs/view/111?currentJobId=111"
    assert clean_url(
        "https://www.indeed.com/viewjob?jk=abc123&utm_source=email"
    ) == "https://www.indeed.com/viewjob?jk=abc123"


def test_parse_linkedin_alert_html() -> None:
    parsed = parse_alert_email(
        LINKEDIN_ALERT_HTML,
        sender="jobs-noreply@linkedin.com",
        subject="LinkedIn job alert",
    )
    assert len(parsed) == 2
    assert parsed[0].provider == "linkedin"
    assert parsed[0].job_title == "Python Backend Developer"
    assert parsed[0].company_name == "Acme AI"
    assert parsed[0].location_raw == "Remote"
    assert parsed[1].job_title == "Machine Learning Engineer"
    assert parsed[1].company_name == "Beta Labs"


@pytest.mark.asyncio
async def test_greenhouse_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "boards-api.greenhouse.io"
        assert request.url.path == "/v1/boards/acme/jobs"
        assert request.url.params.get("content") == "true"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 123,
                        "title": "Senior Python Engineer",
                        "company_name": "Acme AI",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/123",
                        "location": {"name": "Remote"},
                        "content": (
                            "&lt;p&gt;Remote role. 5+ years of experience."
                            "&lt;/p&gt;"
                        ),
                        "first_published": "2026-01-02T03:04:05Z",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await GreenhouseAdapter(
            slug="acme", company_name="Acme AI", client=client
        ).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "greenhouse"
    assert job.external_id == "123"
    assert job.company_name == "Acme AI"
    assert job.job_title == "Senior Python Engineer"
    assert job.job_url == "https://boards.greenhouse.io/acme/jobs/123"
    assert job.is_remote is True
    assert job.experience_min_years == 5.0
    assert job.description_clean == "Remote role. 5+ years of experience."
    assert job.posted_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_lever_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.lever.co"
        assert request.url.path == "/v0/postings/acme"
        assert request.url.params.get("mode") == "json"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lever-1",
                    "text": "Backend Engineer",
                    "categories": {
                        "location": "Remote",
                        "team": "Engineering",
                    },
                    "description": "<p>Remote role. 2+ years of experience.</p>",
                    "descriptionPlain": (
                        "Remote role. 2+ years of experience."
                    ),
                    "workplaceType": "remote",
                    "hostedUrl": "https://jobs.lever.co/acme/lever-1",
                    "applyUrl": "https://jobs.lever.co/acme/lever-1/apply",
                    "createdAt": 1767227045000,
                    "salaryRange": {
                        "min": 100000,
                        "max": 150000,
                        "currency": "USD",
                    },
                }
            ],
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await LeverAdapter(
            slug="acme", company_name="Acme AI", client=client
        ).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "lever"
    assert job.external_id == "lever-1"
    assert job.job_title == "Backend Engineer"
    assert job.is_remote is True
    assert job.salary_min == 100000
    assert job.salary_max == 150000
    assert job.salary_currency == "USD"
    assert job.experience_min_years == 2.0


@pytest.mark.asyncio
async def test_remoteok_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "remoteok.com"
        return httpx.Response(
            200,
            json=[
                {"legal": "terms"},
                {
                    "id": "r1",
                    "company": "RemoteCo",
                    "position": "AI Engineer",
                    "location": "Worldwide",
                    "url": "https://remoteok.com/remote-jobs/r1",
                    "apply_url": "https://remoteok.com/remote-jobs/r1",
                    "description": (
                        "<p>Remote. 1+ years of experience.</p>"
                    ),
                    "salary_min": 50000,
                    "salary_max": 70000,
                    "date": "2026-01-02T03:04:05+00:00",
                    "tags": ["python", "ai"],
                },
            ],
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await RemoteOKAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "remoteok"
    assert job.company_name == "RemoteCo"
    assert job.job_title == "AI Engineer"
    assert job.is_remote is True
    assert job.salary_min == 50000
    assert job.salary_max == 70000
    assert job.salary_currency == "USD"
    assert job.experience_min_years == 1.0


@pytest.mark.asyncio
async def test_wwr_adapter_parses_rss() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "weworkremotely.com"
        return httpx.Response(200, text=WWR_RSS)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await WeWorkRemotelyAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "weworkremotely"
    assert job.company_name == "Acme AI"
    assert job.job_title == "Python Backend Developer"
    assert job.job_url == (
        "https://weworkremotely.com/remote-jobs/acme-python-backend"
    )
    assert job.is_remote is True
    assert job.experience_min_years == 2.0
    assert job.posted_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_gmail_alerts_fetch_parse_resolve_and_mark_read() -> None:
    messages = {
        "msg1": make_gmail_message(
            "msg1",
            LINKEDIN_ALERT_HTML,
            "jobs-noreply@linkedin.com",
            "LinkedIn job alert",
        ),
        "msg2": make_gmail_message(
            "msg2",
            INDEED_ALERT_HTML,
            "alert@indeed.com",
            "Indeed job alert",
        ),
        "msg3": make_gmail_message(
            "msg3",
            NAUKRI_ALERT_HTML,
            "alerts@naukri.com",
            "Naukri job alert",
        ),
        "msg4": make_gmail_message(
            "msg4",
            WELLFOUND_ALERT_HTML,
            "notifications@wellfound.com",
            "Wellfound job alert",
        ),
    }
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append((request.method, url))
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={"access_token": "test-token", "expires_in": 3600},
            )
        if url.startswith(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages?"
        ):
            assert request.url.params.get("q") == (
                "label:JobPilot-Alerts is:unread"
            )
            assert request.url.params.get("maxResults") == "50"
            return httpx.Response(
                200,
                json={"messages": [{"id": message_id} for message_id in messages]},
            )
        if url.endswith("/modify"):
            return httpx.Response(200, json={})
        if url.startswith(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/"
        ):
            message_id = url.rsplit("/", 1)[-1].split("?")[0]
            return httpx.Response(200, json=messages[message_id])
        if url.startswith("https://www.linkedin.com/comm/jobs/view/111"):
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://www.linkedin.com/jobs/view/111"
                        "?refId=email&trk=foo"
                    )
                },
            )
        if url.startswith("https://www.linkedin.com/comm/jobs/view/222"):
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://www.linkedin.com/jobs/view/222?refId=email"
                    )
                },
            )
        if url.startswith("https://www.indeed.com/rc/clk"):
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://www.indeed.com/viewjob"
                        "?jk=abc123&utm_source=email"
                    )
                },
            )
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        gmail_client = GmailClient(
            client_id="client-id",
            client_secret="client-secret",
            refresh_token="refresh-token",
            client=client,
        )
        adapter = GmailAlertsAdapter(gmail_client=gmail_client, client=client)
        jobs = await adapter.fetch_jobs()

    assert len(jobs) == 5
    assert {job.source for job in jobs} == {
        "gmail_linkedin",
        "gmail_indeed",
        "gmail_naukri",
        "gmail_wellfound",
    }
    urls = {job.job_url for job in jobs}
    assert "https://www.linkedin.com/jobs/view/111" in urls
    assert "https://www.linkedin.com/jobs/view/222" in urls
    assert "https://www.indeed.com/viewjob?jk=abc123" in urls
    assert (
        "https://www.naukri.com/job-listings-python-backend-developer-acme-123"
        in urls
    )
    assert "https://wellfound.com/jobs/12345-python-engineer" in urls

    modify_requests = [
        (method, url)
        for method, url in requests
        if method == "POST" and url.endswith("/modify")
    ]
    assert len(modify_requests) == 4


class FakeAdapter(JobSourceAdapter):
    source = "fake"

    def __init__(self, jobs: list[NormalizedJob]) -> None:
        super().__init__()
        self.jobs = jobs

    async def fetch_jobs(self) -> list[NormalizedJob]:
        return self.jobs


@pytest_asyncio.fixture
async def db_session():
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_runner_filters_dedupes_and_persists(
    db_session: AsyncSession, monkeypatch
) -> None:
    jobs = [
        make_job(),
        make_job(
            job_url="https://example.com/jobs/1?utm_source=email"
        ),
        make_job(
            job_title="Senior Engineer",
            job_url="https://example.com/jobs/2",
            description_clean="Remote. 5+ years of experience.",
        ),
        make_job(
            job_title="Office Engineer",
            job_url="https://example.com/jobs/3",
            is_remote=False,
            location_raw="New York, NY",
            description_clean="Onsite only.",
        ),
    ]
    monkeypatch.setattr(
        discovery_runner,
        "build_adapters",
        lambda *args, **kwargs: [FakeAdapter(jobs)],
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="ok")
        )
    ) as client:
        first = await run_discovery(db_session, client=client)
        second = await run_discovery(db_session, client=client)

    assert first.sources_run == 1
    assert first.fetched == 4
    assert first.filtered_out == 2
    assert first.duplicates == 1
    assert first.inserted == 1
    assert first.errors == []

    assert second.inserted == 0
    assert second.skipped_existing == 1

    count = await db_session.scalar(select(func.count()).select_from(Job))
    assert count == 1


@pytest.mark.asyncio
async def test_jobs_api_list_and_discover(monkeypatch) -> None:
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with session_factory() as setup_session:
        setup_session.add(
            Job(
                fingerprint="a" * 64,
                source="greenhouse",
                company_name="Acme AI",
                job_title="Python Backend Developer",
                job_url="https://example.com/jobs/1",
                is_remote=True,
                description_clean="Remote Python role",
            )
        )
        await setup_session.commit()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    async def fake_run_discovery(session: AsyncSession) -> DiscoveryResult:
        return DiscoveryResult(
            sources_run=1,
            fetched=1,
            filtered_out=0,
            duplicates=0,
            skipped_existing=0,
            inserted=1,
            rejection_reasons={},
            errors=[],
        )

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(jobs_api, "run_discovery", fake_run_discovery)
    monkeypatch.setattr(settings, "CRON_SECRET", "test-cron")
    token = create_access_token(settings.ADMIN_USERNAME)
    headers = {"Authorization": f"Bearer {token}"}

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            unauthorized = await client.get("/api/v1/jobs")
            assert unauthorized.status_code == 401

            listed = await client.get(
                "/api/v1/jobs",
                params={"search": "python", "is_remote": "true"},
                headers=headers,
            )
            assert listed.status_code == 200
            body = listed.json()
            assert body["total"] == 1
            assert body["items"][0]["company_name"] == "Acme AI"

            discover_unauthorized = await client.post(
                "/api/v1/jobs/discover"
            )
            assert discover_unauthorized.status_code == 401

            discovered = await client.post(
                "/api/v1/jobs/discover",
                headers={"X-CRON-SECRET": "test-cron"},
            )
            assert discovered.status_code == 200
            assert discovered.json()["inserted"] == 1

            discovered_with_jwt = await client.post(
                "/api/v1/jobs/discover", headers=headers
            )
            assert discovered_with_jwt.status_code == 200
            assert discovered_with_jwt.json()["inserted"] == 1
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
