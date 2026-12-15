"""Voice questions (M2): check a recording, turn it into text, and make
replies ready to be read aloud.

Flow for a spoken question (two steps, decided 8 Dec 2026):
1. The screen sends the recording to POST /voice/transcribe. This file
   checks it and sends it to speech-to-text (Groq Whisper by default).
   The heard words come back.
2. The screen sends those words to the normal POST /chat, exactly like
   a typed question.

Checks on every recording, cheapest first, so most bad recordings are
refused without using any quota:
- the user ID is present, and the user has no unanswered voice question;
- the whole bot has not used 90% of the day's free voice allowance;
- the file is at most 2 MB (checked while reading, in main.py);
- it is WAV, WebM, OGG or M4A, judged by its first bytes, not its name;
- it decodes (PyAV), lasts 1 to 30 seconds (31 with the margin),
  and is not silent.
After speech-to-text: Whisper's own "no speech" report and a list of
phrases Whisper is known to invent from near-silence.

Privacy: the recording is kept in memory for this one request only. It
is never written to disk, and only the heard words are returned.

The speech-to-text provider is set in .env (STT_PROVIDER, STT_MODEL,
STT_API_KEY, STT_BASE_URL, STT_RESPONSE_FORMAT); see llm_service.py.
Nothing else in the bot talks to the speech provider. With
STT_RESPONSE_FORMAT=json (for models that don't give per-part scores),
the checks below that use Whisper's own scores are skipped; the loudness
and voice checks still run.

The per-user locks and limits are in backend/limits.py. They and the
daily voice allowance are kept in the shared store (Redis) since M3, so
every copy of the bot shares them and a restart doesn't reset them.
"""

import io
import logging
import os
import re
import wave
from dataclasses import dataclass
from datetime import datetime, timezone

import av
import numpy as np
import webrtcvad

from backend import ai_queue
from backend.llm_service import (
    API_ERRORS,
    STATUS_ERRORS,
    GenerationUnavailableError,
    has_learned,
    learn,
    make_client,
    provider_label,
    provider_settings,
    role_option,
)
from backend.limits import (
    LIMIT_ERRORS,
    LimitError,
    recording_failed,
    recording_heard,
    short_id,
    start_recording,
    store,
)


logger = logging.getLogger(__name__)

# Uvicorn only prints its own INFO lines, so this file prints its voice
# log lines (safeguard 9) itself.
logger.setLevel(logging.INFO)

if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("%(levelname)s:     %(name)s: %(message)s")
    )
    logger.addHandler(_handler)
    logger.propagate = False


