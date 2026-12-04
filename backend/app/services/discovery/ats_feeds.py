import calendar
import html
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

import feedparser
import httpx

from app.services.discovery.base import JobSourceAdapter, NormalizedJob
from app.services.discovery.deduplicator import (
    clean_html,
    detect_remote,
    infer_experience_min_years,
)
from app.services.discovery.relevance import (
    has_domain_match,
    is_article_title,
    is_senior_title,
)


def _parse_datetime(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_epoch_ms(value) -> Optional[datetime]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 10_000_000_000:
        number /= 1000.0
    return datetime.fromtimestamp(number, tz=timezone.utc)


def _to_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return int(number)


def _lever_salary(posting: dict) -> tuple[Optional[int], Optional[int], Optional[str]]:
    salary_range = posting.get("salaryRange") or posting.get("salary") or {}
    if not isinstance(salary_range, dict):
        return None, None, None
    salary_min = _to_int(salary_range.get("min"))
    salary_max = _to_int(salary_range.get("max"))
    currency = salary_range.get("currency")
    return salary_min, salary_max, currency


def _split_wwr_title(raw_title: str) -> tuple[str, str]:
    title = raw_title.strip()
    if ":" in title:
        company, job_title = title.split(":", 1)
        if company.strip() and job_title.strip():
            return company.strip(), job_title.strip()
    lower_title = title.lower()
    if " at " in lower_title:
        index = lower_title.rfind(" at ")
        company = title[index + 4 :].strip()
        job_title = title[:index].strip()
        if company and job_title:
            return company, job_title
    return "We Work Remotely", title


def _split_rss_title(
    raw_title: str, fallback_company: str
) -> tuple[str, str]:
    title = raw_title.strip()
    if " - " in title:
        job_title, company = title.rsplit(" - ", 1)
        if job_title.strip() and company.strip():
            return company.strip(), job_title.strip()
    lower_title = title.lower()
    if " at " in lower_title:
        index = lower_title.rfind(" at ")
        company = title[index + 4 :].strip()
        job_title = title[:index].strip()
        if company and job_title:
            return company, job_title
    return fallback_company, title


class GreenhouseAdapter(JobSourceAdapter):
    source = "greenhouse"

    def __init__(
        self,
        slug: str,
        company_name: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        base_url: str = "https://boards-api.greenhouse.io/v1/boards",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.slug = slug
        self.company_name = company_name or slug.replace("-", " ").title()
        self.base_url = base_url.rstrip("/")

    async def fetch_jobs(self) -> list[NormalizedJob]:
        url = f"{self.base_url}/{self.slug}/jobs"
        async with self._client_context() as client:
            response = await client.get(url, params={"content": "true"})
            response.raise_for_status()
            payload = response.json()

        jobs: list[NormalizedJob] = []
        for item in payload.get("jobs", []):
            title = (item.get("title") or "").strip()
            job_url = (item.get("absolute_url") or "").strip()
            if not title or not job_url:
                continue

            location = ((item.get("location") or {}).get("name") or "").strip()
            raw_html = html.unescape(item.get("content") or "")
            description_clean = clean_html(raw_html)
            company = (item.get("company_name") or self.company_name).strip()
            text = " ".join((title, location, description_clean))

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("id")) if item.get("id") is not None else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location or None,
                    is_remote=detect_remote(text),
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(
                        item.get("first_published") or item.get("updated_at")
                    ),
                )
            )
        return jobs


