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
    ArbeitnowAdapter,
    GreenhouseAdapter,
    JobicyAdapter,
    LeverAdapter,
    RemotiveAdapter,
    RemoteOKAdapter,
    TargetedRssAdapter,
    TheMuseAdapter,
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
from app.services.discovery.relevance import (
    classify_region,
    classify_role_category,
    is_article_title,
    is_entry_level,
    is_fresher,
    is_location_outside_india,
    is_senior_title,
    requires_excess_experience,
)
from app.services.discovery.filters import (
    fresher_condition,
    region_condition,
    role_category_condition,
)
from app.services.discovery.gmail_alerts import (
    GmailAlertsAdapter,
    clean_url,
    parse_alert_email,
)
from app.services.discovery.maintenance import cleanup_irrelevant_jobs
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


def test_prefilter_allows_onsite_role_in_india() -> None:
    job = make_job(
        is_remote=False,
        location_raw="Lucknow, India",
        description_clean="Onsite role. Build Python APIs with FastAPI.",
    )
    result = prefilter_job(job)
    assert result.is_eligible is True
    assert result.reasons == []


def test_location_helpers_classify_india_and_foreign() -> None:
    assert is_location_outside_india("Lucknow, India", "Onsite role.") is False
    assert is_location_outside_india("New York, USA", "Onsite role.") is True
    assert is_location_outside_india("", "Remote anywhere.") is False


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


@pytest.mark.parametrize(
    "title",
    [
        "Senior Python Engineer",
        "Sr. Backend Developer",
        "Staff Software Engineer",
        "Principal AI Engineer",
        "Lead Data Engineer",
        "Engineering Manager",
        "Director of Engineering",
        "Head of Platform",
        "VP Engineering",
        "Software Architect",
        "Software Engineer III",
        "Data Engineer IV",
    ],
)
def test_senior_and_leadership_titles_are_rejected(title: str) -> None:
    assert is_senior_title(title) is True
    result = prefilter_job(
        make_job(
            job_title=title,
            description_clean="Remote role with Python and FastAPI.",
        )
    )
    assert result.is_eligible is False
    assert any("Senior/leadership" in reason for reason in result.reasons)


def test_explicit_senior_experience_requirements_are_rejected() -> None:
    for requirement in (
        "3+ years",
        "4+ years",
        "5+ years",
        "6+ years",
        "7+ years",
        "8+ years",
    ):
        assert requires_excess_experience(requirement) is True
        result = prefilter_job(
            make_job(
                description_clean=(
                    f"Remote Python backend role. Requires {requirement} of "
                    "professional experience."
                )
            )
        )
        assert result.is_eligible is False
        assert any("years experience" in reason for reason in result.reasons)


def test_unrelated_non_tech_roles_are_rejected() -> None:
    for title, description in (
        ("Medical Sales Executive", "Sell medical devices to hospitals."),
        ("AV Operations Technician", "Set up audio visual equipment."),
        ("HR Generalist", "Manage payroll and employee relations."),
        ("Finance Analyst", "Prepare monthly accounting reports."),
    ):
        result = prefilter_job(
            make_job(job_title=title, description_clean=description)
        )
        assert result.is_eligible is False
        assert any(
            "Unrelated" in reason for reason in result.reasons
        )


def test_genuine_job_validation_rejects_missing_details() -> None:
    missing_company = prefilter_job(make_job(company_name=""))
    assert missing_company.is_eligible is False
    assert "Missing company name" in missing_company.reasons

    unpaid = prefilter_job(
        make_job(
            description_clean="Remote Python internship. Unpaid position."
        )
    )
    assert unpaid.is_eligible is False
    assert any("Unpaid" in reason for reason in unpaid.reasons)


def test_fresher_and_intern_roles_are_tagged_entry_level() -> None:
    assert is_entry_level(
        "Python Developer Intern",
        "Remote internship. 0-1 years of experience.",
    )
    assert is_entry_level(
        "Junior Backend Developer",
        "Remote role for freshers and recent graduates.",
    )
    assert is_entry_level(
        "Python Developer",
        "Remote role. 0-2 years of experience.",
        2.0,
    )
    assert not is_entry_level("Senior Python Developer", "Remote.", 8.0)

    result = prefilter_job(
        make_job(
            job_title="Python Developer Intern",
            description_clean="Remote internship. 0-1 years of experience.",
        )
    )
    assert result.is_eligible is True


def test_is_fresher_accepts_entry_level_roles() -> None:
    assert is_fresher(
        "Python Developer", "Entry level role for freshers.", None
    )
    assert is_fresher(
        "Software Engineer Intern", "Remote internship.", None
    )
    assert is_fresher("Backend Developer", "Build APIs.", 1.0)
    assert not is_fresher("Senior Backend Developer", "Build APIs.", 5.0)


def test_article_titles_are_rejected() -> None:
    assert is_article_title("Full Stack Developer Salary in India")
    assert is_article_title("How to become a Python developer")
    assert is_article_title("Top 10 AI/ML courses")
    assert is_article_title("Careers at Sierra: Build the future of AI agents")
    assert not is_article_title("Junior Python Developer")


