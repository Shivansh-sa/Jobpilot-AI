import asyncio
import ipaddress
import re
import socket
import sys
import threading
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.core.config import BACKEND_DIR, settings
from app.db.models import Application, Job
from app.schemas.profile import Profile

GENERATED_RESUMES_DIR = BACKEND_DIR / "generated_resumes"
_HUMAN_SESSIONS: dict[
    str, tuple[Any, Browser, BrowserContext, Page, bool]
] = {}
_FIELD_SELECTOR = (
    "input:not([type='hidden']):not([type='submit']):not([type='button'])"
    ":not([type='checkbox']):not([type='radio']):not([type='file']),"
    "textarea, select"
)
_FIELD_METADATA_SCRIPT = """elements => elements.map((el, index) => ({
  index,
  tag: el.tagName.toLowerCase(),
  type: (el.getAttribute('type') || '').toLowerCase(),
  descriptor: [
    el.name, el.id, el.getAttribute('placeholder'),
    el.getAttribute('aria-label'),
    Array.from(el.labels || []).map(label => label.innerText).join(' ')
  ].filter(Boolean).join(' ').toLowerCase(),
  required: el.required,
  visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
  disabled: el.disabled,
  options: el.tagName.toLowerCase() === 'select'
    ? Array.from(el.options).map(option => ({
        label: option.label, value: option.value
      }))
    : []
}))"""


class BrowserApplyError(RuntimeError):
    pass


class _PlaywrightWorker:
    def __init__(self) -> None:
        self._ready = threading.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._startup_error: Optional[Exception] = None
        self._thread = threading.Thread(
            target=self._run,
            name="jobpilot-playwright",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise RuntimeError("Playwright worker did not start in time")
        if self._startup_error is not None:
            raise RuntimeError("Could not start Playwright worker") from self._startup_error

    def _run(self) -> None:
        try:
            self._loop = (
                asyncio.ProactorEventLoop()
                if sys.platform == "win32"
                else asyncio.new_event_loop()
            )
            asyncio.set_event_loop(self._loop)
        except Exception as exc:
            self._startup_error = exc
            self._ready.set()
            return

        self._ready.set()
        self._loop.run_forever()
        pending = asyncio.all_tasks(self._loop)
        for task in pending:
            task.cancel()
        if pending:
            self._loop.run_until_complete(
                asyncio.gather(*pending, return_exceptions=True)
            )
        self._loop.close()

    def submit(self, coroutine: Any):
        if self._loop is None or not self._thread.is_alive():
            raise RuntimeError("Playwright worker is not running")
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop)

    def stop(self) -> None:
        if self._loop is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                raise RuntimeError("Playwright worker did not stop in time")


_playwright_worker: Optional[_PlaywrightWorker] = None
_playwright_worker_lock = threading.Lock()


def _get_playwright_worker() -> _PlaywrightWorker:
    global _playwright_worker
    with _playwright_worker_lock:
        if _playwright_worker is None:
            _playwright_worker = _PlaywrightWorker()
        return _playwright_worker


def _is_public_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_global
    except ValueError:
        return False


async def _is_public_http_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            return False
        host = parsed.hostname.rstrip(".").lower()
        if host in {"localhost"} or host.endswith((".localhost", ".local", ".internal")):
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            records = await asyncio.wait_for(
                asyncio.to_thread(
                    socket.getaddrinfo,
                    host,
                    parsed.port or (443 if parsed.scheme.lower() == "https" else 80),
                    type=socket.SOCK_STREAM,
                ),
                timeout=5,
            )
            return bool(records) and all(
                _is_public_ip(record[4][0]) for record in records
            )
        return address.is_global
    except (OSError, ValueError, asyncio.TimeoutError):
        return False


async def _guard_public_requests(route: Any, request: Any) -> None:
    parsed = urlsplit(request.url)
    if parsed.scheme.lower() in {"data", "blob", "about"}:
        await route.continue_()
    elif await _is_public_http_url(request.url):
        await route.continue_()
    else:
        await route.abort()


def _profile_values(profile: Profile) -> dict[str, str]:
    name_parts = profile.basics.name.split()
    education = profile.education[0] if profile.education else None
    links = profile.basics.links

    def find_link(fragment: str) -> str:
        return next((link for link in links if fragment in link.lower()), "")

    website = next(
        (
            link for link in links
            if not any(domain in link.lower() for domain in ("linkedin.", "github."))
        ),
        "",
    )
    graduation_year = ""
    if education and education.year:
        years = re.findall(r"(?:19|20)\d{2}", education.year)
        graduation_year = years[-1] if years else education.year

    return {
        "full_name": profile.basics.name,
        "first_name": name_parts[0] if name_parts else "",
        "last_name": " ".join(name_parts[1:]) if len(name_parts) > 1 else "",
        "email": profile.basics.email or "",
        "phone": profile.basics.phone or "",
        "location": profile.basics.location or "",
        "linkedin": find_link("linkedin."),
        "github": find_link("github."),
        "website": website,
        "school": education.institution if education else "",
        "degree": education.degree if education else "",
        "discipline": education.field_of_study if education else "",
        "graduation_year": graduation_year,
    }


