import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Type, TypeVar

from pydantic import BaseModel

from app.core.config import settings

T = TypeVar("T", bound=BaseModel)
StructuredGenerator = Callable[[str, str, Type[T], float | None], Awaitable[T]]

_MIN_REQUEST_INTERVAL_SECONDS = 4.0
_MAX_ATTEMPTS = 3
_REQUEST_TIMEOUT_SECONDS = 90.0
_rate_limit_lock = asyncio.Lock()
_last_request_at: float | None = None


def _describe_exception(error: BaseException | None) -> str:
    if error is None:
        return "not attempted"
    descriptions: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        descriptions.append(f"{type(current).__name__}: {current}")
        current = current.__cause__
    return " | caused by: ".join(descriptions)


def _strip_unsupported_schema_keys(node: Any) -> None:
    if isinstance(node, dict):
        node.pop("additionalProperties", None)
        for value in node.values():
            _strip_unsupported_schema_keys(value)
    elif isinstance(node, list):
        for value in node:
            _strip_unsupported_schema_keys(value)


def _gemini_response_schema(response_model: Type[BaseModel]) -> dict[str, Any]:
    schema = response_model.model_json_schema()
    _strip_unsupported_schema_keys(schema)
    return schema


async def _wait_for_rate_limit() -> None:
    global _last_request_at
    async with _rate_limit_lock:
        now = time.monotonic()
        if _last_request_at is not None:
            delay = _MIN_REQUEST_INTERVAL_SECONDS - (now - _last_request_at)
            if delay > 0:
                await asyncio.sleep(delay)
        _last_request_at = time.monotonic()


async def _exponential_backoff(attempt: int) -> None:
    await asyncio.sleep(2**attempt)


async def _generate_with_gemini(
    prompt: str,
    system_instruction: str,
    response_model: Type[T],
    temperature: float | None = None,
) -> T:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    response = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=_gemini_response_schema(response_model),
                temperature=temperature,
            ),
        ),
        timeout=_REQUEST_TIMEOUT_SECONDS,
    )
    if not response.text:
        raise ValueError("Gemini returned an empty structured response")
    return response_model.model_validate_json(response.text)


async def _generate_with_openrouter(
    prompt: str,
    system_instruction: str,
    response_model: Type[T],
    temperature: float | None = None,
) -> T:
    from openai import AsyncOpenAI

    async with AsyncOpenAI(
        api_key=settings.OPENROUTER_API_KEY,
        base_url="https://openrouter.ai/api/v1",
        timeout=_REQUEST_TIMEOUT_SECONDS,
    ) as client:
        completion_options = {}
        if temperature is not None:
            completion_options["temperature"] = temperature
        response = await client.chat.completions.create(
            model=settings.OPENROUTER_MODEL,
            messages=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            **completion_options,
        )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("OpenRouter returned an empty structured response")
    return response_model.model_validate(json.loads(content))


async def _retry_provider(
    provider_name: str,
    generate: StructuredGenerator[T],
    prompt: str,
    system_instruction: str,
    response_model: Type[T],
    temperature: float | None,
) -> T:
    last_error: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        await _wait_for_rate_limit()
        try:
            return await generate(
                prompt, system_instruction, response_model, temperature
            )
        except Exception as exc:
            last_error = exc
            if attempt < _MAX_ATTEMPTS - 1:
                await _exponential_backoff(attempt)
    raise RuntimeError(
        f"{provider_name} failed after {_MAX_ATTEMPTS} attempts: "
        f"{_describe_exception(last_error)}"
    ) from last_error


async def generate_structured(
    prompt: str,
    system_instruction: str,
    response_model: Type[T],
    temperature: float | None = None,
) -> T:
    """Generate and validate structured output, falling back from Gemini."""
    gemini_error: Exception | None = None
    if settings.GEMINI_API_KEY:
        try:
            return await _retry_provider(
                "Gemini",
                _generate_with_gemini,
                prompt,
                system_instruction,
                response_model,
                temperature,
            )
        except Exception as exc:
            gemini_error = exc

    if not settings.OPENROUTER_API_KEY:
        if gemini_error is not None:
            raise RuntimeError(
                "Gemini failed and OpenRouter is not configured. "
                f"Gemini: {_describe_exception(gemini_error)}"
            ) from gemini_error
        raise RuntimeError("Neither Gemini nor OpenRouter is configured")

    try:
        return await _retry_provider(
            "OpenRouter",
            _generate_with_openrouter,
            prompt,
            system_instruction,
            response_model,
            temperature,
        )
    except Exception as openrouter_error:
        if gemini_error is not None:
            raise RuntimeError(
                "Both Gemini and OpenRouter structured generation failed. "
                f"Gemini: {_describe_exception(gemini_error)}. "
                f"OpenRouter: {_describe_exception(openrouter_error)}"
            ) from openrouter_error
        raise RuntimeError(
            "OpenRouter structured generation failed. "
            f"OpenRouter: {_describe_exception(openrouter_error)}"
        ) from openrouter_error
