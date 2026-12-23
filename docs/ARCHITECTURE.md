# Architecture: KarmaVerse FAQ Bot

How the bot is built, how a question travels from the user to the AI model and back, and how the FAQ PDF becomes searchable.

---

## 1. The parts

The bot runs as four Docker containers, started together by `docker-compose.yml`:

| Container | What it does | Port | Code |
|---|---|---|---|
| `karmaverse-frontend` | The chat screen the user sees (Streamlit) | 8501 | `frontend/app.py` |
| `karmaverse-backend` | The API that answers questions and manages the FAQ PDF (FastAPI) | 8000 | `backend/` |
| `karmaverse-qdrant` | Vector database that stores the searchable pieces of the PDF (Qdrant 1.19.2) | 6333 | (Docker image) |
| `karmaverse-faqbot-redis` | Per-user limits, voice counters and saved answers (Redis 7.4). Only reachable inside Docker; nothing saved to disk; 64 MB cap | none | `backend/limits.py`, `backend/saved_answers.py` |

Outside services:
- **Groq** (cloud) runs the AI model (`openai/gpt-oss-120b` is the tested choice, set in `.env`; `openai/gpt-oss-20b` if none is set). The backend calls it twice per question. For voice questions Groq also runs speech-to-text (`whisper-large-v3`), once per recording. All provider code is in `backend/llm_service.py`, so each of the three AI jobs (answers, rewrite, voice) can be switched to another model or provider in `.env` with no code change (section 7 and [`SWITCHING_MODELS.md`](SWITCHING_MODELS.md)).
- **The embedding model** `BAAI/bge-small-en-v1.5` turns text into numbers for searching. It runs **inside** the backend container (no internet call after the first download) and is cached in the `embedding_cache` Docker volume.

```
   Browser ──► Frontend (Streamlit, :8501) ──► Backend (FastAPI, :8000) ──► Groq (AI model, cloud)
                                                       │
                                                       ▼
                                          Qdrant (:6333) + embedding model
                                          Redis (limits, saved answers)
```

The answer and buttons travel back the same way.

Saved state:
- **Qdrant** (`qdrant_storage` volume): the indexed PDFs.
- **`data/document_settings.sqlite3`**: which PDF is currently active (one row).
- **The chat itself** lives only in the browser session; nothing is saved on the server.
- **Voice recordings** are never saved: they are checked in memory, sent to speech-to-text, and dropped.
- **Redis** (M3): per-user limits, the voice counters and saved answers. Every key starts with `faqbot:` (`REDIS_KEY_PREFIX`) and expires by itself, so the bot can later share the team's Redis. If Redis can't be reached, the backend keeps working from its own memory (logged once, retried every 30 s; `/health` shows `storage`). Saved answers store the question only as a hash, never as text.

---

## 2. How a question is answered

### In the frontend (`frontend/app.py`)

1. The user types a question (max 500 characters), or records one with the mic (section 3). The input box, mic included, locks until the answer arrives.
2. The frontend asks the backend which PDF is active (`GET /documents/active`, which only reads the one saved line: no lock, so many users can ask at once). If it changed since the last answer, the conversation is reset so old answers don't mix with the new PDF. (Before the first answer there is nothing to compare, so nothing is reset.)
3. It sends `POST /chat` with the question, up to the last 20 successful messages (max 12,000 characters) as history, the PDF the history belongs to, and the browser's anonymous user ID (required).

### Before answering (`backend/main.py`, `backend/limits.py`)