class LeverAdapter(JobSourceAdapter):
    source = "lever"

    def __init__(
        self,
        slug: str,
        company_name: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        base_url: str = "https://api.lever.co/v0/postings",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.slug = slug
        self.company_name = company_name or slug.replace("-", " ").title()
        self.base_url = base_url.rstrip("/")

    async def fetch_jobs(self) -> list[NormalizedJob]:
        url = f"{self.base_url}/{self.slug}"
        async with self._client_context() as client:
            response = await client.get(url, params={"mode": "json"})
            response.raise_for_status()
            payload = response.json()

        postings = payload if isinstance(payload, list) else payload.get("data", [])
        jobs: list[NormalizedJob] = []
        for item in postings:
            if not isinstance(item, dict):
                continue
            title = (item.get("text") or "").strip()
            job_url = (item.get("hostedUrl") or "").strip()
            if not title or not job_url:
                continue

            categories = item.get("categories") or {}
            location = (categories.get("location") or "").strip()
            raw_html = item.get("description") or item.get("descriptionBody") or ""
            description_clean = clean_html(
                item.get("descriptionPlain") or raw_html
            )
            workplace_type = (item.get("workplaceType") or "").lower()
            text = " ".join((title, location, description_clean))
            if workplace_type == "remote":
                is_remote = True
            elif workplace_type in {"hybrid", "onsite"}:
                is_remote = False
            else:
                is_remote = detect_remote(text)

            salary_min, salary_max, salary_currency = _lever_salary(item)

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=item.get("id"),
                    company_name=self.company_name,
                    job_title=title,
                    job_url=job_url,
                    apply_url=(item.get("applyUrl") or job_url),
                    location_raw=location or None,
                    is_remote=is_remote,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    salary_currency=salary_currency,
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_epoch_ms(item.get("createdAt")),
                )
            )
        return jobs


class RemoteOKAdapter(JobSourceAdapter):
    source = "remoteok"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        url: str = "https://remoteok.com/api",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.url = url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        async with self._client_context() as client:
            response = await client.get(
                self.url, headers={"User-Agent": self._user_agent}
            )
            response.raise_for_status()
            payload = response.json()

        jobs: list[NormalizedJob] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("legal"):
                continue
            title = (item.get("position") or "").strip()
            company = (item.get("company") or "").strip()
            job_url = (item.get("url") or "").strip()
            if not title or not company or not job_url:
                continue

            location = (item.get("location") or "Remote").strip()
            raw_html = item.get("description") or ""
            description_clean = clean_html(raw_html)
            tags = [str(tag) for tag in (item.get("tags") or [])]
            text = " ".join((title, location, description_clean, " ".join(tags)))
            if not has_domain_match(title, text):
                continue
            if is_senior_title(title):
                continue
            salary_min = _to_int(item.get("salary_min"))
            salary_max = _to_int(item.get("salary_max"))

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("id")) if item.get("id") is not None else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=(item.get("apply_url") or job_url),
                    location_raw=location or None,
                    is_remote=True,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    salary_currency=(
                        "USD" if salary_min is not None or salary_max is not None else None
                    ),
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(item.get("date") or item.get("epoch")),
                )
            )
        return jobs


def _string_list(value) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _joined_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        name = value.get("name")
        return str(name).strip() if name else ""
    return ", ".join(_string_list(value))


def _salary_from_text(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _to_int(value)
    if not isinstance(value, str):
        return None
    match = re.search(r"(\d[\d,\.]*)", value)
    if not match:
        return None
    return _to_int(match.group(1).replace(",", "").replace(".", ""))


class RemotiveAdapter(JobSourceAdapter):
    source = "remotive"

    def __init__(
        self,
        category: str = "software-dev",
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        base_url: str = "https://remotive.com/api/remote-jobs",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.category = category
        self.base_url = base_url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        async with self._client_context() as client:
            response = await client.get(
                self.base_url, params={"category": self.category}
            )
            response.raise_for_status()
            payload = response.json()

        jobs: list[NormalizedJob] = []
        for item in payload.get("jobs", []) or []:
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or "").strip()
            company = (item.get("company_name") or "").strip()
            job_url = (item.get("url") or "").strip()
            if not title or not company or not job_url:
                continue

            location = (item.get("candidate_required_location") or "Remote").strip()
            raw_html = item.get("description") or ""
            description_clean = clean_html(raw_html)
            tags = _string_list(item.get("tags"))
            category = (item.get("category") or "").strip()
            job_type = (item.get("job_type") or "").strip()
            text = " ".join(
                (title, location, description_clean, " ".join(tags), category, job_type)
            )
            salary_min = _salary_from_text(item.get("salary"))

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("id")) if item.get("id") is not None else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location or None,
                    is_remote=True,
                    salary_min=salary_min,
                    salary_currency=("USD" if salary_min is not None else None),
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(item.get("publication_date")),
                )
            )
        return jobs


