import base64
import re
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from app.services.discovery.base import JobSourceAdapter, NormalizedJob
from app.services.discovery.deduplicator import (
    detect_remote,
    infer_experience_min_years,
)
from app.services.gmail.client import GmailClient, GmailError

TRACKING_PARAMS = {
    "trk",
    "trackingid",
    "refid",
    "ref",
    "source",
    "src",
    "lipi",
    "midtoken",
    "eid",
    "otptoken",
    "originalsubdomain",
    "sdfg",
    "from",
    "campaign",
    "campaignid",
    "adid",
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
    "_hsenc",
    "_hsmi",
}

GENERIC_TITLES = {
    "view job",
    "view jobs",
    "apply",
    "apply now",
    "see job",
    "see more",
    "view",
    "job details",
    "unsubscribe",
    "manage alerts",
    "view all jobs",
    "see all jobs",
}

PROVIDER_DOMAINS = {
    "linkedin": ("linkedin.com", "lnkd.in"),
    "naukri": ("naukri.com",),
    "indeed": ("indeed.com", "indeedemail.com"),
    "wellfound": ("wellfound.com", "angel.co"),
    "unknown": (
        "linkedin.com",
        "lnkd.in",
        "naukri.com",
        "indeed.com",
        "indeedemail.com",
        "wellfound.com",
        "angel.co",
    ),
}

COMPANY_CLASS_PATTERNS = (
    re.compile(r"company", re.IGNORECASE),
    re.compile(r"employer", re.IGNORECASE),
    re.compile(r"organization", re.IGNORECASE),
)
LOCATION_CLASS_PATTERNS = (
    re.compile(r"location", re.IGNORECASE),
    re.compile(r"companyLocation", re.IGNORECASE),
    re.compile(r"job-location", re.IGNORECASE),
)


class ParsedAlertJob(BaseModel):
    provider: str
    job_title: str
    company_name: str
    job_url: str
    location_raw: Optional[str] = None
    description_clean: Optional[str] = None


def decode_gmail_body(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("utf-8")).decode(
        "utf-8", errors="replace"
    )


def extract_html_body(message: dict) -> str:
    payload = message.get("payload") or {}
    html_parts: list[str] = []
    text_parts: list[str] = []

    def walk(part: dict) -> None:
        mime_type = (part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        data = body.get("data")
        if data:
            decoded = decode_gmail_body(data)
            if mime_type == "text/html":
                html_parts.append(decoded)
            elif mime_type == "text/plain":
                text_parts.append(decoded)
        for child in part.get("parts") or []:
            if isinstance(child, dict):
                walk(child)

    walk(payload)
    if html_parts:
        return "\n".join(html_parts)
    return "\n".join(text_parts)


def extract_header(message: dict, name: str) -> str:
    headers = (message.get("payload") or {}).get("headers") or []
    for header in headers:
        if (header.get("name") or "").lower() == name.lower():
            return header.get("value") or ""
    return ""


def detect_provider(sender: str, subject: str, html_body: str) -> str:
    haystack = f"{sender} {subject} {html_body}".lower()
    if "linkedin" in haystack:
        return "linkedin"
    if "naukri" in haystack:
        return "naukri"
    if "indeed" in haystack:
        return "indeed"
    if "wellfound" in haystack or "angel.co" in haystack:
        return "wellfound"
    return "unknown"


def clean_url(url: str) -> str:
    parsed = urlparse(url)
    filtered_query = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_PARAMS:
            continue
        filtered_query.append((key, value))
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(filtered_query),
            "",
        )
    )


async def resolve_redirect_url(url: str, client: httpx.AsyncClient) -> str:
    try:
        async with client.stream("GET", url, follow_redirects=True) as response:
            final_url = str(response.url)
        return clean_url(final_url)
    except httpx.HTTPError:
        return clean_url(url)


def _is_candidate_href(href: str, provider: str) -> bool:
    if not href or href.startswith("mailto:") or href.startswith("#"):
        return False
    parsed = urlparse(href)
    host = (parsed.netloc or "").lower()
    if not host:
        return False
    domains = PROVIDER_DOMAINS.get(provider, PROVIDER_DOMAINS["unknown"])
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _find_class_text(container, patterns) -> Optional[str]:
    for pattern in patterns:
        element = container.find(class_=pattern)
        if element:
            text = element.get_text(" ", strip=True)
            if text:
                return text
    return None


def _find_field(anchor, patterns) -> tuple[Optional[str], Optional[object]]:
    container = anchor
    for _ in range(4):
        container = container.parent
        if container is None:
            break
        text = _find_class_text(container, patterns)
        if text:
            return text, container
    return None, None


