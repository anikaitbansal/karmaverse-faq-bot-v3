"""A pretend AI provider for load tests (M4 step 5). Never sends anything
anywhere and uses no quota.

Chosen in .env (or in the load-test container's settings) with
CHAT_PROVIDER=fake and/or STT_PROVIDER=fake. It only works while
DEBUG_ROUTES=true, so it can't be switched on by mistake where real users
are (see llm_service._check).

It behaves like a real model from the bot's point of view:
- it takes about as long as the real ones did on 15 Dec 2026 (FAKE_AI_SECONDS,
  default "0.8-1.6": a random time in that range for each call);
- the rewrite returns the user's latest message as the search question;
- the answer quotes the first PDF passage it was given, word for word, so
  every check after it (quotes found, numbers allowed) passes, as it would
  for a good real answer;
- it reports token use like a real provider;
- speech to text returns FAKE_TRANSCRIPT, so a test can tell that a
  recording got past every check before speech to text.
"""

import json
import os
import random
import re
import time
import types


FAKE_TRANSCRIPT = "fake speech to text was reached"


def _delay() -> None:
    value = os.getenv("FAKE_AI_SECONDS", "0.8-1.6")

    try:
        low, _, high = value.partition("-")
        low = float(low)
        high = float(high or low)
    except ValueError:
        low, high = 0.8, 1.6

    time.sleep(random.uniform(min(low, high), max(low, high)))


def _quote_from(passage_text: str) -> str:
    """About 15 words from the passage's answer part, unchanged."""
    text = passage_text.split("Other ways people ask this")[0]
    # The answer starts after the question mark of the FAQ question.
    answer_part = text.split("?", 1)[1] if "?" in text else text
    words = answer_part.split()

    if len(words) < 6:
        words = text.split()

    return " ".join(words[:15])


def _usage(prompt: str, reply: str):
    return types.SimpleNamespace(
        prompt_tokens=len(prompt) // 4,
        completion_tokens=len(reply) // 4 + 150,
        prompt_tokens_details=types.SimpleNamespace(cached_tokens=0),
    )


def _completion(content: str, prompt: str):
    message = types.SimpleNamespace(content=content)
    choice = types.SimpleNamespace(message=message, finish_reason="stop")
    return types.SimpleNamespace(choices=[choice], usage=_usage(prompt, content))


class FakeClient:
    """Used exactly like the groq and openai clients in llm_service."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        pass

    # client.chat.completions.create(...)
    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    # client.audio.transcriptions.create(...)
    @property
    def audio(self):
        return self

    @property
    def transcriptions(self):
        return types.SimpleNamespace(create=self._transcribe)

    def create(self, **request):
        _delay()
        prompt = "".join(m["content"] for m in request["messages"])
        payload = json.loads(request["messages"][-1]["content"])

        if "source_passages" in payload:
            passages = payload["source_passages"]

            if not passages:
                reply = {"status": "fallback", "answer": "", "evidence": [],
                         "route_ids": []}
            else:
                first = passages[0]
                quote = _quote_from(first["text"])
                reply = {
                    "status": "answered",
                    "answer": quote,
                    "evidence": [{"source_id": first["source_id"],
                                  "quote": quote}],
                    "route_ids": [],
                }
        else:
            # The rewrite step: the latest message is the search question.
            latest = payload.get("latest_message", "")
            reply = {"question": re.sub(r"\s+", " ", latest).strip()}

        content = json.dumps(reply, ensure_ascii=False)
        return _completion(content, prompt)

    def _transcribe(self, **request):
        _delay()
        return {"text": FAKE_TRANSCRIPT, "segments": []}