- **Size:** any request over 128 KB is refused before it is read (`request_too_large`, 413). PDF upload allows 11 MB, voice has its own 2 MB check.
- **History:** more than 12,000 characters of earlier chat is refused (422).
- **Per user** (`start_question`; the user is the anonymous ID now, the verified login at integration, through the single function `identify_user`):
  - one question at a time (`wait_for_answer`, 409);
  - 2 seconds after the last answer, at most 6 a minute (`too_fast`, 429);
  - 30 a day, typed and spoken together, India time (`daily_limit`, 429). `USER_DAILY_LIMITS=off` in `.env` switches this one off for testers; production always keeps it on.

  Voice recordings have their own count: 6 a minute, and 45 a day as a safety limit (`voice_daily_limit`). A user with no questions left can't record either (`daily_limit`). All numbers can be set in `.env`. `finish_question` frees the user when the answer is sent or fails.
- **The AI queue** (M4 step 4, `backend/ai_queue.py`): before each AI call (rewrite, answer, speech-to-text) the bot books the call's place with that model's per-minute allowance, in Redis so every copy shares one line.
  - Each model has a requests bucket and a tokens bucket that refill evenly over a minute. Defaults are Groq's free limits, 10 requests and 8,000 tokens a minute per model.
  - With room, the call goes out at once. Otherwise it waits its turn, first come first served.
  - If the wait would be longer than `QUEUE_MAX_WAIT_SECONDS` (30 s, counted for the whole question), nothing is booked. The user gets HTTP 503 `ai_busy`, "The KarmaVerse assistant is very busy right now. Please try again in a minute.", or `voice_busy` for a recording.
  - Tokens are booked as an estimate (prompt length plus 400 for the reply) and corrected after the call with what the provider counted. Cached tokens don't count, as on Groq.
  - If the small rewrite model's line is full, the main model does the rewrite.
  - The wait shows as `queue=…s` in the question metrics line.

### In the backend (`backend/rag_service.py`, `answer_from_active_pdf`)

1. **Check the request:** the question length, that a PDF is active, and that the history belongs to the active PDF (otherwise the history is ignored).
   - **Small talk first:** if the whole message is a greeting or small talk ("hi", "how are you?", "thanks", "bye", "ok", "cool", "theek hai", "no thanks"), `backend/small_talk.py` returns a fixed friendly reply straight away (status `answered`, no buttons). No PDF search and no Groq call. A greeting mixed with a real question goes through the normal steps below.
   - **Ready answers next** (`/chat` only, first question of a chat): when the question clearly matches a FAQ question, `backend/ready_answers.py` sends that page's answer as written in the PDF, with no AI call. It must be one short question without words like "not", "why" or "failed", match strongly in meaning (0.90 or more), be clearly ahead of the next page (0.04), and have all its important words on that page. Otherwise the AI answers. `data/ready_answers.json` lists the questions that always go to the AI (item prices) and those answered only when tapped in a menu. The wordings are kept in memory and made again in the background when another PDF becomes active.
   - **Saved answer, level 1** (`/chat` only, `backend/saved_answers.py`): if this is the first question in the chat and exactly the same question (ignoring capitals, punctuation and extra spaces) was answered well in the last 24 hours, that answer is returned. No Groq call.
2. **Groq call 1, rewrite** (on `gpt-oss-20b` since M4 step 3B, set by the `REWRITE_` lines; if it is busy, out of quota or wrongly set up, the main model does it): turn the latest message into one clear, standalone search question. It uses the last 6 messages of the conversation to resolve "it" or "them", fixes typos, translates Hindi or Hinglish, and maps casual words to KarmaVerse terms (for example "coins" becomes "KarmaCoins", "trash" becomes "waste pickup"). It also:
   - sorts money questions into item value, coin value, cash-out or balance;
   - turns number words into digits ("dedh kilo" becomes 1.5 kg);
   - adds a category hint for items the PDF may not name ("old oven" gets "search hint: large appliances").

   The user's amounts ("5.2 kg", "500 coins") are hidden from the answer step, so the AI can't multiply them. If the message is not something a KarmaVerse user would ask (TV dialogue picked up by the mic, news, unrelated topics), the rewrite returns `OFF_TOPIC` and the bot gives the fallback reply straight away, with no search. If this step fails, the bot searches with the user's own words.

   **Saved answer, level 2** (`/chat` only): if exactly this rewritten question was answered well in the last 24 hours, that answer is returned, saving the answer call. Not for item rates (questions with a search hint). A first question that matches here is also saved at level 1 for its own wording.
