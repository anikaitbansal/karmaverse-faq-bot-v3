# KarmaVerse FAQ Bot

A chatbot that answers questions about the KarmaVerse app (KarmaCoins, waste pickups, the daily eco-quiz, referrals, the wallet and more). It answers **only from the FAQ PDF you upload**, checks every answer against that PDF before showing it, and adds buttons that open the matching KarmaVerse page (Wallet, Schedule Pickup, Daily Quiz and so on).

If it can't find a verified answer, it says so and gives the KarmaVerse support email and phone number instead of guessing.

> This is a test build that runs on your own computer. It is not connected to the KarmaVerse app or website.

---

## 1. What you need

| What | Where to get it |
|---|---|
| **Docker Desktop** (Windows or Mac), or Docker Engine with Compose (Linux) | https://www.docker.com/products/docker-desktop |
| **A free Groq API key** (the AI model service the bot uses) | Sign up at https://console.groq.com and create a key under **API Keys** |
| **The FAQ PDF**, `KarmaVerse_User_FAQ.pdf` | Sent to you separately |
| Free ports **8000**, **8501** and **6333** on your computer | Close anything else using them |

About 3 GB of free disk space is enough (Docker images plus the search model).

---

## 2. Set up (once)

All commands are run in a terminal **inside this project folder** (the folder that contains `docker-compose.yml`).

**Step 1. Create your settings file.** Copy `.env.example` to a new file called `.env`:

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
```
```bash
# Mac / Linux
cp .env.example .env
```

**Step 2. Add your Groq key.** Open `.env` in any text editor and replace `your_groq_api_key_here` with your own key. Leave the other lines as they are. Never share your `.env` file.

**Step 3. Start the bot.** Make sure Docker Desktop is running, then:

```bash
docker compose up -d --build
```

The first time takes a few minutes while Docker downloads and installs everything. When it finishes, check that all three parts are running:

```bash
docker compose ps
```

You should see `karmaverse-backend`, `karmaverse-frontend` and `karmaverse-qdrant` with status **Up**.

---

## 3. Load the FAQ PDF (once)

The bot has no knowledge until you upload and activate the FAQ PDF.

### Option A: in your browser (easiest)

1. Open **http://localhost:8000/docs**
2. Find **POST /documents/upload**, click **Try it out**, choose `KarmaVerse_User_FAQ.pdf`, and click **Execute**.
   The first upload can take a minute, because the bot downloads its search model.
3. In the response, copy the value of **`document_id`** (a long string of letters and numbers).
4. Find **POST /documents/{document_id}/activate**, click **Try it out**, paste the `document_id`, and click **Execute**.
   The response should say `"status": "activated"`.

### Option B: from the terminal

Run this in the folder where you saved the PDF:

```powershell
# Windows (PowerShell): note it is curl.exe, not curl
curl.exe -F "file=@KarmaVerse_User_FAQ.pdf" http://localhost:8000/documents/upload
```
```bash
# Mac / Linux
curl -F "file=@KarmaVerse_User_FAQ.pdf" http://localhost:8000/documents/upload
```

Copy the `document_id` from the reply, then activate it:

```bash
curl.exe -X POST http://localhost:8000/documents/PASTE_DOCUMENT_ID_HERE/activate
```
(On Mac / Linux use `curl` instead of `curl.exe`.)

The PDF stays loaded and active after restarts. You only do this again if you receive a new version of the PDF.

---

## 4. Use the bot

Open **http://localhost:8501** in your browser and type a question. Some to try:

- How do I earn KarmaCoins?
- How many questions are in the daily quiz?
- When can I cash out my coins?
- coins kaise milte hain
- How do I schedule a pickup?

Things to know:
- **New chat** (top right) clears the conversation.
- **Dark mode** switches the theme.
- The buttons under an answer open the real KarmaVerse website (https://karmaverse.earth). You may need to log in there.
- Each question takes a few seconds, because the bot makes two calls to the AI model and checks the answer.

How to test the bot properly, and what isn't built yet, is in [`docs/TESTING.md`](docs/TESTING.md).

---

## 5. Stop, start and logs

| What you want | Command |
|---|---|
| Stop the bot | `docker compose down` |
| Start it again | `docker compose up -d` |
| See the backend's recent log | `docker compose logs backend --tail 50` |
| See the chat screen's recent log | `docker compose logs frontend --tail 50` |
| Check it is running | `docker compose ps`, or open http://localhost:8000/health |
| Start completely fresh (removes the uploaded PDF and downloaded search model) | `docker compose down -v`, then repeat sections 2 (step 3) and 3 |

---

## 6. Common problems

| What you see | What it means and what to do |
|---|---|
| "The KarmaVerse assistant is busy right now…" | Your free Groq quota is used up (about 40-50 questions per day per key), or Groq is briefly down. Wait and try later, or use another Groq key. Check the cause with `docker compose logs backend --tail 50` and look for `Groq error` (status 429 = quota or rate limit). |
| "Sorry, I couldn't find an answer to that in the KarmaVerse help guide…" | The bot found nothing in the FAQ PDF that answers the question. This is expected for off-topic questions. If it happens for every question, the PDF may not be uploaded and activated (section 3). |
| "I can't reach the KarmaVerse assistant right now" | The backend isn't running. Run `docker compose ps` and `docker compose up -d`. |
| `port is already allocated` when starting | Another program is using port 8000, 8501 or 6333. Close it, or stop other Docker projects, then start again. |
| The first upload or first question is very slow | Normal: the search model (about 130 MB) downloads once and is then kept. |
| `GROQ_API_KEY or GROQ_MODEL is missing` in the backend log | `.env` is missing, misnamed or empty. It must be called exactly `.env` and sit next to `docker-compose.yml`. After fixing it, run `docker compose up -d`. |

---

## 7. What's in this folder

| Path | What it is |
|---|---|
| `backend/` | The bot's API (FastAPI): reads the PDF, searches it, asks the AI model and checks the answer |
| `backend/main.py` | API routes: `/chat`, `/documents/...`, `/health` |
| `backend/rag_service.py` | The answering pipeline and the instructions given to the AI model |
| `backend/pdf_service.py`, `chunking_service.py`, `embedding_service.py`, `vector_store.py`, `document_service.py`, `retrieval_service.py` | Reading, splitting, indexing and searching the PDF; tracking which PDF is active |
| `frontend/app.py` | The chat screen (Streamlit) |
| `data/navigation_routes.json` | The pages the bot's buttons can open, with their labels and paths |
| `tests/check_vague_questions.py` | Test script that asks the bot a set of questions and reports pass or fail |
| `.streamlit/config.toml` | Chat screen theme settings |
| `docker-compose.yml`, `Dockerfile`, `requirements.txt` | How Docker builds and runs the three parts |
| `.env.example` | Template for your `.env` settings file |
| `docs/` | Testing guide and architecture notes |

The bot runs as three Docker containers: **frontend** (chat screen, port 8501), **backend** (API, port 8000) and **qdrant** (the database that stores the searchable PDF, port 6333). All three are only reachable from your own computer.
