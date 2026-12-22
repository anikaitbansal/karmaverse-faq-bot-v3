# Voice questions: integration guide for the website and apps

How the KarmaVerse website and the Android and iOS apps add voice questions and read-aloud to the FAQ bot. The bot's own test screen (`frontend/app.py`) already does all of this; this guide describes the same behaviour for the website and apps.

The bot is a separate service. The website and apps only call its API over HTTPS and get JSON back; no bot code runs in them.

> **Not ready for public use yet.** Before the website or apps call the bot directly, the bot needs an app key, HTTPS and the website's address allowed (CORS). These are planned, see `ARCHITECTURE.md` section 9. Until then, use this guide to build and test against a local bot.

---

## 1. The flow

A voice question takes two calls, so the user sees the words the bot heard before the answer:

```
 Mic tap ─► record (1-30 s) ─► POST /voice/transcribe ─► show the heard words as the user's message
                                                         │
                                                         ▼
                              POST /chat (heard words + same user_id) ─► show the answer ─► read it aloud
```

1. **Record** the question (section 3).
2. **`POST /voice/transcribe`** with the recording. You get the heard words back.
3. **Show the heard words** as the user's message (we mark it "You · spoken").
4. **`POST /chat`** with those words, exactly like a typed question, plus the same `user_id`.
5. **Show the answer**, and **read `speech` aloud** (section 4).

If step 2 is refused, show the refusal message as the bot's reply and read its `speech` aloud (section 5). Don't call `/chat`.

---

## 2. The anonymous user ID

Each device keeps one random ID, used by the bot's per-user limits (M3): one question at a time, 2 seconds after an answer, 6 questions and 6 recordings a minute, 30 questions a day typed and spoken together, and 45 recordings a day (India time).

At integration this anonymous ID is replaced by the user's account, taken from the verified login token on the bot's side (the method is still to be agreed with the team). Until then, use the anonymous ID below.

- **Format:** 8 to 64 characters, only letters, digits, `-` and `_`. For example `app-3f9c2a…` or `web-…` plus a random UUID without dashes.
- **Keep it:** in local storage on the website, and in secure or async storage in the apps. Make a new one only if none is stored.
- **It identifies nobody.** Don't use the user's account ID, phone or email. The bot logs only an 8-character fingerprint of it.
- **Send it:** in the `X-User-Id` header to `/voice/transcribe`, and as `user_id` to `/chat`. **`user_id` is required on `/chat`** (without it: `400 missing_user_id`). Sending it to `/chat` is also what unlocks the mic for the user's next voice question.
- **Request size:** `/chat` refuses requests over 128 KB (`413 request_too_large`) and earlier chat over 12,000 characters in total (422). Send at most the last 20 messages.

---

## 3. Recording

| | Website | Apps (Expo SDK 54, React Native, TypeScript) |
|---|---|---|
| Library | The browser's `MediaRecorder` (free, built in) | `expo-audio` (already in the app) |
| Format it gives | Chrome and Edge: WebM (Opus). Firefox: OGG (Opus). Safari: MP4/M4A (AAC) | M4A (AAC) on Android and iOS |
| Accepted by the bot | WAV, WebM, OGG, M4A, judged by the file's content | Same |
| Suggested settings | Mono; the browser's default rate is fine | Mono, 16 kHz, AAC, about 32-64 kbps |

Rules (decided 8 Dec 2026):
- **Length:** 1 to 30 seconds. Stop the recording by itself at 30 seconds if the library allows. Check the length before sending: under 1 s, show message 1 without calling the bot; over 30 s, show message 2. The bot checks again, with a small margin to 31 s.
- **Size:** at most 2 MB. 30 seconds of compressed audio is far below this.
- **Send the file's bytes as the request body**, not as a form upload. For example:
  - **Website:** `fetch(url, {method: "POST", body: blob})`.
  - **Apps:** `expo-file-system`'s binary upload. Check the exact call for the app's Expo version.
- **The mic is locked** from sending until the answer (or refusal) is shown. One question at a time.
- **Tapping the mic stops any reply that is being read aloud.**

Website example:

```ts
const response = await fetch(`${BOT_URL}/voice/transcribe`, {
  method: "POST",
  headers: { "X-User-Id": userId },
  body: recordingBlob,                 // the Blob from MediaRecorder
});
const data = await response.json();
if (response.ok) {
  showUserMessage(data.text, { spoken: true });
  askChat(data.text);                  // POST /chat with user_id: userId
} else {
  showBotMessage(data.detail.message, { error: true });
  speak(data.detail.speech);
}
```

---

## 4. Reading replies aloud

Every `/chat` reply has a `speech` field: the answer written the way it should be spoken.
- **Taken out:** emojis and list marks.
- **Money and weights:** "₹10" becomes "10 rupees", "kg" becomes "kilograms".
- **Contact details:** the phone number is read digit by digit in groups, and the email as "info at karmaverse dot earth".

**Always read `speech`, never `answer`.** Don't clean the text yourself, so every screen says exactly the same thing.

| | Website | Apps |
|---|---|---|
| Library | The browser's `speechSynthesis` (free, built in) | `expo-speech` (already in the app) |
| Voice order (decided 8 Dec 2026) | Indian English (`en-IN`), then British (`en-GB`), then American (`en-US`), then any English. Within a language, the device's default voice | Same, from `Speech.getAvailableVoicesAsync()` |
| Speed | Normal (rate 1) | Normal |