def _matching_select_option(field: dict, value: str) -> Optional[dict]:
    wanted = value.casefold().strip()
    options = field["options"]
    exact = next(
        (
            option for option in options
            if option["label"].strip().casefold() == wanted
            or option["value"].strip().casefold() == wanted
        ),
        None,
    )
    if exact:
        return exact

    partial = next(
        (
            option for option in options
            if wanted in option["label"].casefold()
            or (
                len(option["label"].strip()) >= 4
                and option["label"].strip().casefold() in wanted
            )
        ),
        None,
    )
    if partial:
        return partial

    if "degree" in field["descriptor"]:
        lower = wanted.replace(".", "").replace(" ", "")
        degree_terms = (
            ("bachelor", "undergraduate", "btech", "bsc", "beng")
            if any(term in lower for term in ("btech", "bsc", "beng", "bachelor"))
            else ("master", "graduate", "msc", "meng")
            if any(term in lower for term in ("master", "msc", "meng"))
            else ()
        )
        if degree_terms:
            return next(
                (
                    option for option in options
                    if any(term in option["label"].casefold() for term in degree_terms)
                ),
                None,
            )
    return None


def _field_value(descriptor: str, tag: str, values: dict[str, str], cover_letter: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", descriptor).strip()
    if "email" in text:
        return values["email"]
    if any(word in text for word in ("phone", "mobile", "telephone")):
        return values["phone"]
    if "linkedin" in text:
        return values["linkedin"]
    if "github" in text:
        return values["github"]
    if any(word in text for word in ("portfolio", "website", "personal site")):
        return values["website"]
    if "first name" in text or text in {"first", "given name"}:
        return values["first_name"]
    if "last name" in text or "surname" in text or text in {"last", "family name"}:
        return values["last_name"]
    if any(word in text for word in ("university", "college", "school")):
        return values["school"]
    if "degree" in text:
        return values["degree"]
    if any(word in text for word in ("discipline", "major", "field of study")):
        return values["discipline"]
    if any(word in text for word in ("graduation", "graduating", "completion year")):
        return values["graduation_year"]
    if any(word in text for word in ("location", "city", "address")):
        return values["location"]
    if tag == "textarea" and any(
        word in text for word in ("cover letter", "additional information", "message")
    ):
        return cover_letter
    if "name" in text and "company" not in text:
        return values["full_name"]
    return ""


async def _fill_application_fields(
    page: Page,
    application: Application,
    profile: Profile,
    resume_pdf_path: str,
) -> None:
    fields = await page.locator(_FIELD_SELECTOR).evaluate_all(
        _FIELD_METADATA_SCRIPT
    )
    values = _profile_values(profile)
    for field in fields:
        if not field["visible"] or field["disabled"]:
            continue
        value = _field_value(
            field["descriptor"],
            field["tag"],
            values,
            application.cover_letter_text or "",
        )
        if not value:
            continue

        control = page.locator(_FIELD_SELECTOR).nth(field["index"])
        if field["tag"] == "select":
            option = _matching_select_option(field, value)
            if option and option["value"]:
                await control.select_option(value=option["value"])
        elif field.get("type") == "date" and re.fullmatch(r"\d{4}", value):
            continue
        else:
            await control.fill(value)

    file_fields = await page.locator("input[type='file']").evaluate_all(
        """elements => elements.map((el, index) => ({
          index,
          descriptor: [
            el.name, el.id, el.getAttribute('accept'),
            el.getAttribute('aria-label'),
            Array.from(el.labels || []).map(label => label.innerText).join(' ')
          ].filter(Boolean).join(' ').toLowerCase(),
          accept: (el.getAttribute('accept') || '').toLowerCase()
        }))"""
    )
    resume_fields = [
        field for field in file_fields
        if "resume" in field["descriptor"]
        or "curriculum vitae" in field["descriptor"]
        or "cv" in field["descriptor"].split()
        or "pdf" in field["accept"]
    ]
    target_file = resume_fields or [
        field for field in file_fields if not field["accept"]
    ]
    if target_file:
        await page.locator("input[type='file']").nth(
            target_file[0]["index"]
        ).set_input_files(resume_pdf_path)


async def _required_fields_missing(page: Page) -> list[str]:
    fields = await page.locator(
        "input[required], textarea[required], select[required], "
        "input[aria-required='true'], textarea[aria-required='true'], "
        "select[aria-required='true']"
    ).evaluate_all(
        """elements => elements.filter(el => {
          if (el.disabled || !(el.offsetWidth || el.offsetHeight || el.getClientRects().length)) return false;
          if (el.type === 'file') return !el.files || el.files.length === 0;
          if (el.type === 'checkbox') return !el.checked;
          if (el.type === 'radio') {
            const group = el.form && el.name
              ? Array.from(el.form.elements).filter(item => item.type === 'radio' && item.name === el.name)
              : [el];
            return !group.some(item => item.checked);
          }
          return !String(el.value || '').trim() || (el.required && !el.checkValidity());
        }).map(el => {
          const label = Array.from(el.labels || []).map(item => item.innerText).join(' ');
          return label || el.getAttribute('aria-label') || el.name || el.id || 'required field';
        })"""
    )
    return fields


async def _detect_blocker(page: Page) -> Optional[str]:
    captcha_selectors = (
        "iframe[src*='recaptcha' i]",
        "iframe[title*='captcha' i]",
        "iframe[src*='hcaptcha' i]",
        "iframe[src*='turnstile' i]",
        "iframe[src*='challenges.cloudflare.com' i]",
        "[class*='hcaptcha' i]",
        "[class*='turnstile' i]",
        "[id*='captcha' i]",
        "[id*='turnstile' i]",
        "[name*='cf-turnstile' i]",
        "[data-sitekey]",
    )
    for selector in captcha_selectors:
        if await page.locator(selector).count():
            return "CAPTCHA or anti-bot verification detected."

    body_text = await page.locator("body").inner_text()
    if re.search(r"captcha|verify you are human|security check", body_text, re.I):
        return "CAPTCHA or anti-bot verification detected."
    if re.search(
        r"sign in to continue|log in to continue|login to apply|sign in to apply",
        body_text,
        re.I,
    ):
        return "Login required; sign in manually in the browser window."

    password_fields = page.locator("input[type='password']")
    for index in range(await password_fields.count()):
        if await password_fields.nth(index).is_visible():
            return "Login required; sign in manually in the browser window."
    return None


async def _click_initial_apply(page: Page) -> None:
    pattern = re.compile(
        r"^\s*apply(?:\s+for\s+this\s+(?:job|role))?(?:\s+now)?\s*$",
        re.I,
    )
    for role in ("button", "link"):
        candidates = page.get_by_role(role, name=pattern)
        for index in range(await candidates.count()):
            candidate = candidates.nth(index)
            if await candidate.is_visible() and await candidate.is_enabled():
                await candidate.click(timeout=3000)
                with suppress(PlaywrightTimeoutError):
                    await page.wait_for_load_state(
                        "domcontentloaded", timeout=3000
                    )
                return


async def _screenshot(page: Page, application_id: str, label: str) -> str:
    directory = GENERATED_RESUMES_DIR / "screenshots"
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{application_id}_{label}_{uuid.uuid4().hex[:8]}.png"
    path = directory / filename
    await page.screenshot(path=str(path), full_page=True)
    return str(path)


async def _close_session(application_id: str) -> None:
    session = _HUMAN_SESSIONS.pop(application_id, None)
    if session is None:
        return
    playwright, browser, context, page, connected_over_cdp = session
    if connected_over_cdp:
        with suppress(PlaywrightError):
            await page.close()
    else:
        with suppress(PlaywrightError):
            await context.close()
        with suppress(PlaywrightError):
            await browser.close()
    with suppress(PlaywrightError):
        await playwright.stop()


async def _close_human_sessions() -> None:
    for application_id in list(_HUMAN_SESSIONS):
        await _close_session(application_id)


async def close_human_sessions() -> None:
    global _playwright_worker
    with _playwright_worker_lock:
        worker = _playwright_worker
    if worker is None:
        return

    await asyncio.wrap_future(worker.submit(_close_human_sessions()))
    await asyncio.to_thread(worker.stop)
    with _playwright_worker_lock:
        if _playwright_worker is worker:
            _playwright_worker = None


async def _retain_for_human(
    application_id: str,
    playwright: Any,
    browser: Browser,
    context: BrowserContext,
    page: Page,
    reason: str,
    connected_over_cdp: bool,
) -> dict[str, Optional[str]]:
    while len(_HUMAN_SESSIONS) >= 3:
        await _close_session(next(iter(_HUMAN_SESSIONS)))
    screenshot_path = await _screenshot(page, application_id, "needs-human")
    _HUMAN_SESSIONS[application_id] = (
        playwright,
        browser,
        context,
        page,
        connected_over_cdp,
    )
    return {
        "status": "needs_human_input",
        "reason": reason,
        "screenshot_path": screenshot_path,
    }


async def _apply_via_browser(
    job: Job,
    application: Application,
    profile: Profile,
    resume_pdf_path: str,
) -> dict[str, Optional[str]]:
    apply_url = job.apply_url or job.job_url
    resume_path = Path(resume_pdf_path)
    if not apply_url:
        raise BrowserApplyError("This job does not have an application URL.")
    if resume_path.suffix.lower() != ".pdf" or not resume_path.is_file():
        raise BrowserApplyError("The tailored resume PDF is missing or invalid.")
    if not await _is_public_http_url(apply_url):
        raise BrowserApplyError("The application URL is not a public HTTP(S) URL.")

    application_id = str(application.id)
    await _close_session(application_id)

    playwright = await async_playwright().start()
    browser: Optional[Browser] = None
    context: Optional[BrowserContext] = None
    page: Optional[Page] = None
    connected_over_cdp = False
    retained = False
    try:
        if settings.PLAYWRIGHT_PREFER_EXISTING_CHROME:
            try:
                browser = await playwright.chromium.connect_over_cdp(
                    settings.PLAYWRIGHT_CDP_URL,
                    timeout=3000,
                )
                connected_over_cdp = True
            except PlaywrightError:
                browser = None

        if connected_over_cdp:
            if browser is None or not browser.contexts:
                raise BrowserApplyError(
                    "Connected Chrome has no default browser context; open a normal Chrome window and retry."
                )
            context = browser.contexts[0]
        else:
            browser = await playwright.chromium.launch(
                headless=settings.PLAYWRIGHT_HEADLESS,
                slow_mo=150,
            )
            context = await browser.new_context()

        if browser is None or context is None:
            raise BrowserApplyError("Could not initialize a browser context.")
        page = await context.new_page()
        await page.route("**/*", _guard_public_requests)
        await page.goto(
            apply_url,
            wait_until="domcontentloaded",
            timeout=30_000,
        )
        await _click_initial_apply(page)

        blocker = await _detect_blocker(page)
        if blocker:
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                blocker,
                connected_over_cdp,
            )
            retained = True
            return result

        await _fill_application_fields(
            page,
            application,
            profile,
            str(resume_path),
        )
        blocker = await _detect_blocker(page)
        if blocker:
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                blocker,
                connected_over_cdp,
            )
            retained = True
            return result
        missing_fields = await _required_fields_missing(page)
        if missing_fields:
            reason = "Required fields need manual input: " + ", ".join(
                missing_fields
            )
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                reason,
                connected_over_cdp,
            )
            retained = True
            return result

        if not settings.PLAYWRIGHT_AUTO_SUBMIT:
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                "Automatic submission is disabled; review and submit manually.",
                connected_over_cdp,
            )
            retained = True
            return result

        submit_pattern = re.compile(
            r"^\s*(submit(?:\s+your)?\s+application|submit|send\s+application|apply\s+now)\s*$",
            re.I,
        )
        submit_button = page.get_by_role("button", name=submit_pattern).first
        if not await submit_button.count():
            submit_button = page.locator("input[type='submit']").first
        if not await submit_button.count() or not await submit_button.is_enabled():
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                "Could not identify an enabled application Submit button.",
                connected_over_cdp,
            )
            retained = True
            return result
        await submit_button.click(timeout=5000)
        try:
            await page.get_by_text(
                re.compile(r"thank you|application received|submitted", re.I)
            ).first.wait_for(state="visible", timeout=15_000)
        except PlaywrightTimeoutError:
            result = await _retain_for_human(
                application_id,
                playwright,
                browser,
                context,
                page,
                "Submit was clicked, but no application confirmation appeared.",
                connected_over_cdp,
            )
            retained = True
            return result

        screenshot_path = await _screenshot(page, application_id, "submitted")
        return {
            "status": "submitted",
            "channel": "browser_agent",
            "screenshot_path": screenshot_path,
        }
    except PlaywrightError as exc:
        raise BrowserApplyError(f"Browser application failed: {exc}") from exc
    finally:
        if not retained:
            if page is not None:
                with suppress(PlaywrightError):
                    await page.close()
            if not connected_over_cdp and context is not None:
                with suppress(PlaywrightError):
                    await context.close()
            if not connected_over_cdp and browser is not None:
                with suppress(PlaywrightError):
                    await browser.close()
            with suppress(PlaywrightError):
                await playwright.stop()


async def apply_via_browser(
    job: Job,
    application: Application,
    profile: Profile,
    resume_pdf_path: str,
) -> dict[str, Optional[str]]:
    worker = _get_playwright_worker()
    result = worker.submit(
        _apply_via_browser(job, application, profile, resume_pdf_path)
    )
    return await asyncio.wrap_future(result)
