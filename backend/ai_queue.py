"""M4 step 4: a fair queue in front of every AI call.

Why: an AI provider lets only so many requests and tokens through per
minute for each model (Groq's free tier: 10 requests and 8,000 tokens a
minute per model). Without a queue, when many people ask at once every
call goes out together, the provider refuses most of them, and the
retries waste quota and make everyone wait longer, in no order.

How it works: each model has two "buckets", one for requests and one for
tokens, that refill evenly over a minute. Before each AI call the bot books
the call's place in both, in one step, in the shared store (Redis), so
every copy of the bot shares one line:
- room now: the call goes out at once (the normal case);
- no room: the call waits its turn, first come first served;
- the wait would be longer than QUEUE_MAX_WAIT_SECONDS (default 30,
  counted per question): nothing is booked and the user at once gets
  "The KarmaVerse assistant is very busy right now..." (AIBusyError).

Tokens are not known before a call, so a call books an estimate (the
prompt's length plus a typical reply) and the difference is given back
or added once the provider reports the real use. Tokens the provider had
cached don't count, as on Groq.

Limits are read from .env per AI job, so a paid plan or another provider
only needs new numbers:
    CHAT_REQUESTS_PER_MINUTE, CHAT_TOKENS_PER_MINUTE      (answers)
    REWRITE_REQUESTS_PER_MINUTE, REWRITE_TOKENS_PER_MINUTE (default: CHAT_)
    STT_REQUESTS_PER_MINUTE                                (voice)
Defaults: Groq's free limits for Groq models; no queue for other
providers until numbers are set. 0 (or off) switches a bucket off.
"""

import logging
import os
import time

from backend.limits import store


logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60.0
# A typical reply (gpt-oss "thinking" included), booked before the call and
# corrected afterwards. Measured 15 Dec 2026: 60-330 tokens.
ESTIMATED_REPLY_TOKENS = 400
# About 4 characters per token for English JSON text (an estimate only).
CHARACTERS_PER_TOKEN = 4

GROQ_FREE_LIMITS = {
    "requests": 10,
    "tokens": 8000,
}


class QueueFull(Exception):
    """The wait for this model would be longer than allowed."""


def max_wait_seconds() -> float:
    try:
        return max(float(os.getenv("QUEUE_MAX_WAIT_SECONDS", "30")), 0.0)
    except ValueError:
        return 30.0


def limits_for(settings: dict, option) -> dict:
    """Requests and tokens per minute for this AI job's model (0 = no limit).

    `option` is llm_service.role_option, passed in to avoid a circular
    import.
    """
    role = settings.get("role", "chat")
    found = {}

    for kind, name in (("requests", "REQUESTS_PER_MINUTE"),
                       ("tokens", "TOKENS_PER_MINUTE")):
        if role == "stt" and kind == "tokens":
            found[kind] = 0
            continue

        value = option(role, name)

        if value is None:
            found[kind] = (
                GROQ_FREE_LIMITS[kind] if settings["provider"] == "groq" else 0
            )
            continue

        if value.lower() in ("off", "none", "no", "false"):
            found[kind] = 0
            continue

        try:
            found[kind] = max(float(value), 0.0)
        except ValueError:
            logger.warning("%s is not a number; queue off for it", name)
            found[kind] = 0

    return found


def bucket_key(settings: dict, kind: str) -> str:
    # One line per model, shared by every AI job that uses that model.
    return (
        f"queue:{kind}:{settings['provider']}:"
        f"{settings['base_url'] or '-'}:{settings['model']}"
    )


def estimate_tokens(*texts: str) -> int:
    characters = sum(len(text) for text in texts)
    return characters // CHARACTERS_PER_TOKEN + ESTIMATED_REPLY_TOKENS


def wait_for_turn(settings: dict, limits: dict, tokens: int,
                  max_wait: float) -> float:
    """Book this call's place and wait for it. Returns the seconds waited.
    Raises QueueFull (nothing booked) if the wait would exceed max_wait."""
    keys, costs = [], []

    if limits["requests"]:
        keys.append(bucket_key(settings, "requests"))
        costs.append((WINDOW_SECONDS / limits["requests"], WINDOW_SECONDS))

    if limits["tokens"] and tokens:
        # A call bigger than a whole minute's allowance still gets through,
        # alone, once the bucket is empty.
        cost = min(tokens * WINDOW_SECONDS / limits["tokens"], WINDOW_SECONDS)
        keys.append(bucket_key(settings, "tokens"))
        costs.append((cost, WINDOW_SECONDS))

    if not keys:
        return 0.0

    wait = store.reserve(keys, costs, max_wait)

    if wait < 0:
        raise QueueFull()

    if wait > 0:
        time.sleep(wait)

    return wait


def settle(settings: dict, limits: dict, booked: int, used: int) -> None:
    """After a call: give back (or add) the difference between the booked
    estimate and the tokens the provider really counted."""
    if not limits["tokens"] or booked == used:
        return

    store.shift(
        bucket_key(settings, "tokens"),
        (used - booked) * WINDOW_SECONDS / limits["tokens"],
    )