**When to read (decided 8 Dec 2026):**
- **Read automatically:** the answer to a **spoken** question, and the refusal message after a spoken question.
- **Don't read automatically:** answers to **typed** questions. A sudden voice would surprise someone typing, for example in an office or on a bus.
- **Stop at once:** when the user taps the mic, sends a new question or starts a new chat.

**Listen/Stop button (decided 8 Dec 2026):**
- **Where:** one small button under every bot reply (answers, greetings and the fallback reply), above the navigation buttons.
- **Labels:** it shows **Listen**, changes to **Stop** while that reply is being read, and Listen again replays it from the start.
- **One at a time:** only one reply speaks at a time. Listen on another reply stops the current one.

Website notes:
- **Autoplay:** browsers only allow sound after the user has tapped the page. The mic tap counts, so automatic reading after a spoken question works.
- **Chrome cuts off long readings** after about 15 seconds. Read a few sentences at a time (our screen splits at sentence ends into pieces of up to about 200 characters).
- **Voices load late** in some browsers: call `speechSynthesis.getVoices()` again in `onvoiceschanged`.

---

## 5. Refusals and messages

`/voice/transcribe` refusals come back as `{"detail": {"code", "message", "speech"}}`. Show `message`, read `speech`. The codes stay the same, so a screen may use its own wording if it ever needs to.

| # | Code | HTTP | Message |
|---|---|---|---|
| 1 | `too_short`, `no_speech` | 422 | I didn't catch that. Please tap the mic and try again. |
| 2 | `too_long` | 413 | That was longer than 30 seconds. Please ask your question again in a shorter way. |
| 3 | `too_large` (413), `unsupported_format` (415), `bad_audio` (422), `missing_user_id` (400) | | Sorry, I couldn't use that recording. Please try again, or type your question. |
| 5 | `voice_busy` | 503 | Voice questions are busy right now. Please try again in a minute, or type your question. For further guidance, please contact the KarmaVerse team at info@karmaverse.earth or call +91 99071 91928. |
| 6 | `voice_daily_limit` | 503 | Voice questions are taking a break for today. Please type your question instead. |
| 7 | `wait_for_answer` | 409 | Please wait for the answer to your last question. |
| 8 | `too_fast` | 429 | You're asking very quickly. Please wait a few seconds and try again. |
| 9 | `daily_limit` | 429 | You've reached today's limit of questions. Please come back tomorrow. |

`no_speech` covers silence, background noise, tapping, mumbling and the phrases Whisper is known to invent from noise. Most of these are refused before any quota is used.

**Message 4, the microphone is blocked**, never reaches the bot. Each screen shows it itself:
- **Website:** "Please allow the microphone for this site to ask by voice, or type your question."
- **Apps:** "Please allow microphone access for KarmaVerse in your phone's settings to ask by voice, or type your question."

`/chat` refuses in the same `{"detail": {"code", "message", "speech"}}` shape for these codes, so the same handling works for typed questions:

| Code | HTTP | Message |
|---|---|---|
| `missing_user_id` | 400 | Sorry, I couldn't send that. Please refresh the page and try again. |
| `wait_for_answer` | 409 | Please wait for the answer to your last question. |
| `too_fast` | 429 | You're asking very quickly. Please wait a few seconds and try again. |
| `daily_limit` | 429 | You've reached today's limit of questions. Please come back tomorrow. |
| `request_too_large` | 413 | Sorry, that message is too long to send. |

For other `/chat` errors (503 and 502, whose `detail` is plain text) the existing messages stay as they are ("The KarmaVerse assistant is busy right now…" with the support contact). Show `detail.message` whenever `detail` is an object with a `message`.

---

## 6. What to expect from speech-to-text

- **Language:** questions can be English, Hinglish or Hindi. The heard words always come back in English letters. A Hinglish question may come back translated into English rather than word for word; this was accepted on 10 Dec 2026, and the answer is the same. Answers are always in English.
- **Background speech:** a TV or other people talking may be heard as a question. The bot then gives its fallback reply rather than an answer.
- **Privacy:** the recording goes to the bot, then to the speech-to-text provider (Groq by default), and is dropped. Nothing is stored, and the logs never contain the recording or the heard words.

---

## 7. Checklist before release

- [ ] **User ID:** a random anonymous ID is stored once per device and sent with both calls (required on `/chat`).
- [ ] **Limit messages:** `detail.message` shown (and `speech` read after a spoken question) for 400, 409, 413 and 429 from both calls.
- [ ] **Recording:** 1-30 s, stops at 30 s, length checked before sending, sent as the raw body.
- [ ] **Heard words:** shown as the user's message before the answer.
- [ ] **Auto-read:** after spoken questions only; reading stops on mic tap, new question and new chat.
- [ ] **Listen/Stop:** under every bot reply, one speaking at a time.
- [ ] **Voice order:** Indian English, then British, then American, at normal speed.
- [ ] **Refusals:** shown and read aloud; message 4 in the screen's own wording.
- [ ] **Mic lock:** the mic is locked until the answer is shown.
- [ ] **Going online:** the bot's app key, HTTPS and CORS are in place (`ARCHITECTURE.md` section 9).