3. **Search the PDF:** both the rewritten question and the original are turned into vectors and searched in Qdrant, filtered to the active PDF only. A keyword search (`backend/keyword_search.py`, BM25, about 2 ms, no AI) looks for the same question by exact words. The best 2 pieces by meaning and the best 1 by keywords are kept (2 per question when the message holds several). For an item with a category hint, the keyword search uses the hint ("textiles"). A small leftover piece that only repeats the page before it is skipped. A question about what the pickup costs is also searched as "Is the waste pickup free?".
4. **Match check:** pieces scoring below `RAG_MIN_SCORE` (default 0.50) are dropped. A piece found only by keywords has no score and stays if at least one other piece passes. If none pass, the bot gives the fallback reply.
5. **Groq call 2, answer:** the model gets the fixed instructions with the list of allowed buttons, then the question and the PDF pieces. It gets no earlier chat (only the last 6 messages if the rewrite failed). What never changes comes first, so the provider can reuse it from its cache. It must return structured JSON: an answer, exact quotes from the pieces as evidence, and up to 3 button IDs, or "fallback" if the pieces don't answer the question.
6. **Verify:** the answer is rejected (and replaced with the fallback) if it is empty or too long, contains a web link, or has no evidence.
   - **Every quote and every number** (M3 item 7, `evidence_problems`): every evidence quote must be found word for word in the PDF pieces, and every number in the answer must appear in a found quote or the question (list numbering ignored).
   - **One retry with a correction:** the answer is sent back to the model once, listing every problem found, if:
     - a quote isn't in the pieces, or a number isn't in any quote;
     - it contains a number that is in neither the question nor the PDF pieces (it calculated a total);
     - it gives an item rate without saying per kg or per piece;
     - it doesn't say that an unlisted item is "not listed by name", and the code can't correct the wording itself (see "Unlisted items" below).

     A quote that joins exact sentences of one piece with "..." is accepted when every part is found word for word, in order.

     If a quote or a number still fails after the retry, the reply is the fallback (`unverified_evidence` / `unproven_numbers`).
   - **Unlisted items:** wording such as "is classified as" is rewritten in code to "is not listed by name… the closest category is…", with "The pickup agent confirms the category and condition at pickup." If the answer names the category in other words, the code adds "is not listed by name" itself, without a second AI call.
   - **Item coins:** every other answer that gives an item's coins ends with "The pickup agent will verify the condition at pickup." The code adds both lines (`add_agent_note`), so they cost no tokens.
7. **Buttons:** the button IDs the model chose are turned into labels and links from `data/navigation_routes.json`. If the model chose none, buttons are added for destinations the answer itself mentions (for example "daily quiz"). Max 3.
8. **Finishing touch** (`backend/answer_style.py`): after every check has passed, one topic emoji is added at the start (for example 🪙 coins, 🚚 pickups, 💰 wallet, 🎯 quiz, 🎁 referrals, 📞 support) and streak tier lines get their medal (🥉 Bronze to 👑 Royal). Only objects and symbols, never faces. Small-talk replies have their own (👋, 🌱, 🌿).
9. **Reply:** `{status, answer, speech, navigation, active_document_id}`. `speech` is the ready-to-read version of the answer (`speech_text` in `backend/voice_service.py`):
   - no emojis or list marks;
   - "₹10" becomes "10 rupees", "kg" becomes "kilograms";
   - the phone number is read digit by digit in groups, and the email as "info at karmaverse dot earth".

   The quotes (citations) are kept internal and not sent to the chat screen.
