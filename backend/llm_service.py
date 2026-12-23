"""One place for talking to AI providers (M2, Dec 2026; switchboard M4).

Everything that calls an AI service goes through this file, so every
model can be changed in .env without touching the rest of the bot.

Three AI jobs ("roles"), each with its own settings:
- "chat" (CHAT_*): writes the answers. Default: Groq, GROQ_MODEL.
- "rewrite" (REWRITE_*): turns the latest message into a standalone
  search question. Default: Groq, openai/gpt-oss-20b; any setting that
  is missing is taken from the chat settings. If this model fails, the
  chat model does the rewrite instead.
- "stt" (STT_*, speech to text): turns a spoken question into text.
  Default: Groq, whisper-large-v3. Used by voice_service.py.

Providers:
- "groq" (default): Groq's own Python package.
- "openai_compatible": any service that follows the OpenAI API format
  (OpenAI, Google Gemini, OpenRouter, Claude's test address, a rented GPU
  running vLLM or Ollama, ...). Needs a base URL.
- "fake": a pretend AI for load tests (backend/fake_ai.py, M4 step 5).
  Uses no quota; works only while DEBUG_ROUTES=true.

Settings per role (PREFIX = CHAT, REWRITE or STT):
    PREFIX_PROVIDER, PREFIX_API_KEY, PREFIX_MODEL, PREFIX_BASE_URL
Tuning per text role (CHAT or REWRITE; REWRITE falls back to CHAT):
    PREFIX_TEMPERATURE       0 (default), or "off" to leave it out
    PREFIX_REASONING_EFFORT  e.g. low; "off" to leave it out. Sent to
                             gpt-oss models (default low) and to any model
                             when set.
    PREFIX_OUTPUT_FORMAT     json_schema (default) or json_object
Tuning for voice:
    STT_RESPONSE_FORMAT      verbose_json (default) or json
If a key or model is not set, the old GROQ_API_KEY / GROQ_MODEL are used.

Queue (M4 step 4): every call first waits for its model's turn within the
per-minute limits (backend/ai_queue.py); AIBusyError if the wait would be
too long.

Self-adjusting: if a model rejects one of the optional settings above
(HTTP 400 naming it), the bot leaves that setting out for that model from
then on, logs it once, and retries. So a new model usually works with only
its name, key and address set.
"""

import json
import logging
import os
import re
import time
from urllib.parse import urlparse

import groq
import openai
from pydantic import BaseModel, ValidationError

from backend import ai_queue
from backend.fake_ai import FakeClient
from backend.metrics import (
    queue_seconds,
    record_ai_call,
    record_failed_call,
    stage,
)


logger = logging.getLogger(__name__)

PROVIDERS = ("groq", "openai_compatible", "fake")
ROLE_PREFIX = {"chat": "CHAT", "rewrite": "REWRITE", "stt": "STT"}

DEFAULT_CHAT_MODEL = "openai/gpt-oss-20b"
DEFAULT_STT_MODEL = "whisper-large-v3"
# M4 step 3B: the question-rewrite step runs on a smaller, faster model.
# On Groq each model has its own daily allowance, so the main model's is
# left for answers. Set REWRITE_MODEL=same to use the chat model for both.
DEFAULT_REWRITE_MODEL = "openai/gpt-oss-20b"

# The longest reply an AI call may write, thinking included. Token cut,
# step 4 (Dec 2026): 1,024 on gpt-oss models, so a runaway reply can't use
# up the day's quota. The longest real one in 166 saved answers was 562.
# Other models keep the old limit: some think much longer before they
# answer, and a reply that is cut off can't be used.
MAX_REPLY_TOKENS = 4096
MAX_REPLY_TOKENS_GPT_OSS = 1024

OFF_WORDS = ("off", "none", "no", "false", "default")

# Both SDKs are generated from the same template, so their error classes
# have the same names and meaning. Catching both keeps the callers simple.
STATUS_ERRORS = (groq.APIStatusError, openai.APIStatusError)
API_ERRORS = (groq.APIError, openai.APIError)

# What each model turned out not to accept, learned from its HTTP 400
# replies (see the module notes). Kept until the backend restarts.
_LEARNED: dict[tuple, set[str]] = {}