def env_number(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        logger.warning("%s is not a number; using %s", name, default)
        return float(default)


# --- Limits (decided 8 Dec 2026) -------------------------------------------

MAX_AUDIO_BYTES = 2 * 1024 * 1024
MIN_SECONDS = 1.0
MAX_SECONDS = 30.0
# A recording that runs a fraction over 30 seconds is still accepted.
MAX_SECONDS_WITH_MARGIN = 31.0
MAX_TRANSCRIPT_CHARS = 500
WHISPER_TIMEOUT_SECONDS = 30
WHISPER_RETRIES = 2

# Groq's free daily voice limits for whisper-large-v3, as shown on the
# account's limits page (console.groq.com/settings/limits, 14 Dec 2026;
# earlier taken from Groq's general docs as 28,800 s and 2,000), and the
# share of them after which voice pauses for the day (safeguard 8). Groq
# bills at least 10 seconds for every request, so short questions count
# as 10. On a paid plan, set the plan's numbers in .env.
DAILY_AUDIO_SECONDS = env_number("VOICE_DAILY_AUDIO_SECONDS", 7200)
DAILY_REQUESTS = env_number("VOICE_DAILY_REQUESTS", 100)
DAILY_GUARD_SHARE = env_number("VOICE_DAILY_GUARD_PERCENT", 90) / 100
MIN_BILLED_SECONDS = 10.0

# A user with more voice questions than this in a day is flagged in the
# log as unusual (safeguard 9). Nothing is blocked.
USER_FLAG_PER_DAY = int(env_number("VOICE_USER_FLAG_PER_DAY", 50))

# Silence and noise levels. To be tuned in M2 testing with real
# recordings, so they can be changed in .env without a code change.
# Loudness is in dBFS: 0 is the loudest possible, -60 is near silence.
SPEECH_DBFS = env_number("VOICE_SPEECH_DBFS", -45)
MIN_LOUD_SECONDS = env_number("VOICE_MIN_LOUD_SECONDS", 0.25)
NO_SPEECH_PROB = env_number("VOICE_NO_SPEECH_PROB", 0.6)

# Speech detector (decided 10 Dec 2026, option B): WebRTC's voice detector
# checks for a human voice before Whisper, so noise uses no quota.
# Level 0 (lenient) to 3 (strict). A recording needs one stretch of voice
# at least this long; taps and clicks are shorter.
VAD_LEVEL = int(env_number("VOICE_VAD_LEVEL", 2))
MIN_VOICE_RUN_SECONDS = env_number("VOICE_MIN_VOICE_RUN_SECONDS", 0.3)

# Whisper's average word confidence (log scale, 0 = certain). In the
# 10 Dec tests, invented text scored -0.98 and -1.51; real questions
# scored -0.16 to -0.28. Below this limit: "I didn't catch that".
MIN_WORD_CONFIDENCE = env_number("VOICE_MIN_WORD_CONFIDENCE", -0.8)
INVENTED_PHRASE_NO_SPEECH_PROB = env_number(
    "VOICE_INVENTED_PHRASE_NO_SPEECH_PROB", 0.3
)


# Whisper is always told the speech is English (decided 10 Dec 2026).
# Left to guess, it wrote Hinglish in Urdu script. Told "English", it
# writes Hinglish in English letters, which the bot already handles.
WHISPER_LANGUAGE = "en"

# Whisper's word hint: the app's own words only. The Hinglish example
# sentences were removed on 10 Dec 2026: with no words to hear, Whisper
# copied them ("Ek kg jeans."), and "always English" now does their job.
WORD_HINT = (
    "KarmaVerse, KarmaCoins, pickup, kabadi, quiz, streak, wallet, KYC, "
    "e-waste, kg, kilo."
)

# Phrases Whisper is known to invent from silence or noise. Dropped only
# when Whisper itself is unsure there was speech, so a real, clearly
# spoken "thank you" still gets the normal small-talk reply.
INVENTED_PHRASES = {
    "thank you", "thank you very much", "thanks", "thank you so much",
    "thanks for watching", "thank you for watching",
    "thanks for watching and see you next time",
    "please subscribe", "subscribe", "like and subscribe",
    "bye", "bye bye", "you", "so", "okay", "oh",
    "music", "applause", "silence",
    "dhanyavaad", "dhanyawad", "shukriya",
}


# --- Messages and error codes (subtopic 6) ---------------------------------

SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "info@karmaverse.earth")
SUPPORT_PHONE = os.getenv("SUPPORT_PHONE", "+91 99071 91928")

MSG_DIDNT_CATCH = "I didn't catch that. Please tap the mic and try again."
MSG_TOO_LONG = (
    "That was longer than 30 seconds. Please ask your question again "
    "in a shorter way."
)
MSG_UNUSABLE = (
    "Sorry, I couldn't use that recording. Please try again, or type "
    "your question."
)
MSG_BUSY = (
    "Voice questions are busy right now. Please try again in a minute, "
    "or type your question. For further guidance, please contact the "
    f"KarmaVerse team at {SUPPORT_EMAIL} or call {SUPPORT_PHONE}."
)
MSG_DAILY_LIMIT = (
    "Voice questions are taking a break for today. Please type your "
    "question instead."
)