10. **Save** (`/chat` only): an answer that passed every check on the first try (no retry, no code fix) is saved for 24 hours, at level 1 if it was the first question in the chat, and at level 2 unless it gives an item rate. Not saved: fallbacks and errors, answers that needed a retry, questions with phone numbers, emails, long numbers or links. The key includes the active PDF and a fingerprint of the answer code, prompts and model settings, so a new PDF or any rule change makes old answers stop matching. `DELETE /saved-answers` (admin key) clears them all; `GET /saved-answers` shows today's counts. `/debug/answer` never reuses or saves.
11. **Timing and tokens** (M4 step 2, `backend/metrics.py`): one log line per question, `Question metrics: result=…; total=…s; rewrite=…s; search=…s; answer=…s; other=…s; ai_calls=…; tokens_in=…; tokens_cached=…; tokens_out=…; rewrite_model=…; answer_model=…`. Tokens are per model, and each Groq model has its own allowance. It never contains the question or the answer. `/debug/answer` also returns these as `metrics`; `/chat` leaves them out.

### Back in the frontend

The frontend checks the PDF didn't change while answering, shows the answer bubble, a **Listen/Stop** button and the navigation buttons, and stores the exchange as history for the next question. Button links are `KARMAVERSE_WEB_URL` (https://karmaverse.earth) plus the page path. After a spoken question the answer is read aloud automatically.

### When something goes wrong

| Situation | What the user sees |
|---|---|
| No good match, unverifiable answer, or model said "fallback" | "Sorry, I couldn't find an answer…" with the support email and phone (normal reply, status `fallback`) |
| Too many people at once: the AI queue's wait would be over 30 s (M4) | HTTP 503 with `{"detail": {"code": "ai_busy", "message", "speech"}}`; the frontend shows "The KarmaVerse assistant is very busy right now. Please try again in a minute." |
| Groq unreachable, rate-limited or out of quota after 3 retries | Backend returns HTTP 503; frontend shows "busy right now…" with the support contact |
| Backend not running | Frontend shows "I can't reach the KarmaVerse assistant…" with the support contact |
| Question too long or empty, or earlier chat over 12,000 characters | HTTP 422; frontend asks for 1-500 characters |
| A per-user limit or a missing user ID | HTTP 409, 429 or 400 with `{"detail": {"code", "message", "speech"}}`; the frontend shows `message` (wording in section 3) |
| Request over 128 KB | HTTP 413, `request_too_large`: "Sorry, that message is too long to send." |

Failed exchanges are shown to the user but never sent back as history.

---

## 3. How a voice question is answered (M2)

A voice question takes two steps, so the user sees the words that were heard before the answer:

1. **`POST /voice/transcribe`**: the recording goes in, the heard words come back.
2. **`POST /chat`**: the heard words are asked like a typed question, with the same user ID.

### On the chat screen (`frontend/app.py`)

- **The mic is Streamlit's own recorder** inside the chat box (`st.chat_input(accept_audio=True)`, 16 kHz WAV).
- **The screen checks the length first:** under 1 s or over 31 s gets message 1 or 2 at once, with no backend call.
- **The user's bubble** shows "🎤 Voice question…" and the bot shows "Listening…". Then the heard words replace it, labelled "You · spoken", and "Finding an answer…" appears.
- **Read-aloud uses the browser's `speechSynthesis`:** Indian English first, then British, American, then any English, at normal speed. Long replies are read a few sentences at a time, because Chrome cuts long readings off.
  - **When it reads by itself:** answers to spoken questions (and their error messages). Typed questions are only read on **Listen**.
  - **When it stops:** on a mic tap, a new question or New chat.
  - **The Listen/Stop buttons** are plain in-page buttons (a Streamlit button would reload the page and cut the voice off), one reply speaking at a time.
- **A blocked microphone** gets our own message above the chat box, read aloud, next to Streamlit's own notice on the mic.
- **The anonymous user ID** (`web-` plus a random ID) is kept in a `kv_uid` cookie for a year. It identifies nobody; the backend uses it for its per-user voice safeguards.

