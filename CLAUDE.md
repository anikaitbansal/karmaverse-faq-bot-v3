# KarmaVerse FAQ bot (v3): read this first

Owner: Anikait. This file is the handoff for Claude Code. **After every step, update "Where we are now" and the results here.** If this file and the code disagree, trust the code.

## What it is

A chatbot that answers KarmaVerse app questions only from the approved FAQ PDF (94 pages, 93 questions). Users type or speak in English, Hindi or Hinglish. Answers are always in English, checked against the PDF, with up to 3 buttons.

Python: FastAPI backend, Streamlit test screen, Qdrant, Redis, FastEmbed (bge-small), Docker Compose. Groq models: `openai/gpt-oss-120b` (answers), `openai/gpt-oss-20b` (rewrite), `whisper-large-v3` (voice).

How a question is answered: `docs/ARCHITECTURE.md`. Testing: `docs/TESTING.md`. Changing models: `docs/SWITCHING_MODELS.md`. Main file: `backend/rag_service.py`.

## Rules (follow all of them)

1. Read freely. **Edit only after Anikait says yes to a step.** That yes covers all edits, small fixes and free checks for that step, nothing outside it.
2. **Never open, read or print `.env`**, and never ask for keys. This includes commands that show its values, such as `docker compose config`, `docker inspect`, or `env`/`printenv` inside a container. `.env.example` is fine.
3. Git:
   - Allowed any time: `git status`, `git log`, `git diff`, `git show`.
   - Only when he asks: `git add` and `git commit`. Name the files (never `git add .`), show the file list and message first, and never commit on `main`.
   - Ask first, every time: creating or switching branches, merge, revert, stash.
   - **Never:** `git push`, `git reset --hard`, `git clean`, `git rebase`, or deleting branches.
4. Never touch the KarmaVerse app or `karmacoin-backend` code. The bot stays independent.
5. Everything must cost ₹0. If something can't be free, ask first. When the Groq quota runs out, the bot stops politely; no paid fallback.
6. One step at a time. Before each new step, explain it in simple words with an example and wait for his go-ahead.
7. Use simple words and short messages. After a code change, explain what changed and why.
8. Run commands yourself where these rules allow it, then report the result briefly. If he must do something by hand, say exactly what to do and what to look for.
9. Terminal:
   - Allowed any time: reading logs, `docker compose ps`, `compare_results.py`, and checks that don't call the real AI.
   - During an approved step: restarting the backend.
   - Ask first, with the token estimate: any test that calls the real AI (`check_vague_questions.py`, load or voice tests).
   - Ask first: installing packages, deleting files, stopping containers. **Never** `docker compose down -v`; it deletes the uploaded PDF.
10. Keep the rewrite AI call. Don't remove it to save tokens.
11. No on/off `.env` switches for token-cut steps. A bad step is undone by reverting its commit.
12. Record every decision (options, choice, why) in the FAQ bot (v3) Claude doc. If you can't open Claude docs here, give him the text to add.
13. Don't re-ask things already decided below.
14. Files use Windows line endings (CRLF). Keep them.

## Docs on claude.ai

- Mother doc (general rules): https://claude.ai/artifact/MB8wzMqAb67BggTHhCMy2c
- FAQ bot (v3) doc (build log, all decisions): https://claude.ai/artifact/CyaKGFjkAerXzc3rJYHS88
- Inconsistencies doc (C1-C9, D1-D23): https://claude.ai/artifact/Ebt8TjyBGNxhoL283Gs45P

## Where we are now (23 Dec 2026)

Branch `token-cut`, made from `main` at `82598b0`. Nothing is pushed.

| Milestone | Status |
|---|---|
| 1. Token cut | In progress: Steps 0-6 done, two small fixes to test, Step 7 left |
| 2. Inconsistencies | Not started |
| 3. Metrics | Not started |
| 4. Integration | Not now. Stop after milestone 3 |

### Milestone 1: done