# code: (HTTP status, message shown and read to the user)
VOICE_ERRORS = {
    "too_short": (422, MSG_DIDNT_CATCH),
    "no_speech": (422, MSG_DIDNT_CATCH),
    "too_long": (413, MSG_TOO_LONG),
    "too_large": (413, MSG_UNUSABLE),
    "unsupported_format": (415, MSG_UNUSABLE),
    "bad_audio": (422, MSG_UNUSABLE),
    "missing_user_id": (400, MSG_UNUSABLE),
    # Per-user limits (M3): message 7 "Please wait for the answer...",
    # message 8 "You're asking very quickly..." and the daily limit.
    "wait_for_answer": LIMIT_ERRORS["wait_for_answer"],
    "too_fast": LIMIT_ERRORS["too_fast"],
    "daily_limit": LIMIT_ERRORS["daily_limit"],
    "voice_daily_limit": (503, MSG_DAILY_LIMIT),
    "voice_busy": (503, MSG_BUSY),
}


class VoiceError(Exception):
    """A refusal with a code the website and apps can rely on."""

    def __init__(self, code: str, log_detail: str = ""):
        super().__init__(code)
        self.code = code
        self.status, self.message = VOICE_ERRORS[code]
        self.log_detail = log_detail

    def public(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "speech": speech_text(self.message),
        }


# --- Safeguard 8: the whole bot's daily voice allowance ------------------
# Kept in the shared store (Redis) since M3, so every copy of the bot counts
# the same allowance and a restart doesn't reset it. Days follow UTC, like
# Groq's limits. Safeguard 4 (one unanswered voice question per user) and
# the per-user limits are in backend/limits.py.

def voice_day_key() -> str:
    return "voice_day:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")


def check_daily_voice_allowance() -> None:
    used_seconds = float(store.get(voice_day_key() + ":seconds") or 0)
    used_requests = float(store.get(voice_day_key() + ":requests") or 0)

    if (
        used_seconds >= DAILY_AUDIO_SECONDS * DAILY_GUARD_SHARE
        or used_requests >= DAILY_REQUESTS * DAILY_GUARD_SHARE
    ):
        raise VoiceError(
            "voice_daily_limit",
            f"used {used_seconds:.0f} s in {used_requests:.0f} requests",
        )


def reserve_voice_allowance(seconds: float) -> None:
    # Counted before the call, so two calls at once can't both slip under
    # the limit. A failed call still counts: Groq may bill it.
    store.add(voice_day_key() + ":seconds", max(seconds, MIN_BILLED_SECONDS), 2 * 86400)
    store.add(voice_day_key() + ":requests", 1, 2 * 86400)


def log_voice(
    user_id: str | None,
    result: str,
    size: int,
    audio_format: str | None = None,
    seconds: float | None = None,
    detail: str = "",
) -> None:
    logger.info(
        "Voice: user=%s result=%s format=%s seconds=%s bytes=%d%s",
        short_id(user_id),
        result,
        audio_format or "-",
        f"{seconds:.1f}" if seconds is not None else "-",
        size,
        f" ({detail})" if detail else "",
    )


# --- Audio checks -----------------------------------------------------------

# Our format name: (PyAV demuxer, file name sent to speech-to-text)
FORMATS = {
    "wav": "wav",
    "webm": "matroska",
    "ogg": "ogg",
    "m4a": "mov",
}


def detect_format(data: bytes) -> str | None:
    """Judge the format from the file's first bytes, never its name."""
    head = data[:64]

    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"

    if head[:4] == b"\x1a\x45\xdf\xa3" and b"webm" in head:
        return "webm"

    if head[:4] == b"OggS":
        return "ogg"

    if head[4:8] == b"ftyp":
        # MP4 audio (M4A). Android's old 3GP files use the same box but
        # their brand starts with "3g"; Whisper can't read their AMR
        # audio, so they are refused.
        if head[8:10] == b"3g":
            return None
        return "m4a"

    return None


