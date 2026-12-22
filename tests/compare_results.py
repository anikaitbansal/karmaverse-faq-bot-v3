"""Token cut, step 0: read saved test runs, and compare two of them.

Uses no AI quota: it only reads files in tests/results/, written by
tests/check_vague_questions.py.

    docker compose exec backend python tests/compare_results.py step0
    docker compose exec backend python tests/compare_results.py step0 step124

Each run is a label (every file saved with --label step0), one or more file
names separated by commas, or a pattern such as "*_20261214-17*".

One run: tokens, AI calls, time and result of every question, the totals,
and how many questions a day fit in Groq's free plan.
Two runs: the same questions side by side. Questions that are in only one
of the runs are left out, so the comparison is fair.

A question that got no answer at all (for example HTTP 503, quota used up)
is shown as NO REPLY and left out of the averages. A later --only-failed
run fills it in. A wrong answer is never replaced by a re-run: its new
result is only mentioned.
"""

import argparse
import json
import sys
from pathlib import Path


RESULTS = Path(__file__).resolve().parent / "results"

# Groq's free limits for each gpt-oss model, for the whole organisation
# (from the console, 21 Dec 2026). Change them here if the plan changes.
REQUESTS_PER_DAY = 100
TOKENS_PER_DAY = 200_000


def read_file(path):
    saved = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(saved, list):  # saved before 22 Dec 2026
        return {"label": "", "commit": "", "only_failed_of": None,
                "results": saved}

    return saved


def find_files(text):
    """The result files a label, file name list or pattern stands for."""
    found = []

    for part in (piece.strip() for piece in text.split(",")):
        name = Path(part.replace("\\", "/")).name
        if not name:
            continue
        pattern = name if any(c in name for c in "*?") else None
        if pattern or name.endswith(".json"):
            matches = list(RESULTS.glob(pattern or name))
        else:
            matches = [
                path for path in RESULTS.glob(f"{name}_*.json")
                if read_file(path).get("label") == name
            ]
        found += [path for path in matches
                  if not path.name.startswith("load_") and path not in found]

    if not found:
        sys.exit(f"No saved results for {text!r} in tests/results/.")

    # Oldest first, by the date and time at the end of the name.
    return sorted(found, key=lambda path: path.stem.rsplit("_", 1)[-1])


def got_reply(item):
    return item["status"] in ("answered", "fallback")


def calls_by_model(numbers):
    """Requests and tokens per model. Older files don't have this, so it is
    worked out from the rewrite and answer totals."""
    if numbers.get("calls_by_model"):
        return numbers["calls_by_model"]

    found = {}

    for stage in ("rewrite", "answer"):
        if f"{stage}_tokens" not in numbers:
            continue
        sent, cached, out = map(int, numbers[f"{stage}_tokens"].split("/"))
        model = numbers.get(f"{stage}_model") or "unknown"
        totals = found.setdefault(
            model, {"requests": 0, "in": 0, "cached": 0, "out": 0})
        totals["requests"] += (
            1 if stage == "rewrite"
            else numbers["ai_calls"] - ("rewrite_tokens" in numbers)
        )
        totals["in"] += sent
        totals["cached"] += cached
        totals["out"] += out

    return found


def load_run(text):
    files = find_files(text)
    results, notes, commits = {}, [], []

    for path in files:
        run = read_file(path)
        if run.get("commit") and run["commit"] not in commits:
            commits.append(run["commit"])
        planned = run.get("questions_planned")
        if planned and len(run["results"]) < planned:
            notes.append(f"{path.name} stopped early: "
                         f"{len(run['results'])} of {planned} questions.")

        for item in run["results"]:
            old = results.get(item["q"])
            if old and run.get("only_failed_of") and got_reply(old):
                notes.append(
                    f"Re-run of {item['q']!r}: "
                    f"{'PASS' if item['ok'] else word(item)} "
                    f"(first result kept)")
                continue
            if old and not run.get("only_failed_of"):
                notes.append(f"{item['q']!r} was run twice; "
                             "the newer result is used.")
            results[item["q"]] = item

    return {"name": text, "files": files, "results": results,
            "notes": notes, "commits": commits}


def word(item):
    if not got_reply(item):
        return "NO REPLY"
    return "PASS" if item["ok"] else "FAIL"


def tokens(item, stage):
    text = (item.get("metrics") or {}).get(f"{stage}_tokens")
    return [int(part) for part in text.split("/")] if text else [0, 0, 0]


def total_tokens(item):
    return sum(tokens(item, stage)[part]
               for stage in ("rewrite", "answer") for part in (0, 2))


