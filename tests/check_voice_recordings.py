"""Voice part 1 (M4 step 5): bad recordings are refused politely, before
speech to text, without using any voice quota.

Run it against the load-test backend, whose speech to text is the pretend
one (start it first, see docs/TESTING.md):

    docker compose exec backend python tests/check_voice_recordings.py

Each recording is made here (no files needed) and sent to /voice/transcribe
as a different test user, so the per-user limits don't get in the way.
For each one the script shows the refusal code the website and apps get,
and whether the recording got past every check to speech to text (the
pretend one answers "fake speech to text was reached").

Two kinds are expected to reach speech to text: a steady 1 kHz beep and
loud hiss. They are loud and busy enough for the speech detector (tested
15 Dec 2026, also at VOICE_VAD_LEVEL=3). With real Whisper each costs one
voice request; Whisper's own "no speech" checks are then the last line of
defence (not tested with these sounds).
"""

import argparse
import io
import json
import math
import random
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import wave


DEFAULT_URL = "http://loadtest-backend:8000"
REACHED = "fake speech to text was reached"
RATE = 16000


def make_wav(samples) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(b"".join(
            struct.pack("<h", max(-32767, min(32767, int(value))))
            for value in samples
        ))
    return buffer.getvalue()


def tone(seconds, hz, loudness=8000):
    return make_wav(loudness * math.sin(2 * math.pi * hz * i / RATE)
                    for i in range(int(seconds * RATE)))


def noise(seconds, loudness):
    rng = random.Random(1)
    return make_wav(rng.uniform(-loudness, loudness)
                    for _ in range(int(seconds * RATE)))


def silence(seconds):
    return make_wav(0 for _ in range(int(seconds * RATE)))


# (name, recording, expected result). The expected result is the refusal
# code, or "reaches speech to text".
CASES = [
    ("a text file, not audio", b"hello, this is not a recording " * 20,
     "unsupported_format"),
    ("a broken WAV file", b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 200,
     "bad_audio"),
    ("half a second (too short)", tone(0.5, 440), "too_short"),
    ("3 seconds of silence", silence(3), "no_speech"),
    ("3 seconds of very quiet hiss", noise(3, 300), "no_speech"),
    ("3 seconds of low hum (fan, traffic)", tone(3, 100), "no_speech"),
    ("35 seconds (too long)", tone(35, 440), "too_long"),
    ("70 seconds, over 2 MB (too big)", silence(70), "too_large"),
    ("3 seconds of a steady 1 kHz beep", tone(3, 1000),
     "reaches speech to text"),
    ("3 seconds of loud hiss", noise(3, 8000), "reaches speech to text"),
]


def send(url, data):
    request = urllib.request.Request(
        f"{url}/voice/transcribe",
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "X-User-Id": f"voicecheck-{uuid.uuid4().hex[:16]}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}
    except (urllib.error.URLError, ConnectionError) as error:
        # The bot refuses an upload that says it is over 2 MB at once, from
        # its declared size, and closes the connection without reading it
        # (backend/main.py, as designed). The sender then sees a reset
        # instead of the 413 reply.
        return 0, {"connection_closed": str(error)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL,
                        help=f"backend to test (default {DEFAULT_URL})")
    args = parser.parse_args()

    try:
        with urllib.request.urlopen(f"{args.url}/debug/models",
                                    timeout=10) as response:
            models = json.loads(response.read())
    except (urllib.error.URLError, OSError) as error:
        sys.exit(f"Can't reach {args.url} ({error}). Start the load-test "
                 "backend first (docs/TESTING.md).")

    if (models.get("voice") or {}).get("provider") != "fake":
        sys.exit("This backend's speech to text is not the pretend one, so "
                 "this check would use voice quota. Run it against the "
                 "load-test backend.")

    print(f"Sending {len(CASES)} recordings to {args.url} "
          "(pretend speech to text, no quota used)\n")
    passed = 0

    for name, data, expected in CASES:
        status, body = send(args.url, data)
        detail = body.get("detail") if isinstance(body, dict) else None

        if status == 200 and body.get("text") == REACHED:
            got = "reaches speech to text"
            message = ""
        elif status == 0 and expected == "too_large":
            got = "too_large"
            message = ("(refused from its size before the upload finished; "
                       "the bot closed the connection, as designed)")
        elif status == 0:
            got = f"connection error: {body.get('connection_closed')}"
            message = ""
        elif isinstance(detail, dict):
            got = detail.get("code", "?")
            message = detail.get("message", "")
        else:
            got = f"HTTP {status}"
            message = str(body)[:120]

        ok = got == expected
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
        print(f"      got: {got} "
              + (f"(HTTP {status})" if status else "(connection closed)")
              + ("" if ok else f"   expected: {expected}"))
        if message:
            print(f"      user sees: {message}")
        time.sleep(0.2)

    print(f"\n{passed}/{len(CASES)} as expected.")
    print("The two that reach speech to text would each cost one real voice "
          "request; Whisper's own checks are then the last line of defence.")


if __name__ == "__main__":
    main()