@dataclass
class AudioInfo:
    seconds: float
    loud_seconds: float
    voice_seconds: float
    wav_16k: bytes


def longest_voice_run(samples: "np.ndarray", rate: int) -> float:
    """Seconds of the longest unbroken stretch the speech detector marks
    as a human voice (30 ms steps)."""
    detector = webrtcvad.Vad(min(max(VAD_LEVEL, 0), 3))
    step = int(rate * 0.03)
    longest = 0
    current = 0

    for start in range(0, samples.size - step + 1, step):
        frame = samples[start:start + step].tobytes()

        if detector.is_speech(frame, rate):
            current += 1
            longest = max(longest, current)
        else:
            current = 0

    return longest * 0.03


def decode_audio(data: bytes, audio_format: str) -> AudioInfo:
    """Decode to 16 kHz mono (what Whisper uses anyway), measure the
    length and how much of it is loud enough to be speech, and keep a
    16 kHz WAV copy in memory to send to speech-to-text."""
    rate = 16000
    max_samples = int(MAX_SECONDS_WITH_MARGIN * rate) + 1
    chunks = []
    total = 0

    try:
        with av.open(
            io.BytesIO(data),
            format=FORMATS[audio_format],
        ) as container:
            if not container.streams.audio:
                raise VoiceError("bad_audio", "no audio track")

            stream = container.streams.audio[0]
            resampler = av.AudioResampler(
                format="s16",
                layout="mono",
                rate=rate,
            )

            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    samples = out.to_ndarray().reshape(-1)
                    chunks.append(samples)
                    total += samples.size

                # Stop decoding as soon as it is clearly too long.
                if total > max_samples:
                    raise VoiceError("too_long", "over 31 s")

            for out in resampler.resample(None):
                samples = out.to_ndarray().reshape(-1)
                chunks.append(samples)
                total += samples.size

    except VoiceError:
        raise

    except (av.FFmpegError, ValueError, IndexError, MemoryError) as error:
        raise VoiceError("bad_audio", f"decode failed: {error}") from None

    if total > max_samples:
        raise VoiceError("too_long", "over 31 s")

    if total == 0:
        raise VoiceError("bad_audio", "no samples")

    samples = np.concatenate(chunks).astype(np.int16)
    seconds = samples.size / rate

    # Loudness of each 30 ms window, in dBFS.
    window = int(0.03 * rate)
    usable = samples[: samples.size - samples.size % window]

    if usable.size:
        frames = usable.reshape(-1, window).astype(np.float64) / 32768.0
        rms = np.sqrt(np.mean(frames ** 2, axis=1))
        dbfs = 20 * np.log10(np.maximum(rms, 1e-10))
        loud_seconds = float(np.sum(dbfs > SPEECH_DBFS)) * 0.03
    else:
        loud_seconds = 0.0

    buffer = io.BytesIO()

    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(samples.tobytes())

    return AudioInfo(
        seconds=seconds,
        loud_seconds=loud_seconds,
        voice_seconds=longest_voice_run(samples, rate),
        wav_16k=buffer.getvalue(),
    )


# --- Speech to text ---------------------------------------------------------

def as_dict(result) -> dict:
    if isinstance(result, dict):
        return result

    if hasattr(result, "model_dump"):
        return result.model_dump()

    return {"text": getattr(result, "text", "") or ""}


