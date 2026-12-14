"""One place for talking to AI providers (M2, Dec 2026).

Everything that calls an AI service goes through this file, so the
provider can be changed in .env without touching the rest of the bot.

Two kinds of AI service are used:
- "chat": rewrites questions and writes answers (default: Groq,
  openai/gpt-oss-20b).
- "stt" (speech to text): turns a spoken question into text
  (default: Groq, whisper-large-v3). Used by voice_service.py.

Providers:
- "groq" (default): Groq's own Python package.
- "openai_compatible": any service that follows the OpenAI API format
  (OpenAI itself, Groq's paid tier, self-hosted Whisper servers, ...).
  Needs a base URL, for example https://api.openai.com/v1

Settings (all optional except the key; .env files from v2 keep working):
    CHAT_PROVIDER, CHAT_API_KEY, CHAT_MODEL, CHAT_BASE_URL
    STT_PROVIDER,  STT_API_KEY,  STT_MODEL,  STT_BASE_URL
If a key or model is not set, the old GROQ_API_KEY / GROQ_MODEL are used.
"""

import json
import logging
import os
import time

import groq
import openai
from pydantic import BaseModel, ValidationError

from backend.metrics import record_ai_call


logger = logging.getLogger(__name__)

PROVIDERS = ("groq", "openai_compatible")

DEFAULT_CHAT_MODEL = "openai/gpt-oss-20b"
DEFAULT_STT_MODEL = "whisper-large-v3"

# Both SDKs are generated from the same template, so their error classes
# have the same names and meaning. Catching both keeps the callers simple.
STATUS_ERRORS = (groq.APIStatusError, openai.APIStatusError)
API_ERRORS = (groq.APIError, openai.APIError)


class GenerationUnavailableError(Exception):
    """The AI service can't be used right now (no key, down, rate limit)."""


class InvalidGeneratedAnswerError(Exception):
    """The AI service answered, but not in the expected format."""


def provider_settings(kind: str) -> dict:
    """Read the provider settings for "chat" or "stt" from the environment."""
    prefix = "CHAT" if kind == "chat" else "STT"
    default_model = (
        os.getenv("GROQ_MODEL", DEFAULT_CHAT_MODEL)
        if kind == "chat"
        else DEFAULT_STT_MODEL
    )

    settings = {
        "provider": (os.getenv(f"{prefix}_PROVIDER") or "groq").strip().lower(),
        "api_key": os.getenv(f"{prefix}_API_KEY") or os.getenv("GROQ_API_KEY"),
        "model": os.getenv(f"{prefix}_MODEL") or default_model,
        "base_url": os.getenv(f"{prefix}_BASE_URL") or None,
    }

    if settings["provider"] not in PROVIDERS:
        raise GenerationUnavailableError(
            f"{prefix}_PROVIDER must be one of: {', '.join(PROVIDERS)}."
        )

    if not settings["api_key"] or not settings["model"]:
        raise GenerationUnavailableError(
            f"The {kind} API key or model is missing. "
            "Set GROQ_API_KEY (or "
            f"{prefix}_API_KEY and {prefix}_MODEL) in .env."
        )

    if settings["provider"] == "openai_compatible" and not settings["base_url"]:
        raise GenerationUnavailableError(
            f"{prefix}_BASE_URL is needed when {prefix}_PROVIDER "
            "is openai_compatible."
        )

    return settings


def provider_label(settings: dict) -> str:
    """Name used in log lines: "Groq" for Groq, else the base URL's host."""
    if settings["provider"] == "groq":
        return "Groq"

    return f"Provider ({settings['base_url']})"


def make_client(settings: dict, timeout: float, max_retries: int = 3):
    """A client for the chosen provider. Both clients are used the same way.

    The SDK retries rate limits (429), server errors and timeouts itself,
    waiting as long as the provider asks.
    """
    options = {
        "api_key": settings["api_key"],
        "timeout": timeout,
        "max_retries": max_retries,
    }

    if settings["base_url"]:
        options["base_url"] = settings["base_url"]

    if settings["provider"] == "groq":
        return groq.Groq(**options)

    return openai.OpenAI(**options)


def call_structured(
    system_prompt: str,
    payload: dict,
    response_model: type[BaseModel],
    schema_name: str,
) -> BaseModel:
    """Ask the chat model for a reply that matches a JSON schema."""
    settings = provider_settings("chat")
    model_name = settings["model"]

    request = {
        "model": model_name,
        "messages": [
            {
                "role": "system",
                "content": system_prompt,
            },
            {
                "role": "user",
                "content": json.dumps(
                    payload,
                    ensure_ascii=False,
                ),
            },
        ],
        "temperature": 0,
        "max_completion_tokens": 4096,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": (
                    response_model.model_json_schema()
                ),
            },
        },
    }

    # gpt-oss models think before answering; low effort is plenty for FAQ
    # lookups and keeps responses fast and inside free-tier token limits.
    if "gpt-oss" in model_name:
        request["reasoning_effort"] = (
            os.getenv("CHAT_REASONING_EFFORT")
            or os.getenv("GROQ_REASONING_EFFORT")
            or "low"
        )

    completion = None
    started = time.perf_counter()

    # A reply that breaks the JSON schema (HTTP 400 json_validate_failed)
    # is retried once here.
    for attempt in range(2):
        try:
            with make_client(settings, timeout=60) as client:
                completion = client.chat.completions.create(**request)
            break

        except STATUS_ERRORS as error:
            body = str(getattr(error, "body", "") or error)[:300]
            # "Groq error" keeps the wording the testing guide searches for.
            logger.warning(
                "%s error: status=%s; schema=%s; attempt=%s; body=%s",
                provider_label(settings),
                error.status_code,
                schema_name,
                attempt + 1,
                body,
            )

            if error.status_code == 400 and "json_validate_failed" in body:
                if attempt == 0:
                    continue
                raise InvalidGeneratedAnswerError(
                    "The model reply did not match the expected format."
                ) from None

            raise GenerationUnavailableError(
                f"Chat request failed (HTTP {error.status_code}). "
                "Check model access, structured-output support "
                "and rate limits."
            ) from None

        except API_ERRORS as error:
            logger.warning(
                "%s unreachable or timed out: %s",
                provider_label(settings),
                error,
            )
            raise GenerationUnavailableError(
                "The chat service could not be reached or the request "
                "timed out."
            ) from None

    # M4 step 2: time and tokens of this call (backend/metrics.py).
    record_ai_call(
        schema_name,
        time.perf_counter() - started,
        getattr(completion, "usage", None),
    )

    if not completion.choices:
        raise InvalidGeneratedAnswerError(
            "The model returned no response choices."
        )

    choice = completion.choices[0]

    if choice.finish_reason != "stop":
        raise InvalidGeneratedAnswerError(
            "The model response was incomplete."
        )

    try:
        return response_model.model_validate_json(
            choice.message.content or ""
        )

    except ValidationError:
        raise InvalidGeneratedAnswerError(
            "The model returned an invalid response structure."
        ) from None
