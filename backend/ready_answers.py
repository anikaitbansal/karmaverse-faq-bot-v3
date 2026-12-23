"""Ready answers without the AI (token cut, step 7, Dec 2026).

The FAQ PDF has one question per page, with its answer and "Other ways
people ask this". When the first question of a chat clearly matches one of
them, its answer is sent as it is written in the PDF: no Groq call, no
tokens. Everything else goes to the AI as before.

A typed question must pass every check, otherwise the AI answers:

1. It is safe: one short question, without a word that turns the meaning
   around or tells of a problem ("not", "nahi", "why", "failed").
2. Its best match by meaning is strong (MIN_SCORE).
3. That match is clearly ahead of the next FAQ page (MIN_GAP).
4. Every important word in it is also on that page.

A question written word for word as in the PDF skips checks 1 to 4.

data/ready_answers.json lists the questions that always go to the AI (item
prices, which depend on the item), those that get a ready answer only when
tapped in the menu (the user is usually describing their own problem), and
the page buttons of answers where the usual choice of buttons doesn't fit.
It also holds the tap menu shown at the start of a chat (GET /menu). A tap
names its FAQ question, so it needs no matching (POST /menu/answer).

The answers are read from the active PDF, so a new PDF updates them. The
search model's vectors of the wordings (about 460 short texts) are kept in
memory and made in the background; until they are ready the AI answers.
"""

import json
import logging
import re
import threading
from pathlib import Path

import numpy as np

from backend.document_service import get_active_document_id
from backend.embedding_service import embed_texts
from backend.keyword_search import _read_chunks, words_in
from backend.limits import store, today
from backend.saved_answers import STATS_SECONDS, tidy_question


logger = logging.getLogger(__name__)

SETTINGS_FILE = (
    Path(__file__).resolve().parent.parent / "data" / "ready_answers.json"
)

# Set with tests/check_ready_answers.py. Above 1 means that only questions
# written word for word as in the PDF get a ready answer.
MIN_SCORE = 0.90
MIN_GAP = 0.04
MAX_WORDS = 14

READY = "ready"
TAP_ONLY = "tap_only"
ALWAYS_AI = "always_ai"

OTHER_WAYS = re.compile(r"\n?Other ways people ask this:", re.IGNORECASE)
PAGE_HEADER = re.compile(r"^KarmaVerse FAQ\s*\nPage \d+\s*\n")

# Check 1. English ("don't" is compared as "dont"), then Hinglish.
TROUBLE_WORDS = re.compile(
    r"\b(?:not|no|never|cannot|without|except|instead|why|fail\w*|"
    r"(?:do|does|did|is|are|was|were|has|have|had|would|could|should|ca|wo)nt|"
    r"error|wrong|issue|problem|missing|stuck|still|yet|late|delay\w*|"
    r"lost|stop\w*|broken|reject\w*|refus\w*|declin\w*|complain\w*|"
    # "How do I spend them?": only the AI can ask or work out what is meant.
    r"it|its|them|these|those|"
    # "Where is my agent from?" is not "where is my agent?".
    r"from$|"
    # Something that already happened to the user, not a how-to question.
    r"cancell?ed|suspended|blocked|hacked|deducted|removed|reversed|"
    r"nahi|nahin|nhi|nai|mat|bina|kyu|kyun|kyon|galat)\b",
    re.IGNORECASE,
)

# Check 4: words that say nothing about what is asked.
FILLER_WORDS = frozenset(
    "please pls plz tell me want need know there any some about which where "
    "who would could should was were by so we just also hi hello hey sir "
    "karmaverse karma find turn exactly actually really mujhe batao bata kya hai hain "
    "kaise ka ke ki ko kar karu karna mera mere meri main mein apne let us "
    "our they them their one way ways mean means process see did till "
    "needed".split()
)

# Check 4: words users say for a word the FAQ uses.
SAME_MEANING = {
    "cost": "charges",
    "price": "charges",
    "fee": "charges",
    "fees": "charges",
    "collection": "pickup",
    "collections": "pickup",
}

SUPPORT_MENTIONED = re.compile(
    r"\b(?:contact(?:ing)?|through)\s+Help & support", re.IGNORECASE
)
# "Seedling (Bronze), day 1-2: 100 coins = ₹1"
TABLE_LINE = re.compile(r"^[A-Z]\w+ \(\w+\), .+: .+=.+$")


def important_words(text: str) -> set[str]:
    kept = " ".join(
        SAME_MEANING.get(word, word)
        for word in tidy_question(text).split()
        if word not in FILLER_WORDS
    )
    # "schedule" and "scheduled", "time" and "timing" count as one word.
    return {
        word[:-1] if len(word) > 3 and word.endswith("e") else word
        for word in words_in(kept)
    }


