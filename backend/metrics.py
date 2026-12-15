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

The line never contains the question or the answer. /debug/answer also
returns the same numbers as "metrics" so the test script can print them;
/chat leaves them out.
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

    if model:
        metrics.models[stage_name] = model.split("/")[-1]
    metrics.add_time(stage_name, seconds)

    if usage is None:
        return

    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", None) if details else None

    metrics.add_tokens(
        stage_name,
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(cached or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
    )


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
    }

    logger.warning(
        "Question metrics: %s",
        "; ".join(
            f"{key.replace('_seconds', '')}="
            f"{value}{'s' if key.endswith('_seconds') else ''}"
            for key, value in data.items()
        ),
    )

    return data
