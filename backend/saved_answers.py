"""
M3 item 11: reuse answers to questions that were already answered well.

Exact matches only, never "similar meaning":

- Level 1: the first question in a chat, word for word (after tidying
  capitals, spaces and punctuation) the same as one answered before.
  Checked before any Groq call.
- Level 2: the stand-alone English question the bot writes before every
  search (for first questions and follow-ups, in any language) matches one
  answered before. Saves the answer call; the rewrite call still happens.

The guards agreed on 11 Dec 2026:

1. Only answers that passed every check on the first try are saved.
2. Fallbacks and errors are never saved (only "answered" results reach
   save_answer).
3. Level 2 skips item-rate questions (search hint, "not listed by name",
   a per kg / per piece rate in the answer). Level 1 still saves them.
4. Saved answers expire after 24 hours.
5. The key includes the active PDF and a fingerprint of the answer rules
   (the answer code and prompts, the model settings and the navigation
   file), so a new PDF or any rule change means old answers are ignored.
6. clear_saved_answers() (admin route DELETE /saved-answers) hides every
   saved answer at once.
7. Questions with personal-looking details (phone numbers, emails, long
   numbers, links) are never saved or looked up.
8. Every reuse and save is logged and counted per day (admin route
   GET /saved-answers).

Questions are stored only as a hash in the key, never as text. Answers are
always English (M2 decision), so the language needs no key of its own.
"""

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

from backend.limits import store, today


logger = logging.getLogger(__name__)

SAVED_ANSWER_SECONDS = 24 * 60 * 60
STATS_SECONDS = 2 * 24 * 60 * 60
# The clear "generation" outlives every saved answer by far.
GENERATION_SECONDS = 30 * 24 * 60 * 60

# Bump by hand only for a rule change the fingerprint can't see (rare).
RULES_VERSION = "1"

BACKEND = Path(__file__).resolve().parent
FINGERPRINT_FILES = (
    BACKEND / "rag_service.py",
    BACKEND / "keyword_search.py",
    BACKEND / "answer_style.py",
    BACKEND / "saved_answers.py",
    BACKEND.parent / "data" / "navigation_routes.json",
)
# Any change to the AI models or their tuning starts a new generation, so
# no answer written by the old model is reused.
FINGERPRINT_SETTINGS = (
    "GROQ_MODEL",
    "CHAT_MODEL",
    "CHAT_PROVIDER",
    "CHAT_BASE_URL",
    "CHAT_REASONING_EFFORT",
    "CHAT_TEMPERATURE",
    "CHAT_OUTPUT_FORMAT",
    "GROQ_REASONING_EFFORT",
    "RAG_MIN_SCORE",
    "REWRITE_MODEL",
    "REWRITE_PROVIDER",
    "REWRITE_BASE_URL",
    "REWRITE_REASONING_EFFORT",
    "REWRITE_TEMPERATURE",
    "REWRITE_OUTPUT_FORMAT",
)

PERSONAL_DETAILS = re.compile(
    r"[\w.+-]+@[\w-]+\.\w"          # an email address
    r"|(?:\d[\s-]?){6,}"            # a phone number or any long number
    r"|https?://|www\.",            # a link
    re.IGNORECASE,
)

ITEM_RATE_ANSWER = re.compile(
    r"\bper\s+(?:\w+\s+)?(?:kg|kilo|kilogram|piece|item|pair)s?\b"
    r"|\bnot\s+listed\s+by\s+name\b",
    re.IGNORECASE,
)
SEARCH_HINT = re.compile(r"\(search hint", re.IGNORECASE)


def _rules_fingerprint() -> str:
    digest = hashlib.sha256(RULES_VERSION.encode())

    for path in FINGERPRINT_FILES:
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(f"missing:{path.name}".encode())

    for name in FINGERPRINT_SETTINGS:
        digest.update(f"{name}={os.getenv(name, '')}".encode())

    return digest.hexdigest()[:12]


# Worked out once per start. Uvicorn --reload restarts the process when a
# backend file changes, and a .env change needs a container restart.
RULES = _rules_fingerprint()


# Everything except letters, digits, spaces and Hindi script (whose vowel
# signs aren't "letters" to Python) counts as punctuation, including the
# Hindi full stop (।).
NOT_WORD = re.compile(r"[^\w\s\u0900-\u0963\u0966-\u097F]|_")
FANCY_PUNCTUATION = str.maketrans({"\u2019": "'", "\u2018": "'", "\u00a0": " "})


def tidy_question(text: str) -> str:
    """The form questions are compared in: lower case, punctuation and
    extra spaces removed ("How do I redeem coins??" = "how do i redeem
    coins")."""
    text = (text or "").translate(FANCY_PUNCTUATION).replace("'", "")
    return " ".join(NOT_WORD.sub(" ", text).lower().split())


def has_personal_details(*texts: str) -> bool:
    return any(PERSONAL_DETAILS.search(text or "") for text in texts)


def is_item_rate(standalone_question: str, answer: str = "") -> bool:
    return bool(
        SEARCH_HINT.search(standalone_question or "")
        or ITEM_RATE_ANSWER.search(answer or "")
    )


def _generation() -> str:
    return str(store.get("answer_gen") or "0")


def _key(level: int, document_id: str, tidied_question: str) -> str:
    question_hash = hashlib.sha256(tidied_question.encode()).hexdigest()[:32]

    return (
        f"answer:{_generation()}:{RULES}:{document_id}:"
        f"L{level}:{question_hash}"
    )


def _count(name: str) -> None:
    store.add(f"answer_stats:{today()}:{name}", 1, STATS_SECONDS)


def find_saved_answer(
    level: int,
    document_id: str,
    tidied_question: str,
) -> dict | None:
    if not document_id or not tidied_question:
        return None

    # A saved-answer problem must never stop a question being answered.
    try:
        raw = store.get(_key(level, document_id, tidied_question))
        result = json.loads(raw) if raw else None
    except Exception as error:
        logger.warning("Saved answer lookup skipped: %s", error)
        return None

    if not isinstance(result, dict):
        return None

    if result.get("status") != "answered":
        return None

    result["reason"] = f"saved_answer_level_{level}"
    logger.warning(
        "Saved answer reused: level=%s; active_document_id=%s",
        level,
        document_id,
    )
    _count(f"reused_level_{level}")

    return result


def save_answer(
    level: int,
    document_id: str,
    tidied_question: str,
    result: dict,
) -> None:
    if (
        not document_id
        or not tidied_question
        or result.get("status") != "answered"
    ):
        return

    try:
        store.set(
            _key(level, document_id, tidied_question),
            json.dumps(result, ensure_ascii=False),
            SAVED_ANSWER_SECONDS,
        )
        _count(f"saved_level_{level}")
    except Exception as error:
        logger.warning("Answer not saved: %s", error)


def clear_saved_answers() -> None:
    """Every saved answer stops matching at once (they still expire by
    themselves within 24 hours)."""
    store.set("answer_gen", str(time.time_ns()), GENERATION_SECONDS)
    logger.warning("Saved answers cleared by admin")


def saved_answer_stats() -> dict:
    day = today()
    names = (
        "saved_level_1",
        "saved_level_2",
        "reused_level_1",
        "reused_level_2",
        # Sent from the FAQ without the AI (backend/ready_answers.py).
        "ready_answer",
        "menu_tap",
    )

    return {
        "date": day,
        **{
            name: int(float(store.get(f"answer_stats:{day}:{name}") or 0))
            for name in names
        },
    }
