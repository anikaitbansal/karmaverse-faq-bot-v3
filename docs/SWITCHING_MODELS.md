# Switching AI models

The bot uses AI for three jobs. Each can be moved to another model or provider by editing `.env`; no code changes are needed.

| Job | What it does | `.env` lines | Today |
|---|---|---|---|
| Answers | Writes the answer from the FAQ passages | `CHAT_` (or the older `GROQ_MODEL`) | Groq, `openai/gpt-oss-120b` |
| Rewrite | Turns the latest message into one clear search question (fixes typos, resolves "it", translates Hindi and Hinglish) | `REWRITE_` | Groq, `openai/gpt-oss-20b` |
| Voice | Turns a spoken question into text | `STT_` | Groq, `whisper-large-v3` |

All the code that talks to AI services is in `backend/llm_service.py` (answers and rewrite) and `call_speech_to_text` in `backend/voice_service.py`.

## How to switch

1. Edit the job's lines in `.env` (see the examples below and the "AI models" section of `.env.example`).
2. Restart the backend: `docker compose up -d --force-recreate backend`, then wait about 20 seconds.
3. Check it: `docker compose exec backend python tests/check_vague_questions.py --models`. This shows the provider and model for each job (keys are never shown, only whether one is set) and asks one follow-up question, so both text jobs are used once. The backend log also shows one `AI models in use:` line after every start.
4. Before using a new model for real, run all six test groups (see `docs/TESTING.md`). Each model words answers differently, so a switch is easy but quality must still be checked.

Saved answers from the old model are never reused after a switch (the model settings are part of the saved answers' fingerprint).

## The four lines of each job

| Line | Meaning |
|---|---|
| `_PROVIDER` | `groq`, or `openai_compatible` for any service that speaks the OpenAI format |
| `_API_KEY` | That service's key. Groq jobs use `GROQ_API_KEY` if this is missing |
| `_MODEL` | The model name exactly as the service lists it |
| `_BASE_URL` | The service's address (needed for `openai_compatible`) |

How missing lines are filled in:

- `CHAT_` lines fall back to `GROQ_API_KEY` and `GROQ_MODEL`.
- `REWRITE_` lines fall back to the `CHAT_` lines. On Groq the rewrite model defaults to `openai/gpt-oss-20b`; on any other provider it uses the answers model unless `REWRITE_MODEL` is set. `REWRITE_MODEL=same` uses the answers model for both.
- If the rewrite model is busy, out of quota, wrongly set up or replies badly, the answers model does the rewrite instead, so users never notice. The log says why.

## Examples

**Another Groq model** (same key): change `GROQ_MODEL` (answers), `REWRITE_MODEL` (rewrite) or `STT_MODEL` (voice).

**OpenAI** for the answers, rewrite and voice stay on Groq:

```
CHAT_PROVIDER=openai_compatible
CHAT_BASE_URL=https://api.openai.com/v1
CHAT_API_KEY=your_openai_key
CHAT_MODEL=gpt-5-nano
REWRITE_PROVIDER=groq
REWRITE_MODEL=openai/gpt-oss-20b
```

Without the two `REWRITE_` lines, the rewrite would also run on `gpt-5-nano`.

**Google Gemini:** `CHAT_PROVIDER=openai_compatible`, `CHAT_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`, a Gemini API key and a Gemini model name.

**OpenRouter** (many models behind one key): `CHAT_BASE_URL=https://openrouter.ai/api/v1`, an OpenRouter key and the model name as OpenRouter lists it.

**A rented GPU or own server** running vLLM or Ollama: `CHAT_BASE_URL=http://<server address>:8000/v1` (vLLM) or `http://<server address>:11434/v1` (Ollama; `http://host.docker.internal:11434/v1` when Ollama runs on the same computer as Docker). The key can be any text if the server doesn't check one, and the model name is the one the server was started with.

**Voice on OpenAI:**

```
STT_PROVIDER=openai_compatible
STT_BASE_URL=https://api.openai.com/v1
STT_API_KEY=your_openai_key
STT_MODEL=whisper-1
```

Newer OpenAI voice models (for example `gpt-4o-mini-transcribe`) don't give Whisper's per-word scores. The bot notices and switches to `STT_RESPONSE_FORMAT=json` by itself; two of the noise checks that use those scores are then skipped, and the loudness and voice-detector checks still run. Also raise `VOICE_DAILY_AUDIO_SECONDS` and `VOICE_DAILY_REQUESTS` to the new plan's limits, because the defaults are Groq's free limits.

**Claude:**

- For a quick quality comparison only: Claude's OpenAI-compatible address, `CHAT_BASE_URL=https://api.anthropic.com/v1/`, with a Claude Console API key and a Claude model name. Anthropic says this address is for testing and comparing models, not for production.
- For production use, a small code addition for Claude's own format is needed (not built yet), followed by all six test groups.
- Claude has no speech-to-text, so voice would stay on Groq or move elsewhere.

## Per-minute limits (the AI queue)

Each model has a queue that keeps it within the provider's per-minute limits (M4 step 4). After switching to a paid plan or another provider, set that plan's numbers: `CHAT_REQUESTS_PER_MINUTE` and `CHAT_TOKENS_PER_MINUTE`, the same with `REWRITE_`, and `STT_REQUESTS_PER_MINUTE`. Groq models default to Groq's free limits (10 requests and 8,000 tokens a minute). Other providers have no queue until numbers are set. The `--models` check shows the limits in use.

## Fine-tuning lines (usually not needed)

| Line | Default | Meaning |
|---|---|---|
| `CHAT_TEMPERATURE` | `0` | 0 gives the most predictable answers. `off` = not sent |
| `CHAT_REASONING_EFFORT` | `low` for gpt-oss models, otherwise not sent | How much a "thinking" model thinks. `low` is fastest and cheapest. `off` = not sent |
| `CHAT_OUTPUT_FORMAT` | `json_schema` | `json_object` for models without strict JSON support: the expected format is then written into the instructions, and every reply is still checked against it |
| `REWRITE_TEMPERATURE`, `REWRITE_REASONING_EFFORT`, `REWRITE_OUTPUT_FORMAT` | as `CHAT_` | The same for the rewrite |
| `STT_RESPONSE_FORMAT` | `verbose_json` | `json` for voice models without per-word scores |

**Self-adjusting:** if a model rejects temperature, reasoning effort, strict JSON output, the `max_completion_tokens` setting or `verbose_json` (an HTTP 400 error that names it), the bot leaves that part out for that model, tries again and writes one log line such as `model gpt-5-nano did not accept temperature; adjusted for this model until the backend restarts`. The `--models` check shows these under "adjusted". Setting the matching line in `.env` (for example `CHAT_TEMPERATURE=off`) skips the failed first try after each restart.

## What to compare in the model meeting

- **Quality:** all six test groups (pass count, and reading the answers).
- **Speed:** the `time:` lines and the average the test script prints.
- **Tokens and cost:** the `tokens:` lines (in, cached, out) times the provider's prices.
- **Limits:** the provider's requests and tokens per minute and per day, which decide how many users can ask at once.