def is_real(item):
    """Not small talk, and got a reply."""
    return got_reply(item) and bool((item.get("metrics") or {}).get("ai_calls"))


def why(item):
    numbers = item.get("metrics") or {}
    parts = []
    if item.get("reason") and item["reason"] != "small_talk":
        parts.append(item["reason"])
    if numbers.get("retry_checks"):
        parts.append(f"retry: {numbers['retry_checks']}")
    elif numbers.get("answer_calls", 0) > 1 or (
            "answer_calls" not in numbers and numbers.get("ai_calls", 0) > 2):
        parts.append("retry (reason not saved)")
    if numbers.get("failed_calls"):
        parts.append(f"{numbers['failed_calls']} failed AI request(s)")
    if not item["ok"]:
        parts += item.get("problems") or []
    return "; ".join(parts)


def short(text, width):
    return text if len(text) <= width else text[:width - 1] + "~"


def measure(items):
    """The totals of a list of results."""
    real = [item for item in items if is_real(item)]
    models = {}

    # Only questions that reached the answer step: off-topic ones stop after
    # the rewrite and would make the bot look cheaper than it is.
    answered = [item for item in real if tokens(item, "answer")[0]]

    for item in answered:
        for model, used in calls_by_model(item["metrics"]).items():
            totals = models.setdefault(
                model, {"requests": 0, "in": 0, "cached": 0, "out": 0})
            for name in totals:
                totals[name] += used[name]

    count = len(answered)
    per_day = {}

    for model, used in models.items():
        every = used["in"] + used["out"]
        counted = every - used["cached"]
        per_day[model] = {
            "requests": REQUESTS_PER_DAY * count / used["requests"],
            "tokens": TOKENS_PER_DAY * count / every if every else None,
            "tokens_cached_free":
                TOKENS_PER_DAY * count / counted if counted else None,
        }

    def average(values):
        values = list(values)
        return sum(values) / len(values) if values else 0

    sent = sum(tokens(i, s)[0] for i in answered for s in ("rewrite", "answer"))
    cached = sum(tokens(i, s)[1] for i in answered
                 for s in ("rewrite", "answer"))

    return {
        "asked": len(items),
        "passed": sum(item["ok"] for item in items),
        "no_reply": sum(not got_reply(item) for item in items),
        "answered": count,
        "rewrite": average(sum(tokens(i, "rewrite")[::2]) for i in answered),
        "answer": average(sum(tokens(i, "answer")[::2]) for i in answered),
        "total": average(total_tokens(i) for i in answered),
        "cached_share": 100 * cached / sent if sent else 0,
        "calls": average(i["metrics"]["ai_calls"]
                         + i["metrics"].get("failed_calls", 0)
                         for i in answered),
        "retries": sum("retry" in why(i) for i in answered),
        "seconds": average(i["metrics"].get("total_seconds") or 0
                           for i in answered),
        "per_day": per_day,
    }


def questions_per_day(numbers, cached_free):
    """(questions, model, the limit that runs out first)."""
    options = []

    for model, limits in numbers["per_day"].items():
        options.append((limits["requests"], model, "requests"))
        value = limits["tokens_cached_free" if cached_free else "tokens"]
        if value:
            options.append((value, model, "tokens"))

    return min(options) if options else (0, "-", "-")


def print_header(run):
    print(f"Run {run['name']}: {len(run['files'])} file(s)"
          + (f", commit {', '.join(run['commits'])}" if run["commits"] else ""))
    for path in run["files"]:
        print(f"  {path.name}")


def print_notes(run):
    for note in run["notes"]:
        print(f"Note ({run['name']}): {note}")


