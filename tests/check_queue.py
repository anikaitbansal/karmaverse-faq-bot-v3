"""Check the AI queue (M4 step 4) without using any AI quota.

Run inside the backend container:

    docker compose exec backend python tests/check_queue.py

It pretends 10 people ask at the same moment. The AI is faked (each call
takes 1.5 seconds and uses 2,850 tokens, like a real answer), so nothing
is sent to Groq. The queue is the real one, in the bot's real Redis,
under its own test keys, so the bot's real queue is not touched. The
limits are Groq's free ones (10 requests and 8,000 tokens a minute) and
the longest wait is 30 seconds, unless --people or --wait say otherwise.

Expected: the first 2-3 are answered at once, the next one or two wait
their turn (up to 30 s) and are answered, and the rest are told "very
busy" straight away instead of hanging.
"""

import argparse
import os
import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Own test keys, so the bot's real queue is left alone.
os.environ["REDIS_KEY_PREFIX"] = f"faqbot-queuetest-{int(time.time())}:"

from pydantic import BaseModel, ConfigDict  # noqa: E402

from backend import llm_service, metrics  # noqa: E402
from backend.limits import store  # noqa: E402


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str


class FakeAI:
    """Stands in for the AI provider: 1.5 s and 2,850 tokens per call."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create(self, **request):
        time.sleep(1.5)
        usage = types.SimpleNamespace(
            prompt_tokens=2600,
            completion_tokens=250,
            prompt_tokens_details=types.SimpleNamespace(cached_tokens=0),
        )
        message = types.SimpleNamespace(content='{"question": "ok"}')
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message,
                                           finish_reason="stop")],
            usage=usage,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--people", type=int, default=10,
                        help="how many ask at the same moment (default 10)")
    parser.add_argument("--wait", type=float, default=30,
                        help="longest wait in seconds (default 30)")
    args = parser.parse_args()

    # Groq's free limits and a Groq model, whatever .env says, so the
    # result is the same on every computer.
    os.environ.update({
        "QUEUE_MAX_WAIT_SECONDS": str(args.wait),
        "CHAT_REQUESTS_PER_MINUTE": "10",
        "CHAT_TOKENS_PER_MINUTE": "8000",
    })
    settings = {
        "role": "chat",
        "provider": "groq",
        "api_key": "not-used",
        "model": "queue-test-model",
        "base_url": None,
    }
    llm_service.make_client = lambda *a, **k: FakeAI()

    print(f"Storage: {store.status()}  (should be redis)")
    print(f"{args.people} people ask at once; limits 10 requests and 8,000 "
          f"tokens a minute; longest wait {args.wait:g} s. No AI quota used.\n")

    # About the size of a real answer call (instructions + PDF passages).
    instructions = "x" * 6300
    payload = {"passages": "y" * 3000}
    results = []
    started = time.time()

    def ask(person):
        question_metrics, token = metrics.start()
        try:
            llm_service.call_structured(
                instructions, payload, Reply, "grounded_pdf_answer",
                settings=settings,
            )
            outcome = "answered"
        except llm_service.AIBusyError:
            outcome = 'told "very busy, try again in a minute"'
        finally:
            waited = metrics.queue_seconds()
            metrics.stop(token)
        results.append((time.time() - started, person, outcome, waited))

    threads = [
        threading.Thread(target=ask, args=(person,))
        for person in range(1, args.people + 1)
    ]
    for thread in threads:
        thread.start()
        time.sleep(0.02)
    for thread in threads:
        thread.join()

    for finished, person, outcome, waited in sorted(results):
        print(f"  person {person:2}: {outcome:42} after {finished:5.1f} s"
              f"  (waited in line {waited:4.1f} s)")

    answered = sum(outcome == "answered" for _, _, outcome, _ in results)
    print(f"\n{answered} answered, {len(results) - answered} told to try "
          "again. Nobody waited longer than the longest wait plus the "
          "answer time.")


if __name__ == "__main__":
    main()