def test_region_classification() -> None:
    assert (
        classify_region("Lucknow, India", "Python Developer", "", False)
        == "Lucknow"
    )
    assert (
        classify_region("India", "Python Developer", "", True)
        == "India Remote"
    )
    assert (
        classify_region("Worldwide", "Python Developer", "", True)
        == "Worldwide Remote"
    )
    assert (
        classify_region("Anywhere", "Python Developer", "", True)
        == "Worldwide Remote"
    )
    assert (
        classify_region("New York, USA", "Python Developer", "", True)
        == "Other"
    )


def test_role_category_classification() -> None:
    assert (
        classify_role_category("Full Stack Developer", "React and FastAPI")
        == "Full Stack"
    )
    assert (
        classify_role_category("Python Backend Engineer", "Build APIs")
        == "Python / Backend"
    )
    assert (
        classify_role_category("AI/ML Engineer", "Train models")
        == "AI / ML"
    )
    assert (
        classify_role_category("Software Developer", "Build applications")
        == "Software Developer"
    )


def test_filter_helpers_build_conditions() -> None:
    assert region_condition("Lucknow") is not None
    assert region_condition("India Remote") is not None
    assert region_condition("Worldwide Remote") is not None
    assert region_condition("All Regions") is None
    assert role_category_condition("Full Stack") is not None
    assert role_category_condition("All Roles") is None
    assert fresher_condition() is not None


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
async def test_arbeitnow_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "www.arbeitnow.com"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "slug": "junior-python-remote",
                        "company_name": "Arbeit Co",
                        "title": "Junior Python Developer",
                        "description": "<p>Remote role. 1+ years of experience.</p>",
                        "remote": True,
                        "url": "https://arbeitnow.com/jobs/1",
                        "tags": ["python", "fastapi"],
                        "job_types": ["full-time"],
                        "location": "Berlin",
                        "created_at": 1767227045,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await ArbeitnowAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "arbeitnow"
    assert job.external_id == "junior-python-remote"
    assert job.company_name == "Arbeit Co"
    assert job.job_title == "Junior Python Developer"
    assert job.job_url == "https://arbeitnow.com/jobs/1"
    assert job.is_remote is True
    assert job.experience_min_years == 1.0


@pytest.mark.asyncio
async def test_themuse_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "www.themuse.com"
        assert request.url.params.get("category") == "Software Engineering"
        assert request.url.params.get_list("level") == [
            "Entry Level",
            "Internship",
        ]
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": 42,
                        "name": "Software Engineer Intern",
                        "company": {"name": "Muse Labs"},
                        "locations": [{"name": "Flexible / Remote"}],
                        "contents": "<p>Remote internship. 0 years.</p>",
                        "categories": [{"name": "Software Engineering"}],
                        "levels": [{"name": "Internship"}],
                        "refs": {
                            "landing_page": "https://themuse.com/jobs/42"
                        },
                        "publication_date": "2026-01-02T03:04:05Z",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await TheMuseAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "themuse"
    assert job.external_id == "42"
    assert job.company_name == "Muse Labs"
    assert job.job_title == "Software Engineer Intern"
    assert job.is_remote is True


@pytest.mark.asyncio
async def test_targeted_rss_adapter_parses_feeds() -> None:
    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Jobs</title><item>
    <title>Junior Python Developer - Acme</title>
    <link>https://example.com/jobs/1</link>
    <description><![CDATA[<p>Remote India. 1+ years of experience.</p>]]></description>
    <pubDate>Fri, 02 Jan 2026 03:04:05 GMT</pubDate>
    </item><item>
    <title>Full Stack Developer Salary in India - TalentSprint</title>
    <link>https://example.com/news/2</link>
    <description><![CDATA[<p>Salary report.</p>]]></description>
    </item></channel></rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=rss)

    feeds = [
        {
            "url": "https://news.google.com/rss/search?q=python",
            "source": "google_news_jobs",
            "company": "Google News",
            "location": "India Remote",
            "remote": True,
        }
    ]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await TargetedRssAdapter(
            feeds=feeds, client=client
        ).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "google_news_jobs"
    assert job.company_name == "Acme"
    assert job.job_title == "Junior Python Developer"
    assert job.job_url == "https://example.com/jobs/1"
    assert job.location_raw == "India Remote"
    assert job.is_remote is True
    assert job.experience_min_years == 1.0