class JobicyAdapter(JobSourceAdapter):
    source = "jobicy"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        count: int = 50,
        industry: Optional[str] = None,
        url: str = "https://jobicy.com/api/v2/remote-jobs",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.count = count
        self.industry = industry
        self.url = url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        params: dict[str, object] = {"count": self.count}
        if self.industry:
            params["industry"] = self.industry
        async with self._client_context() as client:
            response = await client.get(self.url, params=params)
            response.raise_for_status()
            payload = response.json()

        items = payload.get("jobs") or payload.get("data") or []
        jobs: list[NormalizedJob] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = (item.get("jobTitle") or item.get("title") or "").strip()
            company = (
                item.get("companyName") or item.get("company") or ""
            ).strip()
            job_url = (item.get("url") or item.get("jobUrl") or "").strip()
            if not title or not company or not job_url:
                continue

            location = (
                _joined_text(item.get("jobGeo"))
                or _joined_text(item.get("jobRegion"))
                or "Remote"
            )
            raw_html = item.get("jobDescription") or item.get("description") or ""
            description_clean = clean_html(raw_html)
            industries = _string_list(item.get("jobIndustry"))
            job_level = _joined_text(item.get("jobLevel"))
            job_type = _joined_text(item.get("jobType"))
            text = " ".join(
                (
                    title,
                    location,
                    description_clean,
                    " ".join(industries),
                    job_level,
                    job_type,
                )
            )
            salary_min = _to_int(
                item.get("annualSalaryMin") or item.get("salaryMin")
            )
            salary_max = _to_int(
                item.get("annualSalaryMax") or item.get("salaryMax")
            )
            currency = (
                _joined_text(item.get("salaryCurrency"))
                or _joined_text(item.get("currency"))
                or None
            )

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("id") or item.get("jobId"))
                        if item.get("id") is not None
                        or item.get("jobId") is not None
                        else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location or None,
                    is_remote=True,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    salary_currency=currency,
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(
                        item.get("pubDate") or item.get("date")
                    ),
                )
            )
        return jobs


class HimalayasAdapter(JobSourceAdapter):
    source = "himalayas"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        limit: int = 50,
        base_url: str = "https://himalayas.app/jobs/api",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.limit = limit
        self.base_url = base_url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        async with self._client_context() as client:
            response = await client.get(
                self.base_url, params={"limit": self.limit}
            )
            response.raise_for_status()
            payload = response.json()

        items = payload.get("jobs") or payload.get("data") or []
        jobs: list[NormalizedJob] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or item.get("jobTitle") or "").strip()
            company = (
                item.get("companyName") or item.get("company") or ""
            ).strip()
            job_url = (
                item.get("applicationLink")
                or item.get("url")
                or item.get("guid")
                or ""
            ).strip()
            if not title or not company or not job_url:
                continue

            restrictions = _string_list(item.get("locationRestrictions"))
            location = ", ".join(restrictions) or "Remote"
            raw_html = item.get("description") or ""
            description_clean = clean_html(raw_html)
            categories = _string_list(item.get("categories"))
            seniority = _string_list(item.get("seniority"))
            employment_type = (item.get("employmentType") or "").strip()
            text = " ".join(
                (
                    title,
                    location,
                    description_clean,
                    " ".join(categories),
                    " ".join(seniority),
                    employment_type,
                )
            )

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("guid") or item.get("id"))
                        if item.get("guid") is not None
                        or item.get("id") is not None
                        else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location,
                    is_remote=True,
                    salary_min=_to_int(
                        item.get("minSalary") or item.get("salaryMin")
                    ),
                    salary_max=_to_int(
                        item.get("maxSalary") or item.get("salaryMax")
                    ),
                    salary_currency=(
                        (item.get("salaryCurrency") or "").strip() or None
                    ),
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(
                        item.get("pubDate") or item.get("publishedDate")
                    ),
                )
            )
        return jobs


