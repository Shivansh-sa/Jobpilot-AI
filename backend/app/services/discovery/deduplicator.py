import hashlib
import html
import re
import unicodedata
from collections.abc import Iterable
from typing import Optional

from bs4 import BeautifulSoup
from pydantic import BaseModel

from app.services.discovery.base import NormalizedJob
from app.services.discovery.relevance import (
    build_relevance_keywords,
    evaluate_relevance,
    is_location_outside_india,
)

REMOTE_PATTERN = re.compile(
    r"\b(?:remote|work\s+from\s+home|wfh|anywhere|distributed)\b", re.IGNORECASE
)
ONSITE_PATTERN = re.compile(
    r"\b(?:onsite|on-site|in[- ]office|office[- ]only|hybrid)\b", re.IGNORECASE
)

EXPERIENCE_PATTERNS = (
    re.compile(
        r"(?:minimum|min\.?|at least|requires?|required)[^\d]{0,25}"
        r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s+"
        r"(?:of\s+)?(?:professional\s+|relevant\s+|work\s+)?experience",
        re.IGNORECASE,
    ),
    re.compile(
        r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)",
        re.IGNORECASE,
    ),
)

COUNTRY_BLOCK_PATTERNS = (
    (
        re.compile(r"\bus\s+citizens?\s+only\b", re.IGNORECASE),
        "US citizens only",
    ),
    (
        re.compile(r"\bu\.s\.\s+citizens?\s+only\b", re.IGNORECASE),
        "US citizens only",
    ),
    (
        re.compile(
            r"\bonly\s+(?:us|uk|eu)\s+(?:citizens?|residents?)\b",
            re.IGNORECASE,
        ),
        "US/UK/EU citizens or residents only",
    ),
    (
        re.compile(
            r"\bmust\s+(?:be\s+)?(?:a\s+)?(?:us|u\.s\.|united states)\s+citizen\b",
            re.IGNORECASE,
        ),
        "US citizenship required",
    ),
    (
        re.compile(
            r"\bmust\s+(?:reside|live|be\s+based)\s+in\s+(?:the\s+)?"
            r"(?:us|u\.s\.|united states|uk|u\.k\.|united kingdom|eu|e\.u\.|"
            r"european union)(?:\s*[/,]\s*(?:us|u\.s\.|uk|u\.k\.|eu|e\.u\.))*\b",
            re.IGNORECASE,
        ),
        "Must reside in US/UK/EU",
    ),
    (
        re.compile(r"\b(?:us|uk|eu)[- ]only\b", re.IGNORECASE),
        "US/UK/EU only",
    ),
    (
        re.compile(
            r"\bmust\s+be\s+(?:authorized|eligible)\s+to\s+work\s+in\s+"
            r"(?:the\s+)?(?:us|u\.s\.|united states|uk|u\.k\.|united kingdom|"
            r"eu|e\.u\.|european union)\b",
            re.IGNORECASE,
        ),
        "Work authorization restricted to US/UK/EU",
    ),
    (
        re.compile(
            r"\bmust\s+have\s+(?:the\s+)?(?:right|authorization)\s+to\s+work\s+in\s+"
            r"(?:the\s+)?(?:us|uk|eu)\b",
            re.IGNORECASE,
        ),
        "Work authorization restricted to US/UK/EU",
    ),
)


class PreFilterResult(BaseModel):
    is_eligible: bool
    reasons: list[str]


def clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(html.unescape(raw_html), "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def normalize_text(value: Optional[str]) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii")
    ascii_text = ascii_text.lower()
    ascii_text = re.sub(r"[^a-z0-9]+", " ", ascii_text)
    return re.sub(r"\s+", " ", ascii_text).strip()


def generate_fingerprint(
    company_name: Optional[str],
    job_title: Optional[str],
    location_raw: Optional[str],
) -> str:
    payload = "|".join(
        (
            normalize_text(company_name),
            normalize_text(job_title),
            normalize_text(location_raw),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def infer_experience_min_years(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    values: list[float] = []
    for pattern in EXPERIENCE_PATTERNS:
        for match in pattern.finditer(text):
            values.append(float(match.group(1)))
    if not values:
        return None
    return min(values)


def detect_remote(*texts: Optional[str]) -> bool:
    combined = " ".join(text for text in texts if text)
    if ONSITE_PATTERN.search(combined) and not REMOTE_PATTERN.search(combined):
        return False
    return bool(REMOTE_PATTERN.search(combined))


def is_onsite_only(*texts: Optional[str]) -> bool:
    combined = " ".join(text for text in texts if text)
    return bool(ONSITE_PATTERN.search(combined)) and not bool(
        REMOTE_PATTERN.search(combined)
    )


def detect_country_block(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    for pattern, reason in COUNTRY_BLOCK_PATTERNS:
        if pattern.search(text):
            return reason
    return None


def enrich_job(job: NormalizedJob) -> NormalizedJob:
    updates: dict = {}
    if not job.fingerprint:
        updates["fingerprint"] = generate_fingerprint(
            job.company_name, job.job_title, job.location_raw
        )
    if job.description_raw and not job.description_clean:
        updates["description_clean"] = clean_html(job.description_raw)

    description = job.description_clean or job.description_raw
    combined = " ".join(
        text for text in (job.job_title, job.location_raw, description) if text
    )
    if job.experience_min_years is None:
        inferred = infer_experience_min_years(combined)
        if inferred is not None:
            updates["experience_min_years"] = inferred
    if not job.is_remote:
        updates["is_remote"] = detect_remote(combined)

    return job.model_copy(update=updates) if updates else job


def prefilter_job(job: NormalizedJob, profile=None) -> PreFilterResult:
    enriched = enrich_job(job)
    text = " ".join(
        value
        for value in (
            enriched.job_title,
            enriched.location_raw,
            enriched.description_clean,
            enriched.description_raw,
        )
        if value
    )
    description = enriched.description_clean or enriched.description_raw
    keywords = build_relevance_keywords(
        getattr(profile, "target_roles", None),
        getattr(profile, "skills", None),
    )
    reasons: list[str] = evaluate_relevance(
        title=enriched.job_title,
        company_name=enriched.company_name,
        apply_url=enriched.apply_url,
        job_url=enriched.job_url,
        description=description,
        experience_min_years=enriched.experience_min_years,
        keywords=keywords,
    )

    if not enriched.is_remote and is_location_outside_india(
        enriched.location_raw, description
    ):
        reasons.append("Non-remote/onsite-only role")

    country_block = detect_country_block(text)
    if country_block:
        reasons.append(f"Explicit country restriction: {country_block}")

    return PreFilterResult(is_eligible=not reasons, reasons=reasons)


def deduplicate_jobs(jobs: Iterable[NormalizedJob]) -> list[NormalizedJob]:
    seen_fingerprints: set[str] = set()
    seen_urls: set[str] = set()
    unique_jobs: list[NormalizedJob] = []

    for job in jobs:
        enriched = enrich_job(job)
        fingerprint = enriched.fingerprint or generate_fingerprint(
            enriched.company_name, enriched.job_title, enriched.location_raw
        )
        if fingerprint in seen_fingerprints:
            continue
        url_key = enriched.job_url.strip().lower().rstrip("/")
        if url_key in seen_urls:
            continue
        seen_fingerprints.add(fingerprint)
        seen_urls.add(url_key)
        unique_jobs.append(enriched.model_copy(update={"fingerprint": fingerprint}))

    return unique_jobs