| What | Commit |
|---|---|
| Step 0: compare script, test labels, more detail in the logs | `3ad0fad` |
| Daily limit: 30 questions per user a day, typed and voice together; `USER_DAILY_LIMITS=off` lets a tester skip it; always on in production | `eb8dfee` |
| Steps 1, 2, 4: fewer second AI calls, button list in the fixed instructions, reply cap 1,024 tokens | `df7a9b4` |
| Docs | `3e30eb9` |
| `longchat` test group | `9746518` |
| Step 3: rewrite gets the last 6 messages, answer call gets none | `0b8f19a` |
| Step 5: 3 FAQ passages instead of 5 (2 by meaning, 1 by keywords, `backend/keyword_search.py`) | `5bc14f2` |
| Step 6: shorter evidence quotes | `9092b36` |
| Docs | `241926e` |

### Results so far (53 questions, free Groq plan)

| | Before | After Steps 1-6 |
|---|---|---|
| Passed | 51 | 51 |
| Tokens per question | 5,163 | 4,740 |
| Questions a day, no caching | 59 | 67 |
| Questions a day, with caching | 78 | 91 |

Known and accepted:
- "going back to the first thing i asked..." fails, because only the last 6 messages are sent.
- The KYC answer is correct but no longer mentions the bank details or UPI ID, so its test shows FAIL.

### Now: two small fixes (in the code, not tested with the real AI yet)

1. `backend/keyword_search.py`: footwear, sandals, chappals, slippers, boots and sneakers count as "shoes". Before this, "puma ke shoes" got the fallback.
2. `backend/rag_service.py`, `fix_falls_under`: "An old oven falls under X" is reworded in code to "is not listed by name; the closest category is X", instead of asking the AI again (about 3,000 tokens).

To check: run the `items` group with label `fixes` (commands below). Expected: 7/7, and no "asked again because" line for the oven and the dupatta.

### Next: Step 7, answers without the AI

Three parts that share one list of answers Anikait approves:
- **Tap menu (decision tree)** at the start of a chat: Pickups, Coins & Wallet, Quiz, Refer a friend, Something else. Built on the Streamlit screen first.
- **Ready answers matched by meaning**, with the bot's own search model.
- **Keyword check**, only as a safety check on the match.

Decided: the full PDF stays, and Step 7 is a shortcut in front of it. If there is no clear match, the AI answers as today. Item prices, follow-ups and unclear questions always go to the AI. First questions only; never with personal details or trouble words ("not", "nahi", "why", "failed").

Not decided yet, ask him:
- Read the ready answers from the active PDF (suggested: a new PDF then updates them) or keep a separate list?
- He reviews a list of all 93 questions marked "ready answer" or "AI".
- Matching with a small second Qdrant collection (no new package) or the semantic-router package?

### Then: milestone 2, inconsistencies

Talk each one through before coding. Order: C8 (default model in code should be 120b), C9 ("yes" after "Anything else?"), C5 (voice allowance counted too early), agent note wording ("category and condition"), D1-D23 (docs), C3, C4, C2, C1, C6, C7. Details are in the inconsistencies doc and in `claude/faq-bot-milestones-1-3-prompt.md` in his claude.ai Project.

### Then: milestone 3, metrics

Fallback rate, deflection rate and cost per resolved chat, for his Power BI dashboard. Plan the details with him first.

## Groq free limits (whole account)

Each text model: 10 requests a minute, 100 a day, 8,000 tokens a minute, 200,000 tokens a day (rolling 24 hours). Cached tokens don't count. The 120b model runs out first. All 7 test groups use most of a day's quota.

## Commands (PowerShell, in this folder)

Restart after a code or `.env` change (auto-reload doesn't work on Windows):

```powershell
docker compose up -d --force-recreate backend
```

Run one test group (`money`, `items`, `offtopic`, `earning`, `quiz`, `followups`, `longchat`):

```powershell
$c = git rev-parse --short HEAD
docker compose exec backend python tests/check_vague_questions.py --group items --label fixes --commit $c
docker compose exec backend python tests/compare_results.py step6 fixes
```

Results are saved in `tests/results/` (not in git). Labels used so far: `step0`, `step124`, `step6`.

See why a question failed:

```powershell
docker compose logs backend --since 15m | findstr /C:"RAG " /C:"Navigation" /C:"calculated"
```