class ArbeitnowAdapter(JobSourceAdapter):
    source = "arbeitnow"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        url: str = "https://www.arbeitnow.com/api/job-board-api",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.url = url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        async with self._client_context() as client:
            response = await client.get(self.url)
            response.raise_for_status()
            payload = response.json()

        jobs: list[NormalizedJob] = []
        for item in payload.get("data", []) or []:
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or "").strip()
            company = (item.get("company_name") or "").strip()
            job_url = (item.get("url") or "").strip()
            if not title or not company or not job_url:
                continue

            location = (item.get("location") or "Remote").strip()
            raw_html = item.get("description") or ""
            description_clean = clean_html(raw_html)
            tags = [str(tag) for tag in (item.get("tags") or [])]
            job_types = [str(value) for value in (item.get("job_types") or [])]
            text = " ".join(
                (title, location, description_clean, " ".join(tags), " ".join(job_types))
            )
            is_remote = bool(item.get("remote")) or detect_remote(text)
            if not is_remote:
                continue
            if not has_domain_match(title, text):
                continue
            if is_senior_title(title):
                continue

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        item.get("slug")
                        or (str(item.get("id")) if item.get("id") is not None else None)
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location or None,
                    is_remote=True,
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(item.get("created_at")),
                )
            )
        return jobs


class TheMuseAdapter(JobSourceAdapter):
    source = "themuse"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        category: str = "Software Engineering",
        levels: tuple[str, ...] = ("Entry Level", "Internship"),
        page: int = 1,
        url: str = "https://www.themuse.com/api/public/jobs",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.category = category
        self.levels = levels
        self.page = page
        self.url = url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        params: list[tuple[str, object]] = [
            ("category", self.category),
            ("page", self.page),
        ]
        params.extend(("level", level) for level in self.levels)
        headers = {
            "Accept": "application/json",
            "User-Agent": "JobPilotAI/1.0 (+https://github.com/jobpilot-ai)",
        }
        async with self._client_context() as client:
            response = await client.get(
                self.url, params=params, headers=headers
            )
            if response.status_code in {403, 404}:
                return []
            response.raise_for_status()
            payload = response.json()

        jobs: list[NormalizedJob] = []
        for item in payload.get("items", []) or []:
            if not isinstance(item, dict):
                continue
            title = (item.get("name") or "").strip()
            company = ((item.get("company") or {}).get("name") or "").strip()
            refs = item.get("refs") or {}
            job_url = (refs.get("landing_page") or "").strip()
            if not title or not company or not job_url:
                continue

            locations = [
                (location.get("name") or "").strip()
                for location in (item.get("locations") or [])
                if isinstance(location, dict) and location.get("name")
            ]
            location = ", ".join(locations) or "Flexible / Remote"
            raw_html = item.get("contents") or ""
            description_clean = clean_html(raw_html)
            categories = [
                (category.get("name") or "").strip()
                for category in (item.get("categories") or [])
                if isinstance(category, dict) and category.get("name")
            ]
            levels = [
                (level.get("name") or "").strip()
                for level in (item.get("levels") or [])
                if isinstance(level, dict) and level.get("name")
            ]
            text = " ".join(
                (title, location, description_clean, " ".join(categories), " ".join(levels))
            )
            if not has_domain_match(title, text):
                continue
            if is_senior_title(title):
                continue

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=(
                        str(item.get("id")) if item.get("id") is not None else None
                    ),
                    company_name=company,
                    job_title=title,
                    job_url=job_url,
                    apply_url=job_url,
                    location_raw=location,
                    is_remote=detect_remote(text),
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=_parse_datetime(item.get("publication_date")),
                )
            )
        return jobs


