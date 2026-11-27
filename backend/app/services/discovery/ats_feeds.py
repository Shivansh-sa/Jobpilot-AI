import calendar
import html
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
            response = await client.get(self.url)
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
            tags = item.get("tags") or []
            text = " ".join((title, location, description_clean, " ".join(tags)))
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
