"""Load test (M4 step 5): how many people one copy of the bot can serve at
once, without using any AI quota.

Run it against the load-test backend, whose AI is the pretend one (start
it first, see docs/TESTING.md):

    docker compose exec backend python tests/load_test.py

It sends real FAQ questions through the real /chat route, as many
different test users, in rounds: 10, then 25, 50 and 100 people asking at
the same moment. Everything is real (limits, Redis, PDF search, answer
checks, web server) except the AI, which takes 0.8-1.6 s per call like
the real models did on 15 Dec 2026. So the numbers show what the bot
itself can handle; the AI plan's own limit is separate (the AI queue).

Every question is made unique, so no saved answer is reused (the worst
case). --allow-saved lets repeated questions use saved answers instead.

Results are saved to tests/results/load_<date-time>.json.
"""

import argparse
import json
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path


DEFAULT_URL = "http://loadtest-backend:8000"

QUESTIONS = [
    "how do i schedule a pickup",
    "what is karmaverse",
    "how do i play the daily quiz",
    "how much do i get for 1 kg of newspaper",
    "how can i redeem my karmacoins",
    "how do i refer a friend",
    "what items do you pick up",
    "can i cancel my pickup",
    "how do i check my balance",
    "what is the reward streak",
    "is there a minimum weight for pickup",
    "how long does a payout take",
    "how do i change my address",
    "what happens to the waste after pickup",
    "do you pick up e-waste",
    "how much is 1 coin worth",
    "can i donate my coins",
    "how do i contact support",
    "kabadi pickup kaise book kare",
    "mere coins kab milenge",
]


def post(url, path, body, timeout):
    request = urllib.request.Request(
        f"{url}{path}",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read() or b"{}")
            return response.status, data, time.perf_counter() - started
    except urllib.error.HTTPError as error:
        try:
            data = json.loads(error.read() or b"{}")
        except ValueError:
            data = {}
        return error.code, data, time.perf_counter() - started
    except (urllib.error.URLError, OSError) as error:
        return 0, {"error": str(error)}, time.perf_counter() - started


def run_round(url, people, allow_saved, timeout):
    """`people` users ask one question each at the same moment."""
    results = [None] * people
    gate = threading.Barrier(people)
    tag = uuid.uuid4().hex[:6]

    def one(index):
        question = random.choice(QUESTIONS)
        if not allow_saved:
            question = f"{question} (test {tag}-{index})"
        body = {
            "message": question,
            "history": [],
            "user_id": f"loadtest-{tag}-{index:04d}",
        }
        gate.wait()
        results[index] = post(url, "/chat", body, timeout)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(people)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    wall = time.perf_counter() - started

    answered = fallback = refused = errors = 0
    refusals = {}
    times = []

    for status, data, seconds in results:
        if status == 200:
            times.append(seconds)
            if data.get("status") == "answered":
                answered += 1
            else:
                fallback += 1
        elif status in (409, 429, 503) and isinstance(data.get("detail"), dict):
            refused += 1
            code = data["detail"].get("code", str(status))
            refusals[code] = refusals.get(code, 0) + 1
        else:
            errors += 1
            refusals[f"error {status}"] = refusals.get(f"error {status}", 0) + 1

    times.sort()
    return {
        "people": people,
        "answered": answered,
        "fallback": fallback,
        "refused": refused,
        "errors": errors,
        "refusals": refusals,
        "median_s": round(statistics.median(times), 1) if times else None,
        "p95_s": round(times[max(int(len(times) * 0.95) - 1, 0)], 1) if times else None,
        "slowest_s": round(times[-1], 1) if times else None,
        "round_s": round(wall, 1),
        "per_minute": round(len(times) / wall * 60) if wall else 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL,
                        help=f"backend to test (default {DEFAULT_URL})")
    parser.add_argument("--rounds", default="10,25,50,100",
                        help="people at once in each round (default 10,25,50,100)")
    parser.add_argument("--allow-saved", action="store_true",
                        help="let repeated questions use saved answers")
    parser.add_argument("--timeout", type=float, default=120,
                        help="seconds before a request counts as failed")
    args = parser.parse_args()

    # Safety: only ever against the pretend AI, never real quota.
    try:
        with urllib.request.urlopen(f"{args.url}/debug/models",
                                    timeout=10) as response:
            models = json.loads(response.read())
    except (urllib.error.URLError, OSError) as error:
        sys.exit(f"Can't reach {args.url} ({error}). Start the load-test "
                 "backend first (docs/TESTING.md).")

    if (models.get("answers") or {}).get("provider") != "fake":
        sys.exit("This backend's AI is not the pretend one, so a load test "
                 "would use real quota. Run it against the load-test backend.")

    rounds = [int(part) for part in args.rounds.split(",") if part.strip()]
    print(f"Load test against {args.url} (pretend AI, no quota used)")
    print("Questions are " + ("allowed to reuse saved answers."
                              if args.allow_saved else
                              "all new (no saved answers reused).") + "\n")

    # One warm-up question, so loading the search model isn't counted. It
    # is unique, so it really uses the search (a saved answer would not).
    post(args.url, "/chat", {"message": "what is karmaverse (warm-up "
                                        f"{uuid.uuid4().hex[:6]})",
                             "history": [],
                             "user_id": f"loadtest-warmup-{uuid.uuid4().hex[:8]}"},
         args.timeout)

    header = (f"{'At once':>8} {'Answered':>9} {'Fallback':>9} {'Refused':>8} "
              f"{'Errors':>7} {'Typical':>8} {'95%':>6} {'Slowest':>8} "
              f"{'Per min':>8}")
    print(header)
    print("-" * len(header))

    summary = []
    for people in rounds:
        result = run_round(args.url, people, args.allow_saved, args.timeout)
        summary.append(result)

        def secs(value):
            return f"{value}s" if value is not None else "-"

        print(f"{people:>8} {result['answered']:>9} {result['fallback']:>9} "
              f"{result['refused']:>8} {result['errors']:>7} "
              f"{secs(result['median_s']):>8} {secs(result['p95_s']):>6} "
              f"{secs(result['slowest_s']):>8} {result['per_minute']:>8}")
        if result["refusals"]:
            print(f"{'':>8} refused or failed: {result['refusals']}")
        time.sleep(5)

    best = max(summary, key=lambda item: item["per_minute"])
    print(f"\nMost answers per minute seen: {best['per_minute']} "
          f"(with {best['people']} people at once). That is roughly what one "
          "copy of the bot can serve per minute with this computer.")
    print("Typical = half the people waited less than this; 95% = all but "
          "the slowest 1 in 20 waited less; Per min = answers per minute "
          "during the round.")
    print("Each answer includes two pretend AI calls of 0.8-1.6 s, so about "
          "2.4 s is the fastest possible.")

    folder = Path(__file__).resolve().parent / "results"
    folder.mkdir(exist_ok=True)
    path = folder / f"load_{datetime.now():%Y-%m-%d_%H-%M}.json"
    path.write_text(json.dumps({"url": args.url,
                                "allow_saved": args.allow_saved,
                                "rounds": summary}, indent=1))
    print(f"\nSaved: tests/results/{path.name}")


if __name__ == "__main__":
    main()
