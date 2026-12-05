import asyncio
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import dns.exception
import dns.resolver
import httpx

from app.core.config import settings
from app.db.models import Job

_EMAIL_PATTERN = re.compile(
    r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}",
    re.IGNORECASE,
)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_ATS_DOMAINS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workable.com",
    "myworkdayjobs.com",
    "icims.com",
    "smartrecruiters.com",
    "bamboohr.com",
    "jobvite.com",
)
_BLOCKED_LOCAL_PARTS = {"noreply", "no-reply", "donotreply", "support"}
_HIRING_LOCAL_PARTS = ("hr", "careers", "talent", "jobs", "recruiting")
_MAX_SOURCE_PAGES = 6
_MAX_CONTACT_PAGES = 12


class _PageLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._anchor_text: list[str] = []
        self._current_href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            self._current_href = dict(attrs).get("href")
            self._anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._anchor_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a":
            if self._current_href:
                self.links.append(
                    (
                        self._current_href.strip(),
                        " ".join(self._anchor_text).strip(),
                    )
                )
            self._current_href = None
            self._anchor_text = []


def _is_ats_host(host: str) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in _ATS_DOMAINS)


def _base_domain(host: str) -> str:
    labels = host.lower().strip(".").split(".")
    while len(labels) > 2 and labels[0] in {
        "www", "careers", "jobs", "apply", "hr", "talent",
    }:
        labels.pop(0)
    if len(labels) >= 3 and ".".join(labels[-2:]) in {
        "co.uk", "org.uk", "com.au", "co.in", "com.br",
    }:
        return ".".join(labels[-3:])
    return ".".join(labels)


def _company_domain(host: str) -> str | None:
    if _is_ats_host(host) or host.lower().endswith(
        (".localhost", ".local", ".internal")
    ):
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        return _base_domain(host)


def _is_hiring_email(value: str) -> bool:
    match = _EMAIL_PATTERN.fullmatch(value.strip().strip(".,;:()[]<>"))
    if not match:
        return False
    local_part = match.group(0).rsplit("@", 1)[0].casefold()
    normalized = local_part.replace("_", "-").split("+", 1)[0]
    if normalized in _BLOCKED_LOCAL_PARTS:
        return False
    return any(
        normalized == prefix or normalized.startswith(f"{prefix}.")
        or normalized.startswith(f"{prefix}-")
        for prefix in _HIRING_LOCAL_PARTS
    )


def _hiring_email_in(text: str) -> str | None:
    return next(
        (
            match.group(0).rstrip(".,;:)")
            for match in _EMAIL_PATTERN.finditer(text)
            if _is_hiring_email(match.group(0))
        ),
        None,
    )


def _normalized_http_url(value: str, base: str | None = None) -> str | None:
    url = urljoin(base, value) if base else value
    parsed = urlsplit(url)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        return None
    return url


async def _is_public_url(value: str) -> bool:
    parsed = urlsplit(value)
    host = parsed.hostname
    if not host or host.lower() == "localhost" or host.lower().endswith(
        (".localhost", ".local", ".internal")
    ):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            records = await asyncio.wait_for(
                asyncio.to_thread(
                    socket.getaddrinfo,
                    host,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                ),
                timeout=4,
            )
        except (OSError, asyncio.TimeoutError):
            return False
        return bool(records) and all(
            ipaddress.ip_address(record[4][0]).is_global for record in records
        )
    return address.is_global


async def _fetch_html(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[str, str] | None:
    current_url = url
    for _ in range(4):
        if not await _is_public_url(current_url):
            return None
        response = await client.get(current_url)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                return None
            next_url = _normalized_http_url(location, current_url)
            if next_url is None:
                return None
            current_url = next_url
            continue
        response.raise_for_status()
        if "html" not in response.headers.get("content-type", "").lower():
            return None
        return response.text, str(response.url)
    return None


def _url_from_text(value: str) -> list[str]:
    return [
        match.group(0).rstrip(".,;:)")
        for match in _URL_PATTERN.finditer(value)
    ]


async def _has_mx_record(domain: str) -> bool:
    def resolve() -> bool:
        try:
            return bool(dns.resolver.resolve(domain, "MX", lifetime=3))
        except (dns.exception.DNSException, OSError):
            return False

    return await asyncio.to_thread(resolve)


async def find_hr_email_for_job(job: Job) -> str | None:
    description = " ".join(
        (
            getattr(job, "description", None) or "",
            getattr(job, "description_clean", None) or "",
            getattr(job, "description_raw", None) or "",
        )
    )
    seed_values = [
        getattr(job, "apply_url", None),
        getattr(job, "job_url", None),
        *_url_from_text(description),
    ]
    for source in (description, *seed_values):
        direct_email = _hiring_email_in(source or "")
        if direct_email:
            return direct_email
    seed_urls = list(
        dict.fromkeys(
            normalized
            for value in seed_values
            if value and (normalized := _normalized_http_url(value))
        )
    )[:_MAX_SOURCE_PAGES]
    domains: list[str] = []
    contact_urls: list[str] = []

    for url in seed_urls:
        if await _is_public_url(url):
            host = urlsplit(url).hostname or ""
            domain = _company_domain(host) if host else None
            if domain and domain not in domains:
                domains.append(domain)

    async with httpx.AsyncClient(
        timeout=settings.DISCOVERY_HTTP_TIMEOUT_SECONDS,
        follow_redirects=False,
        headers={"User-Agent": settings.DISCOVERY_USER_AGENT},
    ) as client:
        for url in seed_urls:
            try:
                fetched = await _fetch_html(client, url)
            except httpx.HTTPError:
                continue
            if fetched is None:
                continue
            html, final_url = fetched
            email = _hiring_email_in(html)
            if email:
                return email

            parser = _PageLinks()
            parser.feed(html)
            for href, label in parser.links:
                link = _normalized_http_url(href, final_url)
                if link is None:
                    continue
                host = urlsplit(link).hostname or ""
                domain = _company_domain(host) if host else None
                if domain and domain not in domains and await _is_public_url(link):
                    domains.append(domain)
                if (
                    not _is_ats_host(host)
                    and re.search(
                        r"careers?|contact|recruit", f"{href} {label}", re.I
                    )
                ):
                    contact_urls.append(link)

    for domain in domains:
        contact_urls.extend(
            (
                f"https://{domain}/careers",
                f"https://{domain}/contact",
            )
        )
    contact_urls = list(dict.fromkeys(contact_urls))[:_MAX_CONTACT_PAGES]

    async with httpx.AsyncClient(
        timeout=settings.DISCOVERY_HTTP_TIMEOUT_SECONDS,
        follow_redirects=False,
        headers={"User-Agent": settings.DISCOVERY_USER_AGENT},
    ) as client:
        for url in contact_urls:
            try:
                fetched = await _fetch_html(client, url)
            except httpx.HTTPError:
                continue
            if fetched is None:
                continue
            email = _hiring_email_in(fetched[0])
            if email:
                return email

    for domain in domains:
        if await _has_mx_record(domain):
            return f"careers@{domain}"
    return None
