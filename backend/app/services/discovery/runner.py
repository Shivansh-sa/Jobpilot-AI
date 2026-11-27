import asyncio
import json
from pathlib import Path
from typing import Optional

import httpx
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Job
from app.services.discovery.ats_feeds import (
    GreenhouseAdapter,
    LeverAdapter,
    RemoteOKAdapter,
    WeWorkRemotelyAdapter,
)
from app.services.discovery.base import JobSourceAdapter, NormalizedJob
from app.services.discovery.deduplicator import (
    deduplicate_jobs,
    enrich_job,
    prefilter_job,
)
from app.services.discovery.gmail_alerts import GmailAlertsAdapter
from app.services.gmail.client import GmailClient


class SourceError(BaseModel):
    source: str
    error: str


class DiscoveryResult(BaseModel):
    sources_run: int
    fetched: int
    filtered_out: int
    duplicates: int
    skipped_existing: int
    inserted: int
    rejection_reasons: dict[str, int]
    errors: list[SourceError]


def load_company_boards(
    path: Optional[str | Path] = None,
) -> dict:
    boards_path = (
        Path(path) if path is not None else Path(settings.COMPANY_BOARDS_PATH)
    )
    with boards_path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("company_boards.json must contain a JSON object")
    return payload


def build_adapters(
    client: httpx.AsyncClient,
    include_gmail: bool = True,
    company_boards_path: Optional[str | Path] = None,
) -> list[JobSourceAdapter]:
    boards = load_company_boards(company_boards_path)
    adapters: list[JobSourceAdapter] = []

    for entry in boards.get("greenhouse", []):
        slug = (entry or {}).get("slug")
        if slug:
            adapters.append(
                GreenhouseAdapter(
                    slug=slug,
                    company_name=entry.get("company_name"),
                    client=client,
                )
            )

    for entry in boards.get("lever", []):
        slug = (entry or {}).get("slug")
        if slug:
            adapters.append(
                LeverAdapter(
                    slug=slug,
                    company_name=entry.get("company_name"),
                    client=client,
                )
            )

    adapters.append(RemoteOKAdapter(client=client))
    adapters.append(WeWorkRemotelyAdapter(client=client))

    if include_gmail:
        gmail_client = GmailClient(client=client)
        if gmail_client.is_configured:
            adapters.append(
                GmailAlertsAdapter(gmail_client=gmail_client, client=client)
            )

    return adapters


def _job_from_normalized(job: NormalizedJob) -> Job:
    return Job(
        fingerprint=job.fingerprint,
        source=job.source,
        external_id=job.external_id,
        company_name=job.company_name,
        job_title=job.job_title,
        job_url=job.job_url,
        apply_url=job.apply_url,
        location_raw=job.location_raw,
        is_remote=job.is_remote,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        experience_min_years=job.experience_min_years,
        description_raw=job.description_raw,
        description_clean=job.description_clean,
        applicant_count=job.applicant_count,
        applicant_count_is_estimate=job.applicant_count_is_estimate,
        posted_at=job.posted_at,
    )


async def run_discovery(
    session: AsyncSession,
    *,
    client: Optional[httpx.AsyncClient] = None,
    include_gmail: bool = True,
    company_boards_path: Optional[str | Path] = None,
) -> DiscoveryResult:
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        timeout=settings.DISCOVERY_HTTP_TIMEOUT_SECONDS,
        follow_redirects=True,
        headers={"User-Agent": settings.DISCOVERY_USER_AGENT},
    )

    try:
        adapters = build_adapters(
            http_client,
            include_gmail=include_gmail,
            company_boards_path=company_boards_path,
        )
        results = await asyncio.gather(
            *(adapter.fetch_jobs() for adapter in adapters),
            return_exceptions=True,
        )

        fetched = 0
        filtered_out = 0
        rejection_reasons: dict[str, int] = {}
        errors: list[SourceError] = []
        eligible_jobs: list[NormalizedJob] = []

        for adapter, result in zip(adapters, results):
            if isinstance(result, Exception):
                errors.append(
                    SourceError(source=adapter.source, error=str(result))
                )
                continue
            fetched += len(result)
            for job in result:
                enriched = enrich_job(job)
                prefilter = prefilter_job(enriched)
                if not prefilter.is_eligible:
                    filtered_out += 1
                    for reason in prefilter.reasons:
                        rejection_reasons[reason] = (
                            rejection_reasons.get(reason, 0) + 1
                        )
                    continue
                eligible_jobs.append(enriched)

        unique_jobs = deduplicate_jobs(eligible_jobs)
        duplicates = len(eligible_jobs) - len(unique_jobs)
        skipped_existing = 0
        inserted = 0

        if unique_jobs:
            fingerprints = [
                job.fingerprint for job in unique_jobs if job.fingerprint
            ]
            job_urls = [job.job_url for job in unique_jobs if job.job_url]

            existing_fingerprints: set[str] = set()
            existing_urls: set[str] = set()
            if fingerprints:
                existing_fingerprints = set(
                    await session.scalars(
                        select(Job.fingerprint).where(
                            Job.fingerprint.in_(fingerprints)
                        )
                    )
                )
            if job_urls:
                existing_urls = set(
                    await session.scalars(
                        select(Job.job_url).where(Job.job_url.in_(job_urls))
                    )
                )

            for job in unique_jobs:
                if not job.fingerprint or not job.job_url:
                    continue
                if (
                    job.fingerprint in existing_fingerprints
                    or job.job_url in existing_urls
                ):
                    skipped_existing += 1
                    continue
                session.add(_job_from_normalized(job))
                existing_fingerprints.add(job.fingerprint)
                existing_urls.add(job.job_url)
                inserted += 1

            await session.commit()

        return DiscoveryResult(
            sources_run=len(adapters),
            fetched=fetched,
            filtered_out=filtered_out,
            duplicates=duplicates,
            skipped_existing=skipped_existing,
            inserted=inserted,
            rejection_reasons=rejection_reasons,
            errors=errors,
        )
    finally:
        if owns_client:
            await http_client.aclose()
