# Architecture: KarmaVerse FAQ Bot

How the bot is built, how a question travels from the user to the AI model and back, and how the FAQ PDF becomes searchable.

---

## 1. The parts

The bot runs as three Docker containers, started together by `docker-compose.yml`:

| Container | What it does | Port | Code |
|---|---|---|---|
| `karmaverse-frontend` | The chat screen the user sees (Streamlit) | 8501 | `frontend/app.py` |
| `karmaverse-backend` | The API that answers questions and manages the FAQ PDF (FastAPI) | 8000 | `backend/` |
| `karmaverse-qdrant` | Vector database that stores the searchable pieces of the PDF (Qdrant 1.19.2) | 6333 | (Docker image) |

Outside services:
- **Groq** (cloud) runs the AI model, `openai/gpt-oss-20b` by default. The backend calls it twice per question.
- **The embedding model** `BAAI/bge-small-en-v1.5` turns text into numbers for searching. It runs **inside** the backend container (no internet call after the first download) and is cached in the `embedding_cache` Docker volume.

```
   Browser ──► Frontend (Streamlit, :8501) ──► Backend (FastAPI, :8000) ──► Groq (AI model, cloud)
                                                       │
                                                       ▼
                                          Qdrant (:6333) + embedding model
```

The answer and buttons travel back the same way.

Saved state:
- **Qdrant** (`qdrant_storage` volume): the indexed PDFs.
- **`data/document_settings.sqlite3`**: which PDF is currently active (one row).
- **The chat itself** lives only in the browser session; nothing is saved on the server.

---

## 2. How a question is answered

### In the frontend (`frontend/app.py`)

1. The user types a question (max 500 characters). The input box locks until the answer arrives.
2. The frontend asks the backend which PDF is active (`GET /documents`). If it changed since the last answer, the conversation is reset so old answers don't mix with the new PDF.
3. It sends `POST /chat` with the question, up to the last 20 successful messages (max 12,000 characters) as history, and the PDF the history belongs to.

### In the backend (`backend/rag_service.py`, `answer_from_active_pdf`)

1. **Check the request:** the question length, that a PDF is active, and that the history belongs to the active PDF (otherwise the history is ignored).
   - **Small talk first:** if the whole message is a greeting or small talk ("hi", "how are you?", "thanks", "bye"), `backend/small_talk.py` returns a fixed friendly reply straight away (status `answered`, no buttons). No PDF search and no Groq call. A greeting mixed with a real question goes through the normal steps below.
2. **Groq call 1, rewrite:** turn the latest message into one clear, standalone search question. It uses the conversation to resolve "it" or "them", fixes typos, translates Hindi or Hinglish, and maps casual words to KarmaVerse terms (for example "coins" becomes "KarmaCoins", "trash" becomes "waste pickup"). If this step fails, the bot searches with the user's own words.
3. **Search the PDF:** both the rewritten question and the original are turned into vectors and searched in Qdrant, filtered to the active PDF only. The best 5 pieces are kept.
4. **Match check:** pieces scoring below `RAG_MIN_SCORE` (default 0.50) are dropped. If none are left, the bot gives the fallback reply.
5. **Groq call 2, answer:** the model gets the question, the PDF pieces, the recent conversation and the list of allowed buttons. It must return structured JSON: an answer, exact quotes from the pieces as evidence, and up to 3 button IDs, or "fallback" if the pieces don't answer the question.
6. **Verify:** the answer is rejected (and replaced with the fallback) if it is empty or too long, contains a web link, has no evidence, or if **none** of its quotes can be found word for word in the PDF pieces. Quotes that can't be found are dropped.
7. **Buttons:** the button IDs the model chose are turned into labels and links from `data/navigation_routes.json`. If the model chose none, buttons are added for destinations the answer itself mentions (for example "daily quiz"). Max 3.
8. **Finishing touch** (`backend/answer_style.py`): after every check has passed, one topic emoji is added at the start (for example 🪙 coins, 🚚 pickups, 💰 wallet, 🎯 quiz, 🎁 referrals, 📞 support) and streak tier lines get their medal (🥉 Bronze to 👑 Royal). Only objects and symbols, never faces. Small-talk replies have their own (👋, 🌱, 🌿).
9. **Reply:** `{status, answer, navigation, active_document_id}`. The quotes (citations) are kept internal and not sent to the chat screen.

### Back in the frontend

The frontend checks the PDF didn't change while answering, shows the answer bubble and the buttons, and stores the exchange as history for the next question. Button links are `KARMAVERSE_WEB_URL` (https://karmaverse.earth) plus the page path.

### When something goes wrong

| Situation | What the user sees |
|---|---|
| No good match, unverifiable answer, or model said "fallback" | "Sorry, I couldn't find an answer…" with the support email and phone (normal reply, status `fallback`) |
| Groq unreachable, rate-limited or out of quota after 3 retries | Backend returns HTTP 503; frontend shows "busy right now…" with the support contact |
| Backend not running | Frontend shows "I can't reach the KarmaVerse assistant…" with the support contact |
| Question too long or empty | HTTP 422; frontend asks for 1-500 characters |

