import asyncio
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from typing import Optional
import uuid

import pytest
from playwright.async_api import Error as PlaywrightError

from app.core.config import Settings
from app.schemas.profile import Profile
from app.services.automation import browser_applier


class FakeControl:
    def __init__(self, values: dict[str, str], key: str) -> None:
        self.values = values
        self.key = key

    async def fill(self, value: str) -> None:
        self.values[self.key] = value

    async def select_option(self, value: str) -> None:
        self.values[self.key] = value

    async def set_input_files(self, value: str) -> None:
        self.values[self.key] = value


class FakeLocator:
    def __init__(
        self,
        items: list[dict],
        values: dict[str, str],
        prefix: str,
    ) -> None:
        self.items = items
        self.values = values
        self.prefix = prefix

    async def evaluate_all(self, _script: str) -> list[dict]:
        return self.items

    def nth(self, index: int) -> FakeControl:
        return FakeControl(self.values, f"{self.prefix}{index}")


class FakeFormPage:
    def __init__(self, fields: list[dict], files: list[dict]) -> None:
        self.fields = fields
        self.files = files
        self.values: dict[str, str] = {}

    def locator(self, selector: str) -> FakeLocator:
        if selector == browser_applier._FIELD_SELECTOR:
            return FakeLocator(self.fields, self.values, "field-")
        return FakeLocator(self.files, self.values, "file-")


def candidate_profile() -> Profile:
    return Profile(
        basics={
            "name": "Ada Lovelace",
            "location": "London",
            "email": "ada@example.test",
            "phone": "+44 123456789",
            "links": [
                "https://linkedin.example/ada",
                "https://github.example/ada",
                "https://portfolio.example",
            ],
        },
        education=[
            {
                "institution": "Example University",
                "degree": "BSc",
                "field_of_study": "Computer Science",
                "year": "2027",
            }
        ],
    )


@pytest.mark.asyncio
async def test_fill_application_fields_maps_profile_and_uploads_resume(
    tmp_path,
) -> None:
    fields = [
        {"index": 0, "tag": "input", "descriptor": "full name", "visible": True, "disabled": False, "options": []},
        {"index": 1, "tag": "input", "descriptor": "first name", "visible": True, "disabled": False, "options": []},
        {"index": 2, "tag": "input", "descriptor": "last name", "visible": True, "disabled": False, "options": []},
        {"index": 3, "tag": "input", "descriptor": "email address", "visible": True, "disabled": False, "options": []},
        {"index": 4, "tag": "input", "descriptor": "phone number", "visible": True, "disabled": False, "options": []},
        {"index": 5, "tag": "input", "descriptor": "city", "visible": True, "disabled": False, "options": []},
        {"index": 6, "tag": "input", "descriptor": "linkedin profile", "visible": True, "disabled": False, "options": []},
        {"index": 7, "tag": "input", "descriptor": "github profile", "visible": True, "disabled": False, "options": []},
        {"index": 8, "tag": "input", "descriptor": "portfolio website", "visible": True, "disabled": False, "options": []},
        {"index": 9, "tag": "input", "descriptor": "university", "visible": True, "disabled": False, "options": []},
        {"index": 10, "tag": "input", "descriptor": "degree", "visible": True, "disabled": False, "options": []},
        {"index": 11, "tag": "input", "descriptor": "major", "visible": True, "disabled": False, "options": []},
        {"index": 12, "tag": "input", "descriptor": "graduation year", "visible": True, "disabled": False, "options": []},
        {"index": 13, "tag": "textarea", "descriptor": "cover letter", "visible": True, "disabled": False, "options": []},
    ]
    files = [
        {"index": 0, "descriptor": "profile photo image/*", "accept": "image/*"},
        {"index": 1, "descriptor": "resume upload application/pdf", "accept": "application/pdf"},
    ]
    page = FakeFormPage(fields, files)
    application = SimpleNamespace(cover_letter_text="Cover letter content")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")

    await browser_applier._fill_application_fields(
        page, application, candidate_profile(), str(resume)
    )

    assert page.values["field-0"] == "Ada Lovelace"
    assert page.values["field-1"] == "Ada"
    assert page.values["field-2"] == "Lovelace"
    assert page.values["field-3"] == "ada@example.test"
    assert page.values["field-5"] == "London"
    assert page.values["field-6"] == "https://linkedin.example/ada"
    assert page.values["field-7"] == "https://github.example/ada"
    assert page.values["field-8"] == "https://portfolio.example"
    assert page.values["field-9"] == "Example University"
    assert page.values["field-10"] == "BSc"
    assert page.values["field-11"] == "Computer Science"
    assert page.values["field-12"] == "2027"
    assert page.values["field-13"] == "Cover letter content"
    assert "file-0" not in page.values
    assert page.values["file-1"] == str(resume)