class GenerationUnavailableError(Exception):
    """The AI service can't be used right now (no key, down, rate limit)."""


class InvalidGeneratedAnswerError(Exception):
    """The AI service answered, but not in the expected format."""


BUSY_MESSAGE = (
    "The KarmaVerse assistant is very busy right now. Please try again in "
    "a minute."
)


class AIBusyError(GenerationUnavailableError):
    """Too many people are asking at once: the wait for the AI would be
    longer than QUEUE_MAX_WAIT_SECONDS (M4 step 4, backend/ai_queue.py)."""

    def __init__(self):
        super().__init__(BUSY_MESSAGE)


# --- Settings ----------------------------------------------------------------

def _env(name: str) -> str | None:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else None


def _check(settings: dict, prefix: str, kind: str) -> dict:
    if settings["provider"] not in PROVIDERS:
        raise GenerationUnavailableError(
            f"{prefix}_PROVIDER must be one of: {', '.join(PROVIDERS)}."
        )

    if settings["provider"] == "fake":
        # The pretend AI is for load tests only, never where users are.
        if (os.getenv("DEBUG_ROUTES") or "").strip().lower() not in (
            "1", "true", "yes", "on",
        ):
            raise GenerationUnavailableError(
                f"{prefix}_PROVIDER=fake works only with DEBUG_ROUTES=true "
                "(load tests)."
            )
        return {**settings, "api_key": settings["api_key"] or "fake",
                "model": settings["model"] or "fake-ai"}

    if not settings["api_key"] or not settings["model"]:
        raise GenerationUnavailableError(
            f"The {kind} API key or model is missing. "
            + (
                "Set REWRITE_API_KEY and REWRITE_MODEL in .env, or remove "
                "the REWRITE_ lines to use the answers model."
                if prefix == "REWRITE"
                else "Set GROQ_API_KEY (or "
                f"{prefix}_API_KEY and {prefix}_MODEL) in .env."
            )
        )

    if settings["provider"] == "openai_compatible" and not settings["base_url"]:
        raise GenerationUnavailableError(
            f"{prefix}_BASE_URL is needed when {prefix}_PROVIDER "
            "is openai_compatible."
        )

    return settings


def provider_settings(kind: str) -> dict:
    """Read the provider settings for "chat" or "stt" from the environment."""
    prefix = "CHAT" if kind == "chat" else "STT"
    default_model = (
        _env("GROQ_MODEL") or DEFAULT_CHAT_MODEL
        if kind == "chat"
        else DEFAULT_STT_MODEL
    )

    settings = {
        "role": kind,
        "provider": (_env(f"{prefix}_PROVIDER") or "groq").lower(),
        "api_key": _env(f"{prefix}_API_KEY") or _env("GROQ_API_KEY"),
        "model": _env(f"{prefix}_MODEL") or default_model,
        "base_url": _env(f"{prefix}_BASE_URL"),
    }

    return _check(settings, prefix, kind)


def rewrite_settings() -> dict | None:
    """Settings for the rewrite step, or None to use the chat settings.

    Missing REWRITE_ lines are taken from the chat settings. On Groq the
    rewrite defaults to the small model; on another provider it uses the
    chat model unless REWRITE_MODEL is set.
    """
    raw_model = os.getenv("REWRITE_MODEL")

    if raw_model is not None and raw_model.strip().lower() in ("", "same", "chat"):
        return None

    chat = provider_settings("chat")
    provider = (_env("REWRITE_PROVIDER") or chat["provider"]).lower()
    same_provider = provider == chat["provider"] and not _env("REWRITE_BASE_URL")

    model = _env("REWRITE_MODEL")

    if not model:
        if provider == "groq":
            model = DEFAULT_REWRITE_MODEL
        elif same_provider:
            model = chat["model"]

    settings = {
        "role": "rewrite",
        "provider": provider,
        "api_key": _env("REWRITE_API_KEY") or (
            chat["api_key"] if same_provider
            else _env("GROQ_API_KEY") if provider == "groq"
            else None
        ),
        "model": model,
        "base_url": _env("REWRITE_BASE_URL") or (
            chat["base_url"] if same_provider else None
        ),
    }

    _check(settings, "REWRITE", "rewrite")

    if all(settings[key] == chat[key]
           for key in ("provider", "api_key", "model", "base_url")):
        return None

    return settings