def _company_from_text(card) -> Optional[str]:
    if card is None:
        return None
    text = card.get_text(" ", strip=True)
    patterns = (
        r"(?:Company|Employer)\s*[:\-]\s*([^|·\n]{2,80})",
        r"\bat\s+([A-Z][\w&.\- ]{2,80})",
        r"^([^·|\n]{2,80})\s*[·|]",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            candidate = match.group(1).strip()
            if candidate and candidate.lower() not in GENERIC_TITLES:
                return candidate
    return None


def _location_from_text(card) -> Optional[str]:
    if card is None:
        return None
    text = card.get_text(" ", strip=True)
    match = re.search(
        r"\b(Remote(?:[- ](?:India|US|UK|EU|Worldwide|Global))?|Hybrid|Onsite)\b",
        text,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def parse_alert_email(
    html_body: str,
    sender: str = "",
    subject: str = "",
) -> list[ParsedAlertJob]:
    provider = detect_provider(sender, subject, html_body)
    soup = BeautifulSoup(html_body, "html.parser")
    parsed_jobs: list[ParsedAlertJob] = []
    seen: set[tuple[str, str]] = set()

    for anchor in soup.find_all("a", href=True):
        href = (anchor.get("href") or "").strip()
        if not _is_candidate_href(href, provider):
            continue

        card = anchor.find_parent(["tr", "li", "article", "div"]) or anchor.parent
        title = anchor.get_text(" ", strip=True)
        if not title or title.lower() in GENERIC_TITLES:
            heading = card.find(["h1", "h2", "h3", "h4"]) if card else None
            if heading:
                title = heading.get_text(" ", strip=True)
        if not title or title.lower() in GENERIC_TITLES or len(title) > 200:
            continue

        company, company_container = _find_field(anchor, COMPANY_CLASS_PATTERNS)
        if not company:
            company = _company_from_text(card)
        if not company:
            continue

        location, _ = _find_field(anchor, LOCATION_CLASS_PATTERNS)
        if not location:
            location = _location_from_text(card)

        description_card = company_container or card
        description = (
            description_card.get_text(" ", strip=True) if description_card else None
        )

        key = (title.strip().lower(), company.strip().lower())
        if key in seen:
            continue
        seen.add(key)

        parsed_jobs.append(
            ParsedAlertJob(
                provider=provider,
                job_title=title.strip(),
                company_name=company.strip(),
                job_url=href,
                location_raw=location.strip() if location else None,
                description_clean=description,
            )
        )

    return parsed_jobs


class GmailAlertsAdapter(JobSourceAdapter):
    source = "gmail"

    def __init__(
        self,
        gmail_client: GmailClient,
        client: Optional[httpx.AsyncClient] = None,
        query: Optional[str] = None,
        max_results: int = 50,
        timeout: Optional[float] = None,
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self.gmail_client = gmail_client
        self.query = query
        self.max_results = max_results

    async def fetch_jobs(self) -> list[NormalizedJob]:
        if not self.gmail_client.is_configured:
            return []

        messages = await self.gmail_client.fetch_unread_alert_messages(
            query=self.query, max_results=self.max_results
        )
        jobs: list[NormalizedJob] = []

        async with self._client_context() as http_client:
            for message in messages:
                message_id = message.get("id")
                try:
                    sender = extract_header(message, "From")
                    subject = extract_header(message, "Subject")
                    html_body = extract_html_body(message)
                    parsed_jobs = parse_alert_email(
                        html_body, sender=sender, subject=subject
                    )
                    for parsed in parsed_jobs:
                        resolved_url = await resolve_redirect_url(
                            parsed.job_url, http_client
                        )
                        text = " ".join(
                            value
                            for value in (
                                parsed.job_title,
                                parsed.company_name,
                                parsed.location_raw,
                                parsed.description_clean,
                            )
                            if value
                        )
                        jobs.append(
                            NormalizedJob(
                                source=f"gmail_{parsed.provider}",
                                company_name=parsed.company_name,
                                job_title=parsed.job_title,
                                job_url=resolved_url,
                                apply_url=resolved_url,
                                location_raw=parsed.location_raw,
                                is_remote=detect_remote(text),
                                experience_min_years=infer_experience_min_years(
                                    text
                                ),
                                description_raw=parsed.description_clean,
                                description_clean=parsed.description_clean,
                            )
                        )
                except Exception:
                    continue
                finally:
                    if message_id:
                        try:
                            await self.gmail_client.mark_as_read(message_id)
                        except (httpx.HTTPError, GmailError):
                            pass

        return jobs