### In the backend (`backend/voice_service.py`, `transcribe_question`)

Checks run cheapest first, so most bad recordings are refused without using quota:

| # | Check | Refusal code |
|---|---|---|
| 1 | User ID present (`X-User-Id` header, 8-64 letters, digits, `-` or `_`) | `missing_user_id` |
| 2 | No question being answered and no unanswered voice question from this user (shared with `/chat`). The voice one is freed when `/chat` answers or fails, or after 2 minutes | `wait_for_answer` |
| 3 | Per-user speed and daily cap for recordings: 2 s after the last answer, 6 a minute, 30 questions a day shared with typed ones, and 45 recordings a day (`backend/limits.py`) | `too_fast`, `daily_limit`, `voice_daily_limit` |
| 3b | The bot has used less than 90% of the day's free voice allowance (Groq counts every request as at least 10 s; counted in Redis, UTC days) | `voice_daily_limit` |
| 4 | At most 2 MB, checked while reading (`main.py`) | `too_large` |
| 5 | WAV, WebM, OGG or M4A, judged by the file's first bytes (MP3 and 3GP are refused) | `unsupported_format` |
| 6 | Decodes (PyAV) to 16 kHz mono; decoding stops as soon as it passes 31 s | `bad_audio`, `too_long` |
| 7 | At least 1 s long | `too_short` |
| 8 | Not silent (loudness) | `no_speech` |
| 9 | A human voice (WebRTC speech detector: one unbroken stretch of at least 0.3 s) | `no_speech` |
| 10 | Speech-to-text (`whisper-large-v3`, always told the speech is English, with a word hint of app words) | `voice_busy` on errors |
| 11 | Whisper's own checks: its no-speech report, average word confidence at least -0.8, its known invented phrases ("Thank you."), its word hint repeated back, or the same 1-2 sounds repeated | `no_speech` |
| 12 | Heard words capped at 500 characters | |

Whisper always gets a clean 16 kHz mono WAV copy made from the decoded audio, whatever format came in.

Why "always English": left to guess, Whisper wrote Hinglish in Urdu script. Told "English", it writes Hinglish in English letters or translates it into English (accepted 10 Dec 2026). Typed questions are always shown as typed.

One log line per recording: the result code, format, length, size, and the measured numbers (`loud=`, `voice=`, `no_speech=`, `logprob=`, `compression=`, `words=`). The user appears only as an 8-character fingerprint, and the line never contains the audio or the heard words. A warning is logged once a user passes 50 recordings in a day.

### Error messages

The backend sends every refusal as `{"detail": {"code", "message", "speech"}}`, so every screen shows (and reads) the same text:

| Code | HTTP | Message |
|---|---|---|
| `too_short`, `no_speech` | 422 | I didn't catch that. Please tap the mic and try again. |
| `too_long` | 413 | That was longer than 30 seconds. Please ask your question again in a shorter way. |
| `too_large` (413), `unsupported_format` (415), `bad_audio` (422), `missing_user_id` (400) | | Sorry, I couldn't use that recording. Please try again, or type your question. |
| `wait_for_answer` | 409 | Please wait for the answer to your last question. |
| `too_fast` | 429 | You're asking very quickly. Please wait a few seconds and try again. |
| `daily_limit` | 429 | You've reached today's limit of questions. Please come back tomorrow. |
| `voice_busy` | 503 | Voice questions are busy right now. Please try again in a minute, or type your question. + the support contact |
| `voice_daily_limit` | 503 | Voice questions are taking a break for today. Please type your question instead. |

A blocked microphone never reaches the backend; each screen shows its own message for that.

The website and app teams' guide is [`VOICE_INTEGRATION.md`](VOICE_INTEGRATION.md).

---

## 4. How the FAQ PDF becomes searchable