def role_option(role: str, name: str) -> str | None:
    """A tuning setting such as CHAT_TEMPERATURE. REWRITE_ falls back to
    CHAT_; the reasoning setting also to its older GROQ_ name."""
    value = _env(f"{ROLE_PREFIX[role]}_{name}")

    if value is None and role == "rewrite":
        value = _env(f"CHAT_{name}")

    if value is None and role != "stt" and name == "REASONING_EFFORT":
        value = _env("GROQ_REASONING_EFFORT")

    return value


def rewrite_model() -> str | None:
    """Name of the separate rewrite model, or None (kept for old callers)."""
    try:
        settings = rewrite_settings()
    except GenerationUnavailableError:
        return None

    return settings["model"] if settings else None


def provider_label(settings: dict) -> str:
    """Name used in log lines: "Groq" for Groq, else the base URL's host."""
    if settings["provider"] == "groq":
        return "Groq"

    if settings["provider"] == "fake":
        return "Fake AI"

    return f"Provider ({settings['base_url']})"


def _learned(settings: dict) -> set[str]:
    key = (settings["provider"], settings["base_url"], settings["model"])
    return _LEARNED.setdefault(key, set())


def learn(settings: dict, what: str, rejected: str, setting: str) -> None:
    """Remember that this model does not accept something, and say so once."""
    _learned(settings).add(what)
    logger.warning(
        "%s model %s did not accept %s; adjusted for this model until the "
        "backend restarts (%s in .env skips this check).",
        provider_label(settings),
        settings["model"],
        rejected,
        setting,
    )


def has_learned(settings: dict, what: str) -> bool:
    return what in _learned(settings)


def describe_models() -> dict:
    """Which provider and model each AI job uses right now (no keys)."""

    def public(settings: dict) -> dict:
        info = {
            "provider": settings["provider"],
            "model": settings["model"],
            "address": (
                urlparse(settings["base_url"]).netloc
                if settings["base_url"] else "groq default"
            ),
            "key_set": bool(settings["api_key"]),
        }
        learned = sorted(_learned(settings))
        if learned:
            info["adjusted"] = learned
        return info

    def queue(settings: dict) -> dict:
        limits = ai_queue.limits_for(settings, role_option)
        return {
            "per_minute_limit": (
                ", ".join(
                    f"{int(value):,} {kind}"
                    for kind, value in limits.items() if value
                ) or "no queue"
            ),
        }

    def tuning(role: str) -> dict:
        return {
            "temperature": role_option(role, "TEMPERATURE") or "0",
            "reasoning_effort": role_option(role, "REASONING_EFFORT")
            or "low on gpt-oss models, otherwise not sent",
            "output_format": role_option(role, "OUTPUT_FORMAT") or "json_schema",
        }

    report = {"longest_queue_wait_seconds": ai_queue.max_wait_seconds()}

    try:
        chat = provider_settings("chat")
        report["answers"] = {**public(chat), **tuning("chat"), **queue(chat)}
    except GenerationUnavailableError as error:
        report["answers"] = {"problem": str(error)}

    try:
        rewrite = rewrite_settings()
        report["rewrite"] = (
            {**public(rewrite), **tuning("rewrite"), **queue(rewrite),
             "if_it_fails": "the answers model does the rewrite"}
            if rewrite else "same as answers"
        )
    except GenerationUnavailableError as error:
        report["rewrite"] = {
            "problem": str(error),
            "meanwhile": "the answers model does the rewrite",
        }

    try:
        stt = provider_settings("stt")
        report["voice"] = {
            **public(stt),
            **queue(stt),
            "response_format": role_option("stt", "RESPONSE_FORMAT")
            or "verbose_json",
        }
    except GenerationUnavailableError as error:
        report["voice"] = {"problem": str(error)}

    return report