def show_one(run):
    print_header(run)
    print("\nTokens are in/cached/out.\n")
    print(f"{'Result':8} {'Question':38} {'Rewrite':>15} {'Answer':>15} "
          f"{'Calls':>5} {'Time':>6}  Why")
    for item in run["results"].values():
        numbers = item.get("metrics") or {}
        print(f"{word(item):8} {short(item['q'], 38):38} "
              f"{numbers.get('rewrite_tokens', '-'):>15} "
              f"{numbers.get('answer_tokens', '-'):>15} "
              f"{numbers.get('ai_calls', 0):>5} "
              f"{numbers.get('total_seconds', 0):>5.1f}s  {why(item)}")

    numbers = measure(run["results"].values())
    print(f"\nPassed: {numbers['passed']} of {numbers['asked']}"
          + (f" ({numbers['no_reply']} got no reply)"
             if numbers["no_reply"] else ""))
    if not numbers["answered"]:
        print("No question reached the answer step, so there are no averages.")
        print_notes(run)
        return

    print(f"Averages over the {numbers['answered']} questions that reached "
          "the answer step:")
    print(f"  tokens      {numbers['total']:,.0f} (rewrite "
          f"{numbers['rewrite']:,.0f} + answer {numbers['answer']:,.0f}), "
          f"{numbers['cached_share']:.0f}% of the input was cached")
    print(f"  AI requests {numbers['calls']:.2f}   "
          f"(answers asked again: {numbers['retries']})")
    print(f"  time        {numbers['seconds']:.1f} s")

    print(f"\nQuestions a day on the free plan ({REQUESTS_PER_DAY} requests "
          f"and {TOKENS_PER_DAY:,} tokens a day for each model):")
    print(f"  {'Model':16} {'by requests':>12} {'by tokens':>10} "
          f"{'by tokens, cached ones free':>28}")
    for model, limits in numbers["per_day"].items():
        print(f"  {model:16} {int(limits['requests']):>12} "
              f"{int(limits['tokens'] or 0):>10} "
              f"{int(limits['tokens_cached_free'] or 0):>28}")
    low = questions_per_day(numbers, False)
    high = questions_per_day(numbers, True)
    print(f"  About {int(low[0])} a day if nothing is cached: {low[1]} runs "
          f"out of {low[2]} first.")
    print(f"  About {int(high[0])} a day with this run's cached share: "
          f"{high[1]} runs out of {high[2]} first.")
    print_notes(run)


def show_two(before, after):
    print_header(before)
    print_header(after)
    shared = [q for q in before["results"] if q in after["results"]]

    if not shared:
        sys.exit("\nThese two runs have no question in common.")

    only = (len(before["results"]) - len(shared),
            len(after["results"]) - len(shared))
    print(f"\n{len(shared)} questions are in both runs"
          + (f" ({only[0]} only in the first and {only[1]} only in the "
             "second are left out)" if any(only) else "") + ".\n")

    print(f"{'Before':8} {'After':8} {'Question':38} {'Tokens':>15} "
          f"{'Change':>7}  Why (after)")
    comparable = []
    changed = []

    for question in shared:
        old, new = before["results"][question], after["results"][question]
        if got_reply(old) and got_reply(new):
            comparable.append(question)
        if word(old) != word(new):
            changed.append((word(old), word(new), question, why(new)))
        first, second = total_tokens(old), total_tokens(new)
        both = is_real(old) and is_real(new)
        print(f"{word(old):8} {word(new):8} {short(question, 38):38} "
              f"{f'{first:,} > {second:,}' if both else '-':>15} "
              f"{f'{second - first:+,}' if both else '-':>7}  {why(new)}")

    print("\nChanged results:" if changed else "\nNo result changed.")
    for first, second, question, reason in changed:
        print(f"  {first} -> {second}  {question!r}"
              + (f"  ({reason})" if reason else ""))

    one = measure([before["results"][q] for q in comparable])
    two = measure([after["results"][q] for q in comparable])

    def line(name, first, second, form=",.0f"):
        difference = second - first
        percent = f" ({100 * difference / first:+.0f}%)" if first else ""
        print(f"  {name:36} {format(first, form):>8} "
              f"{format(second, form):>8}   {format(difference, '+' + form)}"
              f"{percent}")

    print(f"\nOver the {len(comparable)} questions with a reply in both runs:")
    print(f"  {'':36} {'before':>8} {'after':>8}   change")
    line("passed", one["passed"], two["passed"])
    line("tokens per answered question", one["total"], two["total"])
    line("  rewrite", one["rewrite"], two["rewrite"])
    line("  answer", one["answer"], two["answer"])
    line("AI requests per answered question", one["calls"], two["calls"], ",.2f")
    line("answers asked again", one["retries"], two["retries"])
    line("cached share of input, %", one["cached_share"], two["cached_share"])
    line("seconds per answered question", one["seconds"], two["seconds"], ",.1f")
    line("questions a day, nothing cached",
         int(questions_per_day(one, False)[0]),
         int(questions_per_day(two, False)[0]))
    line("questions a day, cached ones free",
         int(questions_per_day(one, True)[0]),
         int(questions_per_day(two, True)[0]))
    limit = questions_per_day(two, True)
    print(f"  Runs out first now: {limit[1]}, {limit[2]}.")
    print_notes(before)
    print_notes(after)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("before", help="a label, file name(s) or pattern")
    parser.add_argument("after", nargs="?",
                        help="a second run to compare with the first")
    args = parser.parse_args()

    if args.after:
        show_two(load_run(args.before), load_run(args.after))
    else:
        show_one(load_run(args.before))


if __name__ == "__main__":
    main()
