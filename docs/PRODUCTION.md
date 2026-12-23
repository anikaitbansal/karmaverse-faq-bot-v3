# Running the bot on a real server

This is a checklist for whoever puts the bot on a server for real users (M4 step 6). On a laptop nothing changes: keep using `docker-compose.yml` as in the README.

## 1. What runs

`docker-compose.prod.yml` starts three parts:

- **the backend** (the API the website and apps call);
- **Qdrant** (the PDF search database);
- **Redis** (limits, saved answers and the AI queue).

There is no chat screen: the Streamlit screen is only for testing.

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

How it differs from the laptop setup:

- the code is built into the image, so the bot changes only when it is rebuilt on purpose;
- every part restarts by itself if it stops or the server reboots;
- the test routes (`/debug`) are always off;
- which PDF is active is kept in its own storage, so it survives rebuilds.

## 2. `.env` on the server

Make it from `.env.example`, never copy a laptop `.env`.

- [ ] `GROQ_API_KEY` (or the `CHAT_`, `REWRITE_` and `STT_` lines for another provider): the company's paid account, not a personal free key.
- [ ] The AI plan's per-minute limits, so the queue matches the plan: `CHAT_REQUESTS_PER_MINUTE`, `CHAT_TOKENS_PER_MINUTE`, the same with `REWRITE_`, and `STT_REQUESTS_PER_MINUTE` (Groq: console.groq.com/settings/limits). The defaults are Groq's free limits, which would make the bot say "very busy" after about 3 questions a minute.
- [ ] `VOICE_DAILY_AUDIO_SECONDS` and `VOICE_DAILY_REQUESTS` raised to the plan's voice limits (the defaults are Groq's free ones).
- [ ] `ADMIN_KEY`: a new, long, random value, kept secret.
- [ ] `QUEUE_MAX_WAIT_SECONDS`: 30 by default; a shorter wait (for example 15) means users hear "very busy" sooner instead of waiting.
- [ ] `WEB_THREADS`: how many questions one backend works on at once (100 by default; see section 5). Re-check with the load test on the server.
- [ ] `REDIS_URL` if the team's Redis is used instead of the bot's own.
- [ ] The per-user limits (`USER_QUESTIONS_PER_DAY`, 30 by default, and the others) agreed with the team. `USER_DAILY_LIMITS=off` is ignored here (always on).
- [ ] `DEBUG_ROUTES` is ignored here (always off), so it needs no line.

## 3. In front of the backend

- [ ] The backend listens only on the server itself (`127.0.0.1:8000`). The server's HTTPS front (nginx, Caddy or a cloud load balancer) passes requests to it. Users never reach port 8000 directly.
- [ ] HTTPS only. Voice recordings and questions should never travel unencrypted.
- [ ] Allow request bodies up to 2 MB on the front for `/voice/transcribe`.
- [ ] Time-outs on the front of at least 60 seconds, since a question can wait up to 30 seconds in the AI queue.

## 4. After the first start

1. `docker compose -f docker-compose.prod.yml ps`: all three parts `running`, and the backend `healthy` after about a minute.
2. `docker compose -f docker-compose.prod.yml logs backend`: one `AI models in use:` line with the right models, and `Web threads: …`.
3. Upload and activate the FAQ PDF with the admin key (`POST /documents/upload`, then activate; see the README). The search database starts empty on a new server.
4. Ask a few questions through the website or app, including one voice question.

## 5. How many servers

In the M4 load test (16 Dec 2026, pretend AI, one backend copy on a laptop), the bot answered up to about 826 questions a minute with no errors, working on 100 questions at once (`WEB_THREADS=100`). With 100 people asking at the same moment the typical wait was 6.1 s and the slowest 7.1 s; with 50 people, 3.3 s and 4.1 s.

The paid Groq Developer plan allows about 89 questions a minute on the answer model, so the AI plan is the limit, not the bot. **Start with one server.**

A second backend copy is only needed if the AI plan is raised far beyond that, or the server turns out much slower than the laptop. All copies share Redis, so the limits, saved answers and AI queue stay correct with several copies behind one load balancer. To measure the server itself, run the load test there (docs/TESTING.md).

## 6. Updating the bot

1. Get the new code (`git pull`).
2. `docker compose -f docker-compose.prod.yml up -d --build`
3. Check the logs as in section 4.

Package versions are pinned in `requirements.txt`, so a rebuild installs the same versions as before; change them only on purpose and test after.