def models_line() -> str:
    """One short line for the log: which model does each AI job."""

    def short(part) -> str:
        if isinstance(part, str):
            return part
        if "problem" in part:
            return f"PROBLEM: {part['problem']}"
        where = "" if part["provider"] == "groq" else f" at {part['address']}"
        return f"{part['provider']} {part['model']}{where}"

    report = describe_models()
    return "; ".join(
        f"{job}={short(report[job])}" for job in ("answers", "rewrite", "voice")
    )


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

    if settings["provider"] == "fake":
        return FakeClient()

    if settings["base_url"]:
        options["base_url"] = settings["base_url"]

    if settings["provider"] == "groq":
        return groq.Groq(**options)

    return openai.OpenAI(**options)


# --- Text calls --------------------------------------------------------------

def _is_off(value: str | None) -> bool:
    return bool(value) and value.lower() in OFF_WORDS


def _build_request(
    settings: dict,
    system_prompt: str,
    payload: dict,
    response_model: type[BaseModel],
    schema_name: str,
) -> tuple[dict, set[str]]:
    """The request for this model, and which optional parts it contains."""
    role = settings.get("role", "chat")
    model_name = settings["model"]
    schema = response_model.model_json_schema()
    sent = set()

    output_format = (role_option(role, "OUTPUT_FORMAT") or "json_schema").lower()
    if has_learned(settings, "json_object"):
        output_format = "json_object"

    if output_format == "json_object":
        # The schema goes into the instructions instead; the reply is still
        # checked against it below.
        system_prompt = (
            f"{system_prompt}\n\nReply with one JSON object only, no other "
            "text. It must match this JSON schema exactly:\n"
            f"{json.dumps(schema, ensure_ascii=False)}"
        )
        response_format = {"type": "json_object"}
    else:
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema,
            },
        }
        sent.add("json_schema")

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
        "response_format": response_format,
    }

    reply_limit = (
        MAX_REPLY_TOKENS_GPT_OSS if "gpt-oss" in model_name
        else MAX_REPLY_TOKENS
    )
    if has_learned(settings, "max_tokens"):
        request["max_tokens"] = reply_limit
    else:
        request["max_completion_tokens"] = reply_limit
        sent.add("max_completion_tokens")

    temperature = role_option(role, "TEMPERATURE")
    if not _is_off(temperature) and not has_learned(settings, "no_temperature"):
        try:
            request["temperature"] = float(temperature) if temperature else 0
        except ValueError:
            request["temperature"] = 0
        sent.add("temperature")

    # gpt-oss models think before answering; low effort is plenty for FAQ
    # lookups and keeps responses fast and inside free-tier token limits.
    effort = role_option(role, "REASONING_EFFORT")
    if (
        not _is_off(effort)
        and not has_learned(settings, "no_reasoning_effort")
        and (effort or "gpt-oss" in model_name)
    ):
        request["reasoning_effort"] = effort or "low"
        sent.add("reasoning_effort")

    return request, sent


def _adjust_for(settings: dict, body: str, sent: set[str]) -> bool:
    """After an HTTP 400: if it names an optional part this model does not
    accept, remember that and return True (the call is then retried)."""
    prefix = ROLE_PREFIX[settings.get("role", "chat")]
    text = body.lower()

    if "reasoning_effort" in sent and "reasoning_effort" in text:
        learn(settings, "no_reasoning_effort", "reasoning_effort",
              f"{prefix}_REASONING_EFFORT=off")
        return True

    if "temperature" in sent and "temperature" in text:
        learn(settings, "no_temperature", "temperature",
              f"{prefix}_TEMPERATURE=off")
        return True

    if "json_schema" in sent and (
        "json_schema" in text or "response_format" in text
        or "response format" in text or "structured" in text
    ):
        learn(settings, "json_object", "json_schema output",
              f"{prefix}_OUTPUT_FORMAT=json_object")
        return True

    if "max_completion_tokens" in sent and "max_completion_tokens" in text:
        learn(settings, "max_tokens", "max_completion_tokens",
              "nothing")
        return True

    return False


def _json_text(content: str) -> str:
    """The JSON part of a reply (some models wrap it in ``` fences)."""
    text = content.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return fenced.group(1) if fenced else text