class TargetedRssAdapter(JobSourceAdapter):
    source = "targeted_rss"

    def __init__(
        self,
        feeds: list[dict],
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.feeds = feeds

    async def fetch_jobs(self) -> list[NormalizedJob]:
        jobs: list[NormalizedJob] = []
        async with self._client_context() as client:
            for feed in self.feeds:
                url = feed.get("url")
                if not url:
                    continue
                try:
                    response = await client.get(url)
                    response.raise_for_status()
                except httpx.HTTPError:
                    continue

                parsed = feedparser.parse(response.text)
                fallback_company = feed.get("company") or feed.get("source") or "Job Board"
                for entry in parsed.entries:
                    raw_title = (entry.get("title") or "").strip()
                    link = (entry.get("link") or "").strip()
                    if not raw_title or not link:
                        continue

                    company, title = _split_rss_title(raw_title, fallback_company)
                    if is_article_title(title):
                        continue
                    raw_html = entry.get("summary") or entry.get("description") or ""
                    description_clean = clean_html(raw_html)
                    location = (
                        feed.get("location") or "India / Remote"
                    ).strip()
                    text = " ".join((title, company, location, description_clean))
                    is_remote = bool(feed.get("remote")) or detect_remote(text)
                    if not has_domain_match(title, text):
                        continue
                    if is_senior_title(title):
                        continue

                    posted_at = None
                    published_parsed = entry.get("published_parsed")
                    if published_parsed:
                        posted_at = datetime.fromtimestamp(
                            calendar.timegm(published_parsed),
                            tz=timezone.utc,
                        )
                    elif entry.get("published"):
                        posted_at = _parse_datetime(entry.get("published"))

                    jobs.append(
                        NormalizedJob(
                            source=feed.get("source") or self.source,
                            external_id=entry.get("id") or link,
                            company_name=company,
                            job_title=title,
                            job_url=link,
                            apply_url=link,
                            location_raw=location,
                            is_remote=is_remote,
                            experience_min_years=infer_experience_min_years(text),
                            description_raw=raw_html or None,
                            description_clean=description_clean or None,
                            posted_at=posted_at,
                        )
                    )
        return jobs


class WeWorkRemotelyAdapter(JobSourceAdapter):
    source = "weworkremotely"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        feed_url: str = "https://weworkremotely.com/remote-jobs.rss",
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.feed_url = feed_url

    async def fetch_jobs(self) -> list[NormalizedJob]:
        async with self._client_context() as client:
            response = await client.get(self.feed_url)
            response.raise_for_status()

        feed = feedparser.parse(response.text)
        jobs: list[NormalizedJob] = []
        for entry in feed.entries:
            raw_title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            if not raw_title or not link:
                continue

            company, title = _split_wwr_title(raw_title)
            raw_html = entry.get("summary") or entry.get("description") or ""
            description_clean = clean_html(raw_html)
            text = " ".join((title, company, description_clean))

            posted_at = None
            if entry.get("published_parsed"):
                posted_at = datetime.fromtimestamp(
                    calendar.timegm(entry.published_parsed), tz=timezone.utc
                )
            elif entry.get("published"):
                posted_at = _parse_datetime(entry.get("published"))

            jobs.append(
                NormalizedJob(
                    source=self.source,
                    external_id=entry.get("id") or link,
                    company_name=company,
                    job_title=title,
                    job_url=link,
                    apply_url=link,
                    location_raw="Remote",
                    is_remote=True,
                    experience_min_years=infer_experience_min_years(text),
                    description_raw=raw_html or None,
                    description_clean=description_clean or None,
                    posted_at=posted_at,
                )
            )
        return jobs