@pytest.mark.asyncio
async def test_detect_blocker_pauses_for_captcha() -> None:
    class CaptchaLocator:
        async def count(self) -> int:
            return 1

    class CaptchaPage:
        def locator(self, _selector: str) -> CaptchaLocator:
            return CaptchaLocator()

    reason = await browser_applier._detect_blocker(CaptchaPage())

    assert reason == "CAPTCHA or anti-bot verification detected."


@pytest.mark.asyncio
async def test_public_url_guard_rejects_private_addresses() -> None:
    assert not await browser_applier._is_public_http_url("http://127.0.0.1/apply")
    assert not await browser_applier._is_public_http_url("file:///C:/resume.pdf")


def test_playwright_settings_default_to_visible_browser_and_auto_submit() -> None:
    config = Settings(_env_file=None)

    assert config.PLAYWRIGHT_HEADLESS is False
    assert config.PLAYWRIGHT_AUTO_SUBMIT is True
    assert config.PLAYWRIGHT_CDP_URL == "http://127.0.0.1:9222"
    assert config.PLAYWRIGHT_PREFER_EXISTING_CHROME is True


class FakePage:
    def __init__(self) -> None:
        self.closed = False
        self.route_calls = 0

    async def goto(self, *_args, **_kwargs) -> None:
        return None

    async def route(self, *_args) -> None:
        self.route_calls += 1

    async def screenshot(self, path: str, **_kwargs) -> None:
        Path(path).write_bytes(b"fake screenshot")

    async def close(self) -> None:
        self.closed = True

    def get_by_role(self, *_args, **_kwargs):
        return FakeSubmitLocator()

    def get_by_text(self, *_args, **_kwargs):
        return FakeConfirmationLocator()


class FakeSubmitLocator:
    @property
    def first(self):
        return self

    async def count(self) -> int:
        return 1

    async def is_enabled(self) -> bool:
        return True

    async def click(self, **_kwargs) -> None:
        return None


class FakeConfirmationLocator:
    @property
    def first(self):
        return self

    async def wait_for(self, **_kwargs) -> None:
        return None


class FakeContext:
    def __init__(self) -> None:
        self.page = FakePage()
        self.closed = False

    async def route(self, *_args) -> None:
        return None

    async def new_page(self) -> FakePage:
        return self.page

    async def close(self) -> None:
        self.closed = True
        self.page.closed = True


class FakeBrowser:
    def __init__(self, *, has_default_context: bool = True) -> None:
        self.context = FakeContext()
        self.contexts = [self.context] if has_default_context else []
        self.closed = False
        self.new_context_calls = 0

    async def new_context(self) -> FakeContext:
        self.new_context_calls += 1
        self.context = FakeContext()
        return self.context

    async def close(self) -> None:
        self.closed = True


class FakeChromium:
    def __init__(
        self,
        browser: FakeBrowser,
        connect_error: Optional[Exception] = None,
    ) -> None:
        self.browser = browser
        self.connect_error = connect_error
        self.launch_options: dict = {}
        self.connect_options: tuple[str, int] | None = None
        self.launch_calls = 0

    async def connect_over_cdp(self, url: str, *, timeout: int) -> FakeBrowser:
        self.connect_options = (url, timeout)
        if self.connect_error:
            raise self.connect_error
        return self.browser

    async def launch(self, **kwargs) -> FakeBrowser:
        self.launch_calls += 1
        self.launch_options = kwargs
        return self.browser


class FakePlaywright:
    def __init__(
        self,
        browser: FakeBrowser,
        connect_error: Optional[Exception] = None,
    ) -> None:
        self.chromium = FakeChromium(browser, connect_error)
        self.stopped = False

    async def start(self) -> "FakePlaywright":
        return self

    async def stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_apply_via_browser_keeps_captcha_session_open(
    tmp_path,
    monkeypatch,
) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")
    screenshot_dir = tmp_path / "generated_resumes"
    monkeypatch.setattr(browser_applier, "GENERATED_RESUMES_DIR", screenshot_dir)
    monkeypatch.setattr(
        browser_applier.settings, "PLAYWRIGHT_PREFER_EXISTING_CHROME", False
    )

    async def public_url(_url: str) -> bool:
        worker_info["loop"] = asyncio.get_running_loop()
        worker_info["thread"] = threading.get_ident()
        return True

    async def captcha(_page) -> str:
        return "CAPTCHA or anti-bot verification detected."

    browser = FakeBrowser()
    playwright = FakePlaywright(browser)
    worker_info: dict[str, object] = {}
    monkeypatch.setattr(browser_applier, "_is_public_http_url", public_url)
    monkeypatch.setattr(browser_applier, "_click_initial_apply", lambda _page: _noop())
    monkeypatch.setattr(browser_applier, "_detect_blocker", captcha)
    monkeypatch.setattr(browser_applier, "async_playwright", lambda: playwright)
    application_id = str(uuid.uuid4())
    application = SimpleNamespace(id=application_id, cover_letter_text="")
    job = SimpleNamespace(
        apply_url="https://careers.example/apply",
        job_url="https://careers.example/job",
    )

    try:
        result = await browser_applier.apply_via_browser(
            job, application, candidate_profile(), str(resume)
        )

        assert result["status"] == "needs_human_input"
        assert result["reason"].startswith("CAPTCHA")
        assert Path(result["screenshot_path"]).is_file()
        assert playwright.chromium.launch_options == {
            "headless": browser_applier.settings.PLAYWRIGHT_HEADLESS,
            "slow_mo": 150,
        }
        assert worker_info["thread"] != threading.get_ident()
        if sys.platform == "win32":
            assert isinstance(
                worker_info["loop"],
                asyncio.ProactorEventLoop,
            )
        assert not browser.context.closed
        assert not browser.closed
        assert not playwright.stopped
    finally:
        await browser_applier.close_human_sessions()