def tidy_answer(lines: list[str]) -> str:
    """The PDF's wrapped lines joined into sentences; tier tables and
    numbered steps stay on their own lines."""
    text = ""

    for line in (line.strip() for line in lines):
        if not line:
            continue

        if TABLE_LINE.match(line):
            text += f"\n- {line}"
        elif text.rsplit("\n", 1)[-1].startswith("- "):
            text += f"\n\n{line}"
        elif re.search(r"[A-Za-z]-$", text):
            text += line
        else:
            text += f" {line}"

    text = re.sub(r" (?=(?:\d\) |Step \d: ))", "\n", text.strip())
    return re.sub(r"[ \t]+", " ", text)


def read_entry(page_number: int, text: str) -> dict | None:
    """One FAQ page as {page, question, wordings, answer}, or None for a
    page that isn't laid out as a question (the cover)."""
    text = text.replace("\r", "").strip()
    header = PAGE_HEADER.match(text)
    parts = OTHER_WAYS.split(text, maxsplit=1)

    if not header or len(parts) != 2:
        return None

    # Section name, then the question (up to 3 lines), then the answer.
    lines = parts[0][header.end():].split("\n")[1:]
    question = ""

    for number, line in enumerate(lines[:3], start=1):
        question = f"{question} {line.strip()}".strip()

        if question.endswith(("?", ".")):
            break
    else:
        return None

    answer = tidy_answer(lines[number:])

    if not answer:
        return None

    wordings = [
        re.sub(r"\s+", " ", wording).strip(" .")
        for wording in parts[1].split(";")
    ]

    return {
        "page": page_number,
        "question": question,
        "wordings": [wording for wording in wordings if wording],
        "answer": answer,
    }


def read_entries(chunks: list[dict]) -> list[dict]:
    """The FAQ pages of a PDF, put together from its search passages."""
    pages = {}

    for chunk in sorted(
        chunks, key=lambda item: (item["page_number"], item["start_character"])
    ):
        text, end = pages.get(chunk["page_number"], ("", 0))
        pages[chunk["page_number"]] = (
            text + chunk["text"][max(end - chunk["start_character"], 0):],
            chunk["end_character"],
        )

    entries = [read_entry(page, text) for page, (text, _) in pages.items()]
    entries = [entry for entry in entries if entry]

    try:
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        kinds = {
            tidy_question(question): kind
            for kind in (TAP_ONLY, ALWAYS_AI)
            for question in settings[kind]
        }
        buttons = {
            tidy_question(question): list(route_ids)
            for question, route_ids in settings["buttons"].items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        # Without the list, item prices could get a ready answer.
        logger.warning("Ready answers are off: %s: %s", SETTINGS_FILE.name, error)
        return []

    for entry in entries:
        tidied = tidy_question(entry["question"])
        entry["kind"] = kinds.pop(tidied, READY)
        # None: the usual choice of buttons.
        entry["buttons"] = buttons.pop(tidied, None)
        entry["words"] = important_words(
            " ".join([entry["question"], *entry["wordings"], entry["answer"]])
        )

    if kinds or buttons:
        logger.warning(
            "ready_answers.json names questions that are not in the PDF: %s",
            sorted({**kinds, **buttons}),
        )

    return entries


class ReadyAnswers:
    """The questions of one PDF and the search model's vectors of them."""

    def __init__(self, entries: list[dict]):
        self.entries = entries
        self.exact = {}
        self.texts = []
        self.owners = []

        for number, entry in enumerate(entries):
            for text in (entry["question"], *entry["wordings"]):
                tidied = tidy_question(text)
                # The same words on two pages: not clear which one is meant.
                self.exact[tidied] = (
                    None if self.exact.get(tidied, number) != number else number
                )
                self.texts.append(text)
                self.owners.append(number)

        self.vectors = unit(embed_texts(self.texts))

    def scores(self, question: str) -> list[tuple[float, dict]]:
        """How close each FAQ page is in meaning, best first."""
        best = {}

        for owner, score in zip(
            self.owners, self.vectors @ unit(embed_texts([question]))[0]
        ):
            best[owner] = max(float(score), best.get(owner, -1.0))

        return sorted(
            ((score, self.entries[owner]) for owner, score in best.items()),
            key=lambda item: -item[0],
        )

    def match(self, question: str) -> tuple[dict | None, str]:
        """The page whose answer can be sent, or None, and why."""
        number = self.exact.get(tidy_question(question), -1)

        if number is None:
            return None, "same_words_on_two_pages"

        if number >= 0:
            entry = self.entries[number]
            return (
                (entry, "word_for_word")
                if entry["kind"] == READY
                else (None, entry["kind"])
            )

        reason = unsafe(question)

        if reason:
            return None, reason

        return decide(question, self.scores(question))


def unit(vectors: list[list[float]]) -> np.ndarray:
    """Vectors of length 1, so multiplying two gives their closeness."""
    rows = np.asarray(vectors, dtype=np.float32)
    return rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-9)