def call_structured(
    system_prompt: str,
    payload: dict,
    response_model: type[BaseModel],
    schema_name: str,
    settings: dict | None = None,
    max_retries: int = 3,
) -> BaseModel:
    """Ask the chat model (or the model in `settings`, e.g. the rewrite
    model) for a reply that matches a JSON schema."""
    if settings is None:
        settings = provider_settings("chat")

    model_name = settings["model"]

    # M4 step 4: wait for this model's turn (backend/ai_queue.py). The
    # longest wait counts for the whole question, both AI calls together.
    limits = ai_queue.limits_for(settings, role_option)
    booked = ai_queue.estimate_tokens(
        system_prompt, json.dumps(payload, ensure_ascii=False)
    )
    used = 0

    try:
        with stage("queue"):
            ai_queue.wait_for_turn(
                settings,
                limits,
                booked,
                max(ai_queue.max_wait_seconds() - queue_seconds(), 0.0),
            )
    except ai_queue.QueueFull:
        logger.warning(
            "AI queue full for %s (%s): user told to try again in a minute",
            model_name,
            schema_name,
        )
        raise AIBusyError() from None

    started = time.perf_counter()

    try:
        completion = _create_with_retries(
            settings, system_prompt, payload, response_model, schema_name,
            max_retries,
        )
        used = _counted_tokens(getattr(completion, "usage", None))
    finally:
        # Give back (or add) the difference between the estimate and the
        # tokens the provider really counted; nothing if the call failed.
        ai_queue.settle(settings, limits, booked, used)

    # M4 step 2: time and tokens of this call (backend/metrics.py).
    record_ai_call(
        schema_name,
        time.perf_counter() - started,
        getattr(completion, "usage", None),
        model_name,
    )

    if not completion.choices:
        raise InvalidGeneratedAnswerError(
            "The model returned no response choices."
        )

    choice = completion.choices[0]

    if choice.finish_reason != "stop":
        logger.warning(
            "AI reply cut off: model=%s; schema=%s; finish_reason=%s "
            "(\"length\" means it reached the reply limit)",
            model_name,
            schema_name,
            choice.finish_reason,
        )
        raise InvalidGeneratedAnswerError(
            "The model response was incomplete."
        )

    try:
        return response_model.model_validate_json(
            _json_text(choice.message.content or "")
        )

    except ValidationError:
        raise InvalidGeneratedAnswerError(
            "The model returned an invalid response structure."
        ) from None


def _counted_tokens(usage) -> int:
    """Tokens the provider counts against its per-minute limit: everything
    sent and received, minus what it had cached (as on Groq)."""
    if usage is None:
        return 0

    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", None) if details else None

    return max(
        int(getattr(usage, "prompt_tokens", 0) or 0) - int(cached or 0), 0
    ) + int(getattr(usage, "completion_tokens", 0) or 0)


def _create_with_retries(
    settings: dict,
    system_prompt: str,
    payload: dict,
    response_model: type[BaseModel],
    schema_name: str,
    max_retries: int,
):
    """The call itself, with the retries described below."""
    model_name = settings["model"]
    completion = None
    format_retried = False

    # A reply that breaks the JSON schema (HTTP 400 json_validate_failed)
    # is retried once here; so is each optional setting a model rejects.
    for attempt in range(6):
        request, sent = _build_request(
            settings, system_prompt, payload, response_model, schema_name
        )

        try:
            with make_client(
                settings,
                timeout=60,
                max_retries=max_retries,
            ) as client:
                completion = client.chat.completions.create(**request)
            break

        except STATUS_ERRORS as error:
            full_body = str(getattr(error, "body", "") or error)
            body = full_body[:300]
            record_failed_call(model_name)
            # "Groq error" keeps the wording the testing guide searches for.
            logger.warning(
                "%s error: status=%s; schema=%s; model=%s; attempt=%s; body=%s",
                provider_label(settings),
                error.status_code,
                schema_name,
                model_name,
                attempt + 1,
                body,
            )

            if error.status_code == 400 and "json_validate_failed" in full_body:
                if not format_retried:
                    format_retried = True
                    continue
                raise InvalidGeneratedAnswerError(
                    "The model reply did not match the expected format."
                ) from None

            if error.status_code in (400, 422) and _adjust_for(
                settings, full_body, sent
            ):
                continue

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

    if completion is None:
        raise GenerationUnavailableError(
            "The chat request kept failing; see the log lines above."
        )

    return completion