def call_speech_to_text(wav_16k: bytes) -> dict:
    try:
        settings = provider_settings("stt")
    except GenerationUnavailableError as error:
        logger.error("Speech-to-text settings problem: %s", error)
        raise VoiceError("voice_busy", "settings") from None

    # M4 step 4: wait for the voice model's turn (backend/ai_queue.py).
    try:
        ai_queue.wait_for_turn(
            settings,
            ai_queue.limits_for(settings, role_option),
            0,
            ai_queue.max_wait_seconds(),
        )
    except ai_queue.QueueFull:
        raise VoiceError("voice_busy", "queue full") from None

    client = make_client(
        settings,
        timeout=WHISPER_TIMEOUT_SECONDS,
        max_retries=WHISPER_RETRIES,
    )

    response_format = (
        role_option("stt", "RESPONSE_FORMAT") or "verbose_json"
    ).lower()

    # A model that rejects verbose_json (HTTP 400 naming it) is asked for
    # plain json from then on; see "Self-adjusting" in llm_service.py.
    for attempt in range(2):
        if has_learned(settings, "json"):
            response_format = "json"

        try:
            result = client.audio.transcriptions.create(
                model=settings["model"],
                file=("question.wav", wav_16k, "audio/wav"),
                prompt=WORD_HINT,
                language=WHISPER_LANGUAGE,
                response_format=response_format,
                temperature=0,
            )
            break

        except STATUS_ERRORS as error:
            body = ""
            try:
                body = error.response.text[:300]
            except Exception:
                pass
            logger.warning(
                "%s speech-to-text error: status=%s model=%s body=%s",
                provider_label(settings),
                error.status_code,
                settings["model"],
                body,
            )

            if (
                attempt == 0
                and error.status_code in (400, 422)
                and response_format != "json"
                and ("verbose_json" in body or "response_format" in body)
            ):
                learn(settings, "json", "verbose_json", "STT_RESPONSE_FORMAT=json")
                continue

            raise VoiceError(
                "voice_busy", f"HTTP {error.status_code}"
            ) from None

        except API_ERRORS as error:
            logger.warning(
                "%s speech-to-text unreachable or timed out: %s",
                provider_label(settings),
                error,
            )
            raise VoiceError("voice_busy", "unreachable") from None

    return as_dict(result)


