"""
M4 step 2: where each question's time and tokens go.

One log line per question, for example:

    Question metrics: result=answered; total=3.42s; rewrite=0.91s;
    search=0.12s; answer=2.31s; other=0.08s; ai_calls=2; tokens_in=6700;
    cached=3700; tokens_out=310; rewrite_tokens=2900/2500/60;
    answer_tokens=3800/1200/250

- rewrite / answer: time spent waiting for each AI call (summed when the
  answer needed a retry);
- queue: time spent waiting for a turn with the AI provider when many
  people ask at once (M4 step 4, backend/ai_queue.py); 0 normally;
- search: finding the PDF passages;
- other: everything else (checks, buttons, saved answers);
- tokens are "in/cached/out": sent to the AI, the part Groq already had
  cached (free, not counted against limits), and the AI's reply.

Token cut, step 0 (Dec 2026): the line also says why an answer was asked
again (retry_checks), how much earlier chat each call received
(rewrite_history / answer_history, "messages/characters"), which PDF pages
were sent (passages, "page:score"), how much was quoted as proof
(evidence, "quotes/characters") and how many AI requests failed.

The line never contains the question or the answer. /debug/answer also
returns the same numbers as "metrics" so the test script can print them,
plus "calls_by_model", "passages_sent", "resolved_question" and "retry"
(with the rejected first answer); those are never in this line. /chat leaves all of it out.
"""

import contextvars
import logging
import time
from contextlib import contextmanager


logger = logging.getLogger(__name__)

# Which AI call is which stage (llm_service passes the schema name).
STAGE_NAMES = {
    "standalone_search_question": "rewrite",
    "grounded_pdf_answer": "answer",
}

_current = contextvars.ContextVar("question_metrics", default=None)


class QuestionMetrics:
    def __init__(self):
        self.started = time.perf_counter()
        self.seconds: dict[str, float] = {}
        self.tokens: dict[str, list[int]] = {}
        self.models: dict[str, str] = {}
        self.ai_calls = 0
        self.failed_calls = 0
        # Per model, because each model has its own free allowance:
        # [requests, tokens in, cached, out].
        self.by_model: dict[str, list[int]] = {}
        self.stage_calls: dict[str, int] = {}
        self.history: dict[str, tuple[int, int]] = {}
        self.passages: list[dict] = []
        self.evidence: tuple[int, int] | None = None
        self.retry: dict | None = None
        self.resolved_question = ""

    def add_time(self, stage: str, seconds: float) -> None:
        self.seconds[stage] = self.seconds.get(stage, 0.0) + seconds

    def add_tokens(self, stage: str, sent: int, cached: int, out: int) -> None:
        totals = self.tokens.setdefault(stage, [0, 0, 0])
        totals[0] += sent
        totals[1] += cached
        totals[2] += out


def start() -> tuple[QuestionMetrics, contextvars.Token]:
    metrics = QuestionMetrics()
    return metrics, _current.set(metrics)


def queue_seconds() -> float:
    """Seconds this question has waited in the AI queue so far (M4 step 4)."""
    metrics = _current.get()
    return metrics.seconds.get("queue", 0.0) if metrics else 0.0


def stop(token: contextvars.Token) -> None:
    _current.reset(token)


@contextmanager
def stage(name: str):
    """Time a block (for example the PDF search) as one stage."""
    started = time.perf_counter()

    try:
        yield
    finally:
        metrics = _current.get()

        if metrics is not None:
            metrics.add_time(name, time.perf_counter() - started)


def note_history(stage_name: str, history: list[dict]) -> None:
    """How much earlier chat an AI call is about to receive."""
    metrics = _current.get()

    if metrics is not None:
        metrics.history[stage_name] = (
            len(history),
            sum(len(item["content"]) for item in history),
        )


def note_resolved_question(question: str) -> None:
    """The stand-alone question the rewrite step wrote."""
    metrics = _current.get()

    if metrics is not None:
        metrics.resolved_question = question


def note_passages(chunks: list[dict]) -> None:
    """Which PDF passages are sent with the answer call."""
    metrics = _current.get()

    if metrics is not None:
        metrics.passages = [
            {
                "page": chunk.get("page_number"),
                # None: found by keywords only (backend/keyword_search.py).
                "score": (
                    None if chunk.get("score") is None
                    else round(float(chunk["score"]), 3)
                ),
                "characters": len(chunk.get("text") or ""),
            }
            for chunk in chunks
        ]


