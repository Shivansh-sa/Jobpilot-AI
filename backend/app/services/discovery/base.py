from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import ClassVar, Optional

import httpx
from pydantic import BaseModel

from app.core.config import settings


class NormalizedJob(BaseModel):
    source: str
    external_id: Optional[str] = None
    company_name: str
    job_title: str
    job_url: str
    apply_url: Optional[str] = None
    location_raw: Optional[str] = None
    is_remote: bool = False
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_currency: Optional[str] = None
    experience_min_years: Optional[float] = None
    description_raw: Optional[str] = None
    description_clean: Optional[str] = None
    applicant_count: Optional[int] = None
    applicant_count_is_estimate: bool = False
    posted_at: Optional[datetime] = None
    fingerprint: Optional[str] = None


class JobSourceAdapter(ABC):
    source: ClassVar[str] = "unknown"

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
        user_agent: Optional[str] = None,
    ) -> None:
        self._client = client
        self._timeout = (
            timeout
            if timeout is not None
            else settings.DISCOVERY_HTTP_TIMEOUT_SECONDS
        )
        self._user_agent = user_agent or settings.DISCOVERY_USER_AGENT

    @asynccontextmanager
    async def _client_context(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._client is not None:
            yield self._client
            return
        async with httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            headers={"User-Agent": self._user_agent},
        ) as client:
            yield client

    @abstractmethod
    async def fetch_jobs(self) -> list[NormalizedJob]:
        raise NotImplementedError
