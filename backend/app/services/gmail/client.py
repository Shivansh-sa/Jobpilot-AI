import time
from typing import Any, Optional

import httpx

from app.core.config import settings


class GmailError(RuntimeError):
    pass


class GmailClient:
    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        refresh_token: Optional[str] = None,
        token_uri: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
    ) -> None:
        self.client_id = (
            client_id if client_id is not None else settings.GMAIL_CLIENT_ID
        )
        self.client_secret = (
            client_secret
            if client_secret is not None
            else settings.GMAIL_CLIENT_SECRET
        )
        self.refresh_token = (
            refresh_token
            if refresh_token is not None
            else settings.GMAIL_REFRESH_TOKEN
        )
        self.token_uri = token_uri or settings.GMAIL_TOKEN_URI
        self._client = client
        self._timeout = (
            timeout
            if timeout is not None
            else settings.DISCOVERY_HTTP_TIMEOUT_SECONDS
        )
        self._base_url = "https://gmail.googleapis.com/gmail/v1/users/me"
        self._access_token: Optional[str] = None
        self._access_token_expires_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token)

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self._client is not None:
            response = await self._client.request(method, url, **kwargs)
        else:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(method, url, **kwargs)
        response.raise_for_status()
        return response

    async def _get_access_token(self) -> str:
        now = time.time()
        if (
            self._access_token
            and now < self._access_token_expires_at - 30
        ):
            return self._access_token
        if not self.is_configured:
            raise GmailError("Gmail OAuth2 credentials are not configured")

        response = await self._request(
            "POST",
            self.token_uri,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        payload = response.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise GmailError("Gmail token response did not include access_token")
        self._access_token = access_token
        self._access_token_expires_at = now + float(payload.get("expires_in", 3600))
        return access_token

    async def _authorized_request(
        self, method: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        access_token = await self._get_access_token()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = f"Bearer {access_token}"
        return await self._request(
            method, f"{self._base_url}{path}", headers=headers, **kwargs
        )

    async def list_unread_alert_message_ids(
        self,
        query: Optional[str] = None,
        max_results: int = 50,
    ) -> list[str]:
        response = await self._authorized_request(
            "GET",
            "/messages",
            params={
                "q": query or settings.GMAIL_QUERY,
                "maxResults": max_results,
            },
        )
        messages = response.json().get("messages", [])
        return [
            message["id"]
            for message in messages
            if isinstance(message, dict) and message.get("id")
        ]

    async def get_message(self, message_id: str) -> dict:
        response = await self._authorized_request(
            "GET",
            f"/messages/{message_id}",
            params={"format": "full"},
        )
        return response.json()

    async def fetch_unread_alert_messages(
        self,
        query: Optional[str] = None,
        max_results: int = 50,
    ) -> list[dict]:
        message_ids = await self.list_unread_alert_message_ids(
            query=query, max_results=max_results
        )
        return [await self.get_message(message_id) for message_id in message_ids]

    async def mark_as_read(self, message_id: str) -> None:
        await self._authorized_request(
            "POST",
            f"/messages/{message_id}/modify",
            json={"removeLabelIds": ["UNREAD"]},
        )