def note_evidence(quotes: list[str]) -> None:
    """How many quotes the first answer gave as proof, and their length."""
    metrics = _current.get()

    if metrics is not None:
        metrics.evidence = (len(quotes), sum(len(quote) for quote in quotes))


def note_retry(checks: dict, first_answer: str) -> None:
    """Which checks the first answer failed, and what they found."""
    metrics = _current.get()

    if metrics is not None:
        metrics.retry = {"checks": checks, "first_answer": first_answer}


def record_failed_call(model: str) -> None:
    """An AI request the provider refused. It can still count against the
    daily number of requests."""
    metrics = _current.get()

    if metrics is not None:
        metrics.failed_calls += 1
        metrics.by_model.setdefault(
            model.split("/")[-1], [0, 0, 0, 0]
        )[0] += 1


def record_ai_call(
    schema_name: str,
    seconds: float,
    usage,
    model: str = "",
) -> None:
    """Called by llm_service after every chat AI call."""
    metrics = _current.get()

    if metrics is None:
        return

    stage_name = STAGE_NAMES.get(schema_name, schema_name)
    metrics.ai_calls += 1
    metrics.stage_calls[stage_name] = metrics.stage_calls.get(stage_name, 0) + 1
    model_totals = metrics.by_model.setdefault(
        model.split("/")[-1] or "unknown", [0, 0, 0, 0]
    )
    model_totals[0] += 1

    if model:
        metrics.models[stage_name] = model.split("/")[-1]
    metrics.add_time(stage_name, seconds)

    if usage is None:
        return

    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", None) if details else None

    counts = (
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(cached or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
    )
    metrics.add_tokens(stage_name, *counts)

    for position, count in enumerate(counts, start=1):
        model_totals[position] += count


def summary(metrics: QuestionMetrics, result: str) -> dict:
    total = time.perf_counter() - metrics.started
    timed = sum(metrics.seconds.values())
    sent = sum(values[0] for values in metrics.tokens.values())
    cached = sum(values[1] for values in metrics.tokens.values())
    out = sum(values[2] for values in metrics.tokens.values())

    data = {
        "result": result,
        "total_seconds": round(total, 2),
        **{
            f"{name}_seconds": round(seconds, 2)
            for name, seconds in metrics.seconds.items()
        },
        "other_seconds": round(max(total - timed, 0.0), 2),
        "ai_calls": metrics.ai_calls,
        "tokens_in": sent,
        "tokens_cached": cached,
        "tokens_out": out,
        **{
            f"{name}_tokens": "/".join(str(value) for value in values)
            for name, values in metrics.tokens.items()
        },
        **{
            f"{name}_model": model
            for name, model in metrics.models.items()
        },
        **{
            f"{name}_calls": count
            for name, count in metrics.stage_calls.items()
        },
        **{
            f"{name}_history": f"{messages}/{characters}"
            for name, (messages, characters) in metrics.history.items()
        },
    }

    if metrics.failed_calls:
        data["failed_calls"] = metrics.failed_calls

    if metrics.passages:
        data["passages"] = ",".join(
            f"p{item['page']}:"
            + ("words" if item["score"] is None else f"{item['score']:.2f}")
            for item in metrics.passages
        )

    if metrics.evidence:
        data["evidence"] = "/".join(str(value) for value in metrics.evidence)

    if metrics.retry:
        data["retry_checks"] = ",".join(metrics.retry["checks"])

    logger.warning(
        "Question metrics: %s",
        "; ".join(
            f"{key.replace('_seconds', '')}="
            f"{value}{'s' if key.endswith('_seconds') else ''}"
            for key, value in data.items()
        ),
    )

    # For the test script only: too long, or too close to the user's
    # words, for the log.
    data["calls_by_model"] = {
        name: dict(zip(("requests", "in", "cached", "out"), totals))
        for name, totals in metrics.by_model.items()
    }
    data["passages_sent"] = metrics.passages
    data["retry"] = metrics.retry
    data["resolved_question"] = metrics.resolved_question

    return data