def comparable(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def heard_words(result: dict) -> str:
    """The heard words, or VoiceError("no_speech") when Whisper most
    likely heard only silence or noise."""
    text = " ".join((result.get("text") or "").split())
    segments = result.get("segments") or []

    if not comparable(text):
        raise VoiceError("no_speech", "empty transcript")

    def number(segment, key, default):
        value = segment.get(key) if isinstance(segment, dict) else None
        return value if isinstance(value, (int, float)) else default

    no_speech = [number(s, "no_speech_prob", 0.0) for s in segments]
    logprob = [number(s, "avg_logprob", 0.0) for s in segments]

    # Whisper's own rule of thumb: high "no speech" and low confidence.
    if segments and all(
        ns > NO_SPEECH_PROB and lp < -1.0
        for ns, lp in zip(no_speech, logprob)
    ):
        raise VoiceError("no_speech", "Whisper reported no speech")

    # Whisper unsure of its own words: mumbling, noise or invented text.
    if logprob and sum(logprob) / len(logprob) < MIN_WORD_CONFIDENCE:
        raise VoiceError("no_speech", "low word confidence")

    words = comparable(text)

    if (
        words in INVENTED_PHRASES
        and max(no_speech, default=0.0) >= INVENTED_PHRASE_NO_SPEECH_PROB
    ):
        raise VoiceError("no_speech", f"invented phrase: {text!r}")

    # On silence Whisper sometimes repeats its own word hint back. The
    # list of app words is checked, not the Hinglish example, because a
    # user may well ask exactly that question.
    if "kabadi quiz streak" in words:
        raise VoiceError("no_speech", "word hint repeated")

    # The same one or two sounds over and over ("Wow wow wow wow...").
    word_list = words.split()

    if len(word_list) >= 4 and len(set(word_list)) <= 2:
        raise VoiceError("no_speech", "repeated sounds")

    if len(text) > MAX_TRANSCRIPT_CHARS:
        cut = text[:MAX_TRANSCRIPT_CHARS]
        text = cut.rsplit(" ", 1)[0] if " " in cut else cut

    return text


def whisper_numbers(
    result: dict | None,
    loud_seconds: float | None,
    voice_seconds: float | None = None,
) -> str:
    """The noise checks' and Whisper's numbers for the log, used to tune
    the limits (no audio and no heard words are logged)."""
    parts = []

    if loud_seconds is not None:
        parts.append(f"loud={loud_seconds:.1f}s")

    if voice_seconds is not None:
        parts.append(f"voice={voice_seconds:.2f}s")

    segments = (result or {}).get("segments") or []

    def values(key):
        return [
            s[key] for s in segments
            if isinstance(s, dict) and isinstance(s.get(key), (int, float))
        ]

    no_speech = values("no_speech_prob")
    logprob = values("avg_logprob")
    compression = values("compression_ratio")

    if no_speech:
        parts.append(f"no_speech={max(no_speech):.2f}")
    if logprob:
        parts.append(f"logprob={min(logprob):.2f}")
    if compression:
        parts.append(f"compression={max(compression):.2f}")
    if result is not None:
        parts.append(f"segments={len(segments)}")
        words = len(str(result.get("text") or "").split())
        parts.append(f"words={words}")

    return " ".join(parts)


def transcribe_question(data: bytes, user_id: str | None) -> dict:
    """Check one recording and return the heard words.

    Raises VoiceError with a code for every refusal. Logs one line per
    recording (safeguard 9) without any audio or heard words.
    """
    audio_format = None
    seconds = None
    loud_seconds = None
    voice_seconds = None
    result = None

    # Safeguard 4 and the per-user limits (one unanswered voice question,
    # 2-second gap, 6 per minute, daily cap): backend/limits.py.
    try:
        user_id, count = start_recording(user_id)
    except LimitError as error:
        log_voice(user_id, error.code, len(data), detail=error.log_detail)
        raise VoiceError(error.code, error.log_detail) from None

    if count == USER_FLAG_PER_DAY + 1:
        logger.warning(
            "Voice: unusual use, user=%s has sent over %d recordings today",
            short_id(user_id),
            USER_FLAG_PER_DAY,
        )

    try:
        check_daily_voice_allowance()

        audio_format = detect_format(data)

        if audio_format is None:
            raise VoiceError("unsupported_format", repr(data[:12]))

        info = decode_audio(data, audio_format)
        seconds = info.seconds
        loud_seconds = info.loud_seconds

        if info.seconds < MIN_SECONDS:
            raise VoiceError("too_short")

        if info.loud_seconds < MIN_LOUD_SECONDS:
            raise VoiceError(
                "no_speech", f"silent, loud for {info.loud_seconds:.2f} s"
            )

        voice_seconds = info.voice_seconds

        if info.voice_seconds < MIN_VOICE_RUN_SECONDS:
            raise VoiceError(
                "no_speech", f"no voice, longest {info.voice_seconds:.2f} s"
            )

        reserve_voice_allowance(info.seconds)
        result = call_speech_to_text(info.wav_16k)
        text = heard_words(result)

    except VoiceError as error:
        recording_failed(user_id)
        log_voice(
            user_id,
            error.code,
            len(data),
            audio_format,
            seconds,
            " ".join(
                part for part in (
                    error.log_detail,
                    whisper_numbers(result, loud_seconds, voice_seconds),
                ) if part
            ),
        )
        raise

    except Exception:
        recording_failed(user_id)
        logger.exception("Voice transcription failed")
        raise VoiceError("voice_busy", "unexpected error") from None

    recording_heard(user_id)
    log_voice(
        user_id,
        "ok",
        len(data),
        audio_format,
        seconds,
        f"language={result.get('language') or '-'} "
        + whisper_numbers(result, loud_seconds, voice_seconds),
    )

    return {
        "text": text,
        "seconds": round(info.seconds, 1),
    }


# --- Ready-to-read text (subtopic 2, Step E) --------------------------------

EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"   # pictures, faces, objects, flags
    "\U0001FB00-\U0001FBFF"
    "⌀-⏿"           # clocks, hourglass
    "☀-➿"           # symbols, ticks, crosses, recycling sign
    "⬀-⯿"           # stars, arrows used as emojis
    "︎️‍⃣"
    "\U000E0000-\U000E007F"
    "]+"
)
LIST_MARK = re.compile(r"^\s*(?:[-*•▪◦]|\d{1,2}[.)])\s+")
EMAIL = re.compile(r"\b([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)\b")
WEB_ADDRESS = re.compile(r"(?:https?://)?(?:www\.)?\b([\w-]+)\.(earth|com|in|org|net|app)\b(/\S*)?", re.I)
PHONE_IN = re.compile(r"\+91[\s-]?(\d{5})[\s-]?(\d{5})\b")
RUPEES = re.compile(r"(?:₹|\bRs\.?|\bINR)\s?(\d[\d,]*(?:\.\d+)?)", re.I)
KG_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s?kgs?\b", re.I)
NUMBER_RANGE = re.compile(r"\b(\d{1,3})\s?[-–]\s?(\d{1,3})\b")