def unsafe(question: str) -> str | None:
    """Check 1."""
    if len(tidy_question(question).split()) > MAX_WORDS:
        return "long_question"

    if len([part for part in re.split(r"[?\n]+", question) if part.strip()]) > 1:
        return "several_questions"

    if TROUBLE_WORDS.search(tidy_question(question)):
        return "trouble_word"

    if not important_words(question):
        return "no_important_words"

    return None


def decide(
    question: str,
    scores: list[tuple[float, dict]],
    min_score: float | None = None,
    min_gap: float | None = None,
) -> tuple[dict | None, str]:
    """Checks 2 to 4."""
    if not scores:
        return None, "no_match"

    score, entry = scores[0]
    next_score = scores[1][0] if len(scores) > 1 else 0.0

    if score < (MIN_SCORE if min_score is None else min_score):
        return None, "weak_match"

    if score - next_score < (MIN_GAP if min_gap is None else min_gap):
        return None, "two_close_matches"

    if entry["kind"] != READY:
        return None, entry["kind"]

    if important_words(question) - entry["words"]:
        return None, "word_not_on_page"

    return entry, "matched"


_entries: tuple[str, list[dict]] | None = None
_ready: tuple[str, ReadyAnswers] | None = None
_building: str | None = None
_lock = threading.Lock()


def entries_of(document_id: str) -> list[dict]:
    """The FAQ questions and answers of a PDF, read once and then kept."""
    global _entries

    kept = _entries

    if kept is None or kept[0] != document_id:
        kept = (document_id, read_entries(_read_chunks(document_id)))

        # An empty list may be a passing problem, so it is read again.
        if kept[1]:
            _entries = kept

    return kept[1]


def menu_for(document_id: str) -> list[dict]:
    """The tap menu, without questions the PDF doesn't have (any more)."""
    in_pdf = {
        tidy_question(entry["question"])
        for entry in entries_of(document_id)
        if entry["kind"] != ALWAYS_AI
    }

    def usable(items: list[dict]) -> list[dict]:
        kept = []

        for item in items:
            if "items" in item:
                item = {**item, "items": usable(item["items"])}

                if not item["items"]:
                    continue
            # An item with a "prompt" asks the user to type, for the AI.
            elif (
                "prompt" not in item
                and tidy_question(item["question"]) not in in_pdf
            ):
                logger.warning(
                    "Menu question is not in the PDF: %s", item["question"]
                )
                continue

            kept.append(item)

        return kept

    if not in_pdf:
        return []

    return usable(
        json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("menu", [])
    )


def find_tapped_answer(question: str, document_id: str) -> dict | None:
    """The FAQ page of a tapped question. Item prices are left out: those
    depend on the item, so the AI answers them."""
    tapped = tidy_question(question)

    for entry in entries_of(document_id):
        if (
            entry["kind"] != ALWAYS_AI
            and tidy_question(entry["question"]) == tapped
        ):
            store.add(f"answer_stats:{today()}:menu_tap", 1, STATS_SECONDS)
            return entry

    return None


def _build(document_id: str) -> None:
    global _ready, _building

    try:
        made = ReadyAnswers(entries_of(document_id))

        with _lock:
            _ready = (document_id, made)

        logger.warning(
            "Ready answers loaded: %s questions, %s wordings",
            len(made.entries),
            len(made.texts),
        )
    except Exception as error:
        logger.warning("Ready answers not loaded: %s", error)
    finally:
        with _lock:
            _building = None


def for_document(document_id: str) -> ReadyAnswers | None:
    """The ready answers of the active PDF. If they aren't in memory yet,
    they are made in the background and this returns None, so no user waits
    for them."""
    global _building

    with _lock:
        if _ready is not None and _ready[0] == document_id:
            return _ready[1]

        if _building is None:
            _building = document_id
            threading.Thread(
                target=_build,
                args=(document_id,),
                name="load-ready-answers",
                daemon=True,
            ).start()

    return None


def load_in_background() -> None:
    """Called by main.py at start."""
    try:
        document_id = get_active_document_id()

        if document_id:
            for_document(document_id)
    except Exception as error:
        logger.warning("Ready answers not loaded at start: %s", error)


def find_ready_answer(question: str, document_id: str) -> dict | None:
    """The FAQ page whose answer fits a typed question, or None (then the
    AI answers). A problem here must never stop a question being answered."""
    try:
        ready = for_document(document_id)

        if ready is None:
            return None

        entry, reason = ready.match(question)
        # The question itself is never logged.
        logger.warning(
            "Ready answer: %s; page=%s", reason, entry["page"] if entry else "-"
        )

        if entry:
            store.add(f"answer_stats:{today()}:ready_answer", 1, STATS_SECONDS)

        return entry
    except Exception as error:
        logger.warning("Ready answer skipped: %s", error)
        return None


def with_contact_line(answer: str, email: str, phone: str) -> str:
    """"Contact Help & support" says how, when the FAQ text doesn't."""
    if (
        not SUPPORT_MENTIONED.search(answer)
        or email in answer
        or phone in answer
    ):
        return answer

    return f"{answer}\n\n📞 {email} or {phone}"