Failed exchanges are shown to the user but never sent back as history.

---

## 3. How the FAQ PDF becomes searchable

`POST /documents/upload` (`pdf_service.py` → `chunking_service.py` → `embedding_service.py` → `vector_store.py`):

1. **Check the file:** a real PDF (checked by its content, not its name), at most 10 MB and 100 pages, not password-protected, with readable text (scanned image-only PDFs are refused).
2. **Extract text** page by page.
3. **Split** each page into pieces of up to 1,000 characters, overlapping by 150. (The FAQ PDF is laid out with one question per page, so each page is one piece.)
4. **Embed** each piece with `bge-small-en-v1.5` (384 numbers per piece).
5. **Store** the pieces in the Qdrant collection `karmaverse_pdf_chunks`. They're marked "ready" only after all of them are saved, so a half-finished upload is never searched.

The `document_id` is a fingerprint (SHA-256) of the PDF's extracted text. Uploading the same PDF again changes nothing and returns `already_indexed` with the same ID.

`POST /documents/{document_id}/activate` makes that PDF the one the bot answers from. Only one PDF is active at a time; uploading alone does not activate it.

---

## 4. API reference

Interactive docs: http://localhost:8000/docs

| Method and path | Purpose |
|---|---|
| `GET /health` | Is the backend running? Returns `{"status": "healthy"}` |
| `POST /chat` | Ask a question (used by the chat screen) |
| `POST /documents/upload` | Upload and index a PDF (form field `file`) |
| `GET /documents` | List indexed PDFs (name, pieces, pages, which is active) |
| `POST /documents/{document_id}/activate` | Make a PDF the active one |
| `DELETE /documents/{document_id}` | Remove a PDF from the index |
| `POST /debug/retrieve` | Testing only: raw search results for a question |
| `POST /debug/answer` | Testing only: the full answer including quotes and the fallback reason |

`POST /chat` request:
```json
{
  "message": "How do I earn coins?",
  "history": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "history_document_id": "64-character document_id or null"
}
```

Response:
```json
{
  "status": "answered",
  "answer": "You can earn KarmaCoins by ...",
  "navigation": [
    {"route_id": "daily_quiz", "label": "Play Daily Quiz", "url": "/Quiz"}
  ],
  "active_document_id": "..."
}
```

`status` is `answered` or `fallback`; `navigation` has 0-3 buttons.

> The document and debug routes have **no login**. That's acceptable for local testing only (Docker publishes the ports to your own computer only). They must be protected or switched off before the bot is put online.

---

## 5. Navigation buttons

A button destination is currently defined in **three** places, which must match:

1. `data/navigation_routes.json`: the label and page path (e.g. `"/Quiz"`).
2. `ROUTE_DESCRIPTIONS` (and the allowed IDs in `GeneratedAnswer`) in `backend/rag_service.py`: what the model is told the destination is for.
3. `ROUTES` in `frontend/app.py`: the label and icon shown on the chat screen.

The model can only choose IDs from this list; anything else is ignored. Making this a single list is planned.

---

## 6. Settings

See [`.env.example`](../.env.example). Required: `GROQ_API_KEY`, `GROQ_MODEL`. Optional: `RAG_MIN_SCORE`, `GROQ_REASONING_EFFORT`, `SUPPORT_EMAIL`, `SUPPORT_PHONE`. `QDRANT_URL`, `API_URL` and `KARMAVERSE_WEB_URL` are set in `docker-compose.yml`.

Main limits in the code:

| Limit | Value | Where |
|---|---|---|
| Question length | 500 characters | `schemas.py`, `frontend/app.py` |
| History sent | last 20 messages, max 12,000 characters | `frontend/app.py`, `rag_service.py` |
| PDF pieces given to the model | 5 | `MAX_SOURCE_PASSAGES` |
| Buttons per answer | 3 | `MAX_NAVIGATION_ACTIONS` |
| Groq request | 60 s timeout, 3 automatic retries | `call_structured` |
| PDF upload | 10 MB, 100 pages | `pdf_service.py` |

---

## 7. Tech stack

Python 3.12, FastAPI + Uvicorn, Streamlit (1.66 or newer), Groq Python SDK, Qdrant 1.19 (`qdrant-client` 1.19.1), FastEmbed 0.8.1 with `BAAI/bge-small-en-v1.5`, pypdf 6.19, Docker Compose.

---

## 8. Before this goes online (not needed for local testing)

- Protect or remove the document and debug routes (admin key).
- Per-user and overall question limits, so the free Groq quota can't be used up by one person.
- Allow the website's address (CORS) if the website calls the API directly.
- A light "which PDF is active?" check instead of `GET /documents` on every question.
- A production Docker setup (no auto-reload, no mounted source code) and pinned package versions.
- Decide whether user questions should appear in the logs (privacy).