`POST /documents/upload` (`pdf_service.py` → `chunking_service.py` → `embedding_service.py` → `vector_store.py`):

1. **Check the file:** a real PDF (checked by its content, not its name), at most 10 MB and 100 pages, not password-protected, with readable text (scanned image-only PDFs are refused).
2. **Extract text** page by page.
3. **Split** each page into pieces of up to 1,000 characters, overlapping by 150. (The FAQ PDF is laid out with one question per page, so each page is one piece.)
4. **Embed** each piece with `bge-small-en-v1.5` (384 numbers per piece).
5. **Store** the pieces in the Qdrant collection `karmaverse_pdf_chunks`. They're marked "ready" only after all of them are saved, so a half-finished upload is never searched.

The `document_id` is a fingerprint (SHA-256) of the PDF's extracted text. Uploading the same PDF again changes nothing and returns `already_indexed` with the same ID.

`POST /documents/{document_id}/activate` makes that PDF the one the bot answers from. Only one PDF is active at a time; uploading alone does not activate it.

---

## 5. API reference

Interactive docs: http://localhost:8000/docs

| Method and path | Purpose |
|---|---|
| `GET /health` | Is the backend running? Returns `{"status": "healthy", "storage": "redis"}` (or `memory` if Redis can't be reached) |
| `POST /chat` | Ask a question (used by the chat screen) |
| `POST /voice/transcribe` | Voice step 1: recording in (raw request body, `X-User-Id` header), heard words out |
| `POST /documents/upload` | Admin key. Upload and index a PDF (form field `file`) |
| `GET /documents/active` | Which PDF is active: `{"active_document_id": "..."}`. Asked before every question; instant, no lock |
| `GET /documents` | Admin key. List indexed PDFs (name, pieces, pages, which is active) |
| `POST /documents/{document_id}/activate` | Admin key. Make a PDF the active one |
| `DELETE /documents/{document_id}` | Admin key. Remove a PDF from the index |
| `GET /saved-answers` | Admin key. Today's saved and reused answer counts per level |
| `DELETE /saved-answers` | Admin key. Clear all saved answers |
| `GET /debug/models` | Testing only (`DEBUG_ROUTES=true`, otherwise 404): the provider and model of each AI job, read from `.env` (keys are never shown, only whether one is set) |
| `POST /debug/retrieve` | Testing only (`DEBUG_ROUTES=true`, otherwise 404): raw search results for a question |
| `GET /menu` | The tap menu shown at the start of a chat: topics and their FAQ questions, from `data/ready_answers.json`. Questions missing from the active PDF are left out |
| `POST /menu/answer` | The answer to a tapped menu question (`question` exactly as `GET /menu` gave it, and `user_id`), in the same shape as `/chat`. No AI. Not counted in the daily questions; at most 30 a minute per user |
| `POST /debug/answer` | Testing only (`DEBUG_ROUTES=true`, otherwise 404): the full answer including quotes and the fallback reason; never uses saved answers |

**Admin key:** send the `X-Admin-Key` header with the `ADMIN_KEY` value from `.env` (compared in constant time). Missing or wrong: 401. `ADMIN_KEY` not set: 403, so these routes are off.

`POST /chat` request:
```json
{
  "message": "How do I earn coins?",
  "history": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "history_document_id": "64-character document_id or null",
  "user_id": "required anonymous ID, same as X-User-Id for voice"
}
```

Response:
```json
{
  "status": "answered",
  "answer": "You can earn KarmaCoins by ...",
  "speech": "You can earn KarmaCoins by ...",
  "navigation": [
    {"route_id": "daily_quiz", "label": "Play Daily Quiz", "url": "/Quiz"}
  ],
  "active_document_id": "..."
}
```

`status` is `answered` or `fallback`; `navigation` has 0-3 buttons; `speech` is the read-aloud text.

`POST /voice/transcribe`: the recording itself is the request body (any content type), with the header `X-User-Id: <anonymous ID>`. It returns `{"text": "Ek kg jeans ke kitne coins milenge?", "seconds": 6.4}`; refusals are in section 3.

> The document routes need the admin key and the debug routes are off unless `DEBUG_ROUTES=true` (M3). `/chat` and `/voice/transcribe` still have no login: the user ID is only an anonymous browser ID until integration, when it becomes the verified login.

---

## 6. Navigation buttons

A button destination is currently defined in **three** places, which must match:

1. `data/navigation_routes.json`: the label and page path (e.g. `"/Quiz"`).
2. `ROUTE_DESCRIPTIONS` (and the allowed IDs in `GeneratedAnswer`) in `backend/rag_service.py`: what the model is told the destination is for.
3. `ROUTES` in `frontend/app.py`: the label and icon shown on the chat screen.

The model can only choose IDs from this list; anything else is ignored. Making this a single list is planned.

---

## 7. Settings

See [`.env.example`](../.env.example).

- **Required:** `GROQ_API_KEY`, `GROQ_MODEL`.
- **Optional:** `RAG_MIN_SCORE`, `SUPPORT_EMAIL`, `SUPPORT_PHONE`.
- **AI models (M4), one set of lines per job, no code change needed** (full guide: [`SWITCHING_MODELS.md`](SWITCHING_MODELS.md)):
  - `CHAT_PROVIDER`, `CHAT_API_KEY`, `CHAT_MODEL` and `CHAT_BASE_URL` set the answers' model. Missing lines fall back to `GROQ_API_KEY` and `GROQ_MODEL`.
  - `REWRITE_PROVIDER`, `REWRITE_API_KEY`, `REWRITE_MODEL` and `REWRITE_BASE_URL` set the rewrite's model. Missing lines fall back to the `CHAT_` ones; on Groq the default model is `openai/gpt-oss-20b`; `REWRITE_MODEL=same` uses the answers model.
  - `STT_PROVIDER`, `STT_API_KEY`, `STT_MODEL` and `STT_BASE_URL` set speech-to-text.
  - Each provider is `groq` or `openai_compatible` (which needs a base URL). `fake` is a pretend AI for load tests (M4 step 5, `backend/fake_ai.py`): no quota used, and it works only while `DEBUG_ROUTES=true`.
  - Fine-tuning: `CHAT_TEMPERATURE`, `CHAT_REASONING_EFFORT` (or the older `GROQ_REASONING_EFFORT`), `CHAT_OUTPUT_FORMAT`, the same with `REWRITE_`, and `STT_RESPONSE_FORMAT`. If a model rejects one of these (HTTP 400 naming it), the bot leaves it out for that model, retries and logs one line.
  - The backend log shows one `AI models in use:` line after every start.
- **Server (M4 step 6):** `WEB_THREADS` (100, how many requests one backend works on at once; FastAPI's own default is 40) and `STATE_DIR` (where the active-PDF setting is kept; `data/` by default, a separate storage in `docker-compose.prod.yml`). Production setup and checklist: [`PRODUCTION.md`](PRODUCTION.md). The PDF search uses one shared Qdrant connection for every question.
- **AI queue (M4 step 4):** `CHAT_REQUESTS_PER_MINUTE`, `CHAT_TOKENS_PER_MINUTE`, the same with `REWRITE_` (default: as `CHAT_`), `STT_REQUESTS_PER_MINUTE`, and `QUEUE_MAX_WAIT_SECONDS` (30). Defaults are Groq's free limits for Groq models, and no queue for other providers until numbers are set; `0` or `off` switches a bucket off.
- **Voice tuning:** the `VOICE_*` lines in `.env.example`.
- **M3:** `ADMIN_KEY`, `DEBUG_ROUTES`, the per-user limits `USER_MIN_GAP_SECONDS`, `USER_QUESTIONS_PER_MINUTE`, `USER_RECORDINGS_PER_MINUTE`, `USER_QUESTIONS_PER_DAY`, `USER_RECORDINGS_PER_DAY`, `USER_DAILY_LIMITS` (`off` for testers), and `REDIS_URL` / `REDIS_KEY_PREFIX` to use another Redis.
- **Set in `docker-compose.yml`:** `QDRANT_URL`, `API_URL`, `KARMAVERSE_WEB_URL` and the default `REDIS_URL` (the bot's own Redis).

Main limits in the code:

| Limit | Value | Where |
|---|---|---|
| Question length | 500 characters | `schemas.py`, `frontend/app.py` |
| History sent to the backend | last 20 messages, max 12,000 characters (the backend refuses more) | `frontend/app.py`, `schemas.py`, `rag_service.py` |
| Request size | 128 KB (PDF upload 11 MB, voice 2 MB) | `main.py` |
| Per user | 1 question at a time; 2 s gap; 6 questions and 6 recordings a minute; 30 questions a day (typed and spoken together); 45 recordings a day | `limits.py`, `.env` |
| Saved answers | 24 hours | `saved_answers.py` |
| Earlier chat given to the AI | rewrite: last 6 messages; answer: none, or the same 6 if the rewrite failed | `CHAT_MESSAGES_FOR_AI` in `rag_service.py` |
| PDF pieces given to the model | 3 (2 per question when there are several) | `MAX_SOURCE_PASSAGES`, `PASSAGES_PER_QUESTION` |
| Buttons per answer | 3 | `MAX_NAVIGATION_ACTIONS` |
| Longest AI reply | 1,024 tokens on gpt-oss models, 4,096 on others | `MAX_REPLY_TOKENS` in `llm_service.py` |
| AI request (answers, rewrite) | 60 s timeout, 3 automatic retries (rewrite model: 1, then the main model) | `call_structured` |
| Voice recording | 1-30 s (31 s with margin), 2 MB, WAV / WebM / OGG / M4A | `voice_service.py`, `frontend/app.py` |
| Speech-to-text request | 30 s timeout, 2 automatic retries | `call_speech_to_text` |
| Heard words | 500 characters | `MAX_TRANSCRIPT_CHARS` |
| Daily voice guard | 90% of 100 recordings or 7,200 audio seconds (Groq's free limits; set in `.env` on a paid plan) | `voice_service.py` (counted in Redis) |
| PDF upload | 10 MB, 100 pages | `pdf_service.py` |

---

## 8. Tech stack

Python 3.12, FastAPI + Uvicorn, Streamlit 1.68.0, Groq Python SDK and OpenAI Python SDK 3.66.0 (for OpenAI-compatible providers), Qdrant 1.19 (`qdrant-client` 1.19.1), FastEmbed 0.8.1 with `BAAI/bge-small-en-v1.5`, pypdf 6.19, PyAV 19.0.2 (audio decoding), `webrtcvad-wheels` 2.0.14.post1 (speech detector), Redis 7.4 with `redis` 8.2.0, Docker Compose. Read-aloud uses the browser's built-in voice (no package).

---

## 9. Before this goes online (not needed for local testing)

- Done in M3: the admin key, the debug switch, per-user limits, the size limits, shared counters in Redis and saved answers.
- At integration: `identify_user` switches from the anonymous ID to the user ID from the verified login token (the verification method is a team question), and the bot moves to the team's Redis with their OK.
- An app key, HTTPS, and the website's address allowed (CORS) before the website or apps call the API directly (voice safeguard 10).
- Fewer tokens per question: done in M4 step 3 (about 4,500 tokens, the answer model's share about 2,800). A paid plan raises the per-minute limits; set the new numbers in the `_REQUESTS_PER_MINUTE` and `_TOKENS_PER_MINUTE` lines (M4 step 4).
- A production Docker setup (no auto-reload, no mounted source code) and pinned package versions.
- Decide whether user questions should appear in the logs (privacy).