@pytest.mark.asyncio
async def test_remotive_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "remotive.com"
        assert request.url.path == "/api/remote-jobs"
        assert request.url.params.get("category") == "software-dev"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 9001,
                        "url": "https://remotive.com/remote-jobs/9001",
                        "title": "Junior Python Backend Developer",
                        "company_name": "RemoteCo",
                        "category": "Software Development",
                        "tags": ["python", "fastapi"],
                        "job_type": "full_time",
                        "publication_date": "2026-01-02T03:04:05Z",
                        "candidate_required_location": "India",
                        "salary": "INR 20,000 - 25,000",
                        "description": (
                            "<p>Remote internship-friendly role. "
                            "0-2 years of experience.</p>"
                        ),
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await RemotiveAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "remotive"
    assert job.external_id == "9001"
    assert job.company_name == "RemoteCo"
    assert job.job_title == "Junior Python Backend Developer"
    assert job.job_url == "https://remotive.com/remote-jobs/9001"
    assert job.location_raw == "India"
    assert job.is_remote is True
    assert job.salary_min == 20000
    assert job.posted_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert job.description_clean.startswith("Remote internship-friendly")


@pytest.mark.asyncio
async def test_jobicy_adapter_parses_jobs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "jobicy.com"
        assert request.url.path == "/api/v2/remote-jobs"
        assert request.url.params.get("count") == "50"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 12345,
                        "url": "https://jobicy.com/jobs/12345",
                        "jobTitle": "AI/ML Engineer",
                        "companyName": "Jobicy Labs",
                        "jobGeo": ["Anywhere", "APAC"],
                        "jobIndustry": ["Software"],
                        "jobLevel": ["Junior"],
                        "jobType": ["full-time"],
                        "pubDate": "2026-01-02T03:04:05Z",
                        "annualSalaryMin": "50000",
                        "annualSalaryMax": "70000",
                        "salaryCurrency": "USD",
                        "jobDescription": (
                            "<p>Remote role. 1+ years of experience.</p>"
                        ),
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        jobs = await JobicyAdapter(client=client).fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "jobicy"
    assert job.external_id == "12345"
    assert job.company_name == "Jobicy Labs"
    assert job.job_title == "AI/ML Engineer"
    assert job.job_url == "https://jobicy.com/jobs/12345"
    assert job.location_raw == "Anywhere, APAC"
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
async def test_cleanup_removes_unanalyzed_irrelevant_jobs(
    db_session: AsyncSession,
) -> None:
    relevant = Job(
        fingerprint="r" * 64,
        source="test",
        company_name="Acme AI",
        job_title="Python Backend Developer",
        job_url="https://example.com/jobs/relevant",
        is_remote=True,
        description_clean="Remote Python backend role.",
    )
    unrelated = Job(
        fingerprint="u" * 64,
        source="test",
        company_name="MedCo",
        job_title="Medical Sales Executive",
        job_url="https://example.com/jobs/unrelated",
        is_remote=True,
        description_clean="Sell medical devices to hospitals.",
    )
    senior = Job(
        fingerprint="s" * 64,
        source="test",
        company_name="BigCo",
        job_title="Senior Python Engineer",
        job_url="https://example.com/jobs/senior",
        is_remote=True,
        description_clean="Remote Python role.",
    )
    db_session.add_all([relevant, unrelated, senior])
    await db_session.commit()

    removed = await cleanup_irrelevant_jobs(db_session)

    assert removed == 2
    remaining = (await db_session.scalars(select(Job))).all()
    assert [job.id for job in remaining] == [relevant.id]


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
        setup_session.add_all(
            [
                Job(
                    fingerprint="a" * 64,
                    source="greenhouse",
                    company_name="Acme AI",
                    job_title="Python Backend Developer",
                    job_url="https://example.com/jobs/1",
                    location_raw="India",
                    is_remote=True,
                    description_clean="Remote Python role",
                ),
                Job(
                    fingerprint="b" * 64,
                    source="weworkremotely",
                    company_name="Beta Labs",
                    job_title="Full Stack Developer",
                    job_url="https://example.com/jobs/2",
                    location_raw="Worldwide",
                    is_remote=True,
                    description_clean="Entry level remote role. 0-1 years.",
                ),
            ]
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
            assert body["items"][0]["region"] == "India Remote"
            assert body["items"][0]["role_category"] == "Python / Backend"

            india_remote = await client.get(
                "/api/v1/jobs",
                params={"region": "India Remote"},
                headers=headers,
            )
            assert india_remote.json()["total"] == 1
            assert (
                india_remote.json()["items"][0]["company_name"] == "Acme AI"
            )

            worldwide = await client.get(
                "/api/v1/jobs",
                params={"region": "Worldwide Remote"},
                headers=headers,
            )
            assert worldwide.json()["total"] == 1
            assert (
                worldwide.json()["items"][0]["company_name"] == "Beta Labs"
            )

            full_stack = await client.get(
                "/api/v1/jobs",
                params={"role_category": "Full Stack"},
                headers=headers,
            )
            assert full_stack.json()["total"] == 1
            assert (
                full_stack.json()["items"][0]["company_name"] == "Beta Labs"
            )

            fresher = await client.get(
                "/api/v1/jobs",
                params={"fresher_only": "true"},
                headers=headers,
            )
            assert fresher.json()["total"] == 1
            assert fresher.json()["items"][0]["is_fresher"] is True

            eligible = await client.get(
                "/api/v1/jobs",
                params={"eligible_only": "true"},
                headers=headers,
            )
            assert eligible.json()["total"] == 0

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