@pytest.mark.asyncio
async def test_cdp_reuses_default_context_and_only_closes_agent_page(
    tmp_path,
    monkeypatch,
) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")
    monkeypatch.setattr(
        browser_applier, "GENERATED_RESUMES_DIR", tmp_path / "generated_resumes"
    )
    monkeypatch.setattr(
        browser_applier.settings, "PLAYWRIGHT_PREFER_EXISTING_CHROME", True
    )
    monkeypatch.setattr(
        browser_applier.settings, "PLAYWRIGHT_CDP_URL", "http://127.0.0.1:9222"
    )
    async def public_url(_url: str) -> bool:
        return True

    browser = FakeBrowser()
    playwright = FakePlaywright(browser)
    monkeypatch.setattr(browser_applier, "_is_public_http_url", public_url)
    monkeypatch.setattr(browser_applier, "_click_initial_apply", lambda _page: _noop())
    monkeypatch.setattr(browser_applier, "_detect_blocker", _captcha)
    monkeypatch.setattr(browser_applier, "async_playwright", lambda: playwright)
    application = SimpleNamespace(
        id=str(uuid.uuid4()),
        cover_letter_text="",
    )
    job = SimpleNamespace(
        apply_url="https://careers.example/apply",
        job_url="https://careers.example/job",
    )

    try:
        result = await browser_applier.apply_via_browser(
            job, application, candidate_profile(), str(resume)
        )

        assert result["status"] == "needs_human_input"
        assert playwright.chromium.connect_options == (
            "http://127.0.0.1:9222",
            3000,
        )
        assert playwright.chromium.launch_calls == 0
        assert browser.new_context_calls == 0
        assert browser.context.page.route_calls == 1
        assert not browser.context.page.closed
        assert not browser.context.closed
        assert not browser.closed
        assert not playwright.stopped
    finally:
        await browser_applier.close_human_sessions()

    assert browser.context.page.closed
    assert not browser.context.closed
    assert not browser.closed
    assert playwright.stopped

@pytest.mark.asyncio
async def test_cdp_connection_failure_falls_back_to_launched_browser(
    tmp_path,
    monkeypatch,
) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")
    monkeypatch.setattr(
        browser_applier, "GENERATED_RESUMES_DIR", tmp_path / "generated_resumes"
    )
    monkeypatch.setattr(
        browser_applier.settings, "PLAYWRIGHT_PREFER_EXISTING_CHROME", True
    )
    monkeypatch.setattr(browser_applier, "_is_public_http_url", _public_url)
    monkeypatch.setattr(browser_applier, "_click_initial_apply", lambda _page: _noop())
    monkeypatch.setattr(browser_applier, "_detect_blocker", _captcha)
    browser = FakeBrowser(has_default_context=False)
    playwright = FakePlaywright(browser, PlaywrightError("CDP unavailable"))
    monkeypatch.setattr(browser_applier, "async_playwright", lambda: playwright)
    application = SimpleNamespace(
        id=str(uuid.uuid4()),
        cover_letter_text="",
    )
    job = SimpleNamespace(
        apply_url="https://careers.example/apply",
        job_url="https://careers.example/job",
    )

    try:
        result = await browser_applier.apply_via_browser(
            job, application, candidate_profile(), str(resume)
        )

        assert result["status"] == "needs_human_input"
        assert playwright.chromium.connect_options == (
            browser_applier.settings.PLAYWRIGHT_CDP_URL,
            3000,
        )
        assert playwright.chromium.launch_calls == 1
        assert browser.new_context_calls == 1
    finally:
        await browser_applier.close_human_sessions()

    assert browser.context.closed
    assert browser.context.page.closed
    assert browser.closed
    assert playwright.stopped


async def _public_url(_url: str) -> bool:
    return True


async def _captcha(_page) -> str:
    return "CAPTCHA or anti-bot verification detected."


async def _noop() -> None:
    return None