def say_rupees(match: re.Match) -> str:
    amount = match.group(1)
    value = float(amount.replace(",", ""))

    if 0 < value < 1:
        return f"{round(value * 100)} paise"

    return f"{amount} rupee" if value == 1 else f"{amount} rupees"


def say_kilograms(match: re.Match) -> str:
    amount = match.group(1)
    unit = "kilogram" if amount == "1" else "kilograms"
    return f"{amount} {unit}"


def say_phone(match: re.Match) -> str:
    # Digit by digit in groups ("plus 9 1, 9 9 0 7 1, 9 1 9 2 8"), or the
    # voice reads "99071" as "ninety-nine thousand and seventy-one".
    groups = ["91", match.group(1), match.group(2)]
    return "plus " + ", ".join(" ".join(group) for group in groups)


def say_web_address(match: re.Match) -> str:
    return f"{match.group(1)} dot {match.group(2).lower()}"


def speech_text(answer: str) -> str:
    """The reply as it should be spoken, the same on every screen:
    no emojis or list marks, rupees, kilograms, the phone number and
    the email said the way people say them."""
    text = answer or ""

    # Odd spaces and hyphens from the model or the PDF.
    text = re.sub("[    ]", " ", text)
    text = re.sub("[‐‑‒]", "-", text)

    text = EMAIL.sub(
        lambda m: f"{m.group(1)} at {m.group(2).replace('.', ' dot ')}",
        text,
    )
    text = WEB_ADDRESS.sub(say_web_address, text)
    text = PHONE_IN.sub(say_phone, text)
    text = RUPEES.sub(say_rupees, text)
    text = KG_AMOUNT.sub(say_kilograms, text)
    text = re.sub(r"\bkgs?\b", "kilogram", text, flags=re.I)
    text = NUMBER_RANGE.sub(r"\1 to \2", text)

    text = re.sub(r"\s*(?:→|->|>)\s*", ", then ", text)
    text = re.sub(r"\s+/\s+", ", or ", text)
    text = re.sub(r"(?<=[a-z])/(?=[a-z])", " or ", text, flags=re.I)
    text = re.sub(r"\s*=\s*", " equals ", text)
    text = text.replace("&", " and ")
    text = re.sub(r"\be\.g\.,?", "for example", text, flags=re.I)
    text = re.sub(r"[*`#_]", "", text)
    text = EMOJI.sub(" ", text)

    sentences = []

    for line in text.splitlines():
        line = LIST_MARK.sub("", line)
        line = " ".join(line.split()).strip(" ,;")

        if not line:
            continue

        if line.endswith(":"):
            line = line[:-1] + "."
        elif line[-1] not in ".!?":
            line += "."

        sentences.append(line)

    spoken = " ".join(sentences)
    spoken = re.sub(r"\s+([,.!?])", r"\1", spoken)
    spoken = re.sub(r"\(\s+", "(", spoken)
    return re.sub(r"\.{2,}", ".", spoken)
