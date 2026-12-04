import asyncio
import json
import re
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
_GEMINI_FALLBACK_MODELS = ("gemini-2.5-flash", "gemini-2.0-flash")
_OPENROUTER_FALLBACK_MODELS = (
    "meta-llama/llama-3.3-70b-instruct:free",
    "google/gemma-3-27b-it:free",
)
_rate_limit_lock = asyncio.Lock()
_last_request_at: float | None = None


def _exception_chain(error: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _describe_exception(error: BaseException | None) -> str:
    if error is None:
        return "not attempted"
    descriptions = [
        f"{type(current).__name__}: {current}"
        for current in _exception_chain(error)
    ]
    return " | caused by: ".join(descriptions)


def _exception_status(error: BaseException) -> int | None:
    for current in _exception_chain(error):
        for attribute in ("status_code", "code"):
            value = getattr(current, attribute, None)
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
    return None


def _is_gemini_quota_error(error: Exception) -> bool:
    for current in _exception_chain(error):
        if _exception_status(current) == 429:
            return True
        if "RESOURCE_EXHAUSTED" in str(current).upper():
            return True
    return False


def _is_openrouter_fallback_error(error: Exception) -> bool:
    for current in _exception_chain(error):
        if _exception_status(current) in {404, 429}:
            return True
        if re.search(r"\b(?:404|429)\b", str(current)):
            return True
    return False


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
    model: str | None = None,
) -> T:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    response = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=model or settings.GEMINI_MODEL,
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
    model: str | None = None,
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
            model=model or settings.OPENROUTER_MODEL,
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
    should_retry: Callable[[Exception], bool] | None = None,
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
            if (
                attempt >= _MAX_ATTEMPTS - 1
                or (should_retry is not None and not should_retry(exc))
            ):
                break
            await _exponential_backoff(attempt)
    raise RuntimeError(
        f"{provider_name} failed after {attempt + 1} attempts: "
        f"{_describe_exception(last_error)}"
    ) from last_error


def _gemini_generator(model: str) -> StructuredGenerator[T]:
    async def generate(
        prompt: str,
        system_instruction: str,
        response_model: Type[T],
        temperature: float | None,
    ) -> T:
        return await _generate_with_gemini(
            prompt,
            system_instruction,
            response_model,
            temperature,
            model,
        )

    return generate


def _openrouter_generator(model: str) -> StructuredGenerator[T]:
    async def generate(
        prompt: str,
        system_instruction: str,
        response_model: Type[T],
        temperature: float | None,
    ) -> T:
        return await _generate_with_openrouter(
            prompt,
            system_instruction,
            response_model,
            temperature,
            model,
        )

    return generate


async def generate_structured(
    prompt: str,
    system_instruction: str,
    response_model: Type[T],
    temperature: float | None = None,
) -> T:
    """Generate and validate structured output, falling back from Gemini."""
    gemini_errors: list[tuple[str, Exception]] = []
    if settings.GEMINI_API_KEY:
        try:
            return await _retry_provider(
                f"Gemini ({settings.GEMINI_MODEL})",
                _gemini_generator(settings.GEMINI_MODEL),
                prompt,
                system_instruction,
                response_model,
                temperature,
                should_retry=lambda error: not _is_gemini_quota_error(error),
            )
        except Exception as exc:
            gemini_errors.append((settings.GEMINI_MODEL, exc))

        if _is_gemini_quota_error(gemini_errors[0][1]):
            attempted_models = {settings.GEMINI_MODEL}
            for model in _GEMINI_FALLBACK_MODELS:
                if model in attempted_models:
                    continue
                attempted_models.add(model)
                try:
                    return await _retry_provider(
                        f"Gemini ({model})",
                        _gemini_generator(model),
                        prompt,
                        system_instruction,
                        response_model,
                        temperature,
                        should_retry=lambda error: not _is_gemini_quota_error(error),
                    )
                except Exception as exc:
                    gemini_errors.append((model, exc))

    if not settings.OPENROUTER_API_KEY:
        if gemini_errors:
            failures = "; ".join(
                f"{model}: {_describe_exception(error)}"
                for model, error in gemini_errors
            )
            raise RuntimeError(
                "Gemini models failed and OpenRouter is not configured. "
                f"Gemini: {failures}"
            ) from gemini_errors[-1][1]
        raise RuntimeError("Neither Gemini nor OpenRouter is configured")

    openrouter_models = list(
        dict.fromkeys(
            model.strip()
            for model in (
                settings.OPENROUTER_MODEL,
                *_OPENROUTER_FALLBACK_MODELS,
            )
            if model.strip()
        )
    )
    openrouter_errors: list[tuple[str, Exception]] = []
    for model in openrouter_models:
        try:
            return await _retry_provider(
                f"OpenRouter ({model})",
                _openrouter_generator(model),
                prompt,
                system_instruction,
                response_model,
                temperature,
                should_retry=lambda error: not _is_openrouter_fallback_error(error),
            )
        except Exception as exc:
            openrouter_errors.append((model, exc))
            if not _is_openrouter_fallback_error(exc):
                break

    openrouter_failures = "; ".join(
        f"{model}: {_describe_exception(error)}"
        for model, error in openrouter_errors
    )
    if gemini_errors:
        gemini_failures = "; ".join(
            f"{model}: {_describe_exception(error)}"
            for model, error in gemini_errors
        )
        raise RuntimeError(
            "Gemini and OpenRouter structured generation failed. "
            f"Gemini: {gemini_failures}. "
            f"OpenRouter: {openrouter_failures}"
        ) from openrouter_errors[-1][1]
    raise RuntimeError(
        f"OpenRouter structured generation failed. OpenRouter: {openrouter_failures}"
    ) from openrouter_errors[-1][1]
