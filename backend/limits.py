"""Per-user limits and shared storage (M3).

Who is the user?
    identify_user() is the one place that answers it. Today it returns the
    anonymous ID the screen sends (the "kv_uid" cookie on the web screen).
    At integration it will return the user ID from a login token (JWT) the
    bot has verified, so made-up IDs can't get around the limits
    (decided 10 Dec 2026). Every limit below only asks this function.

Limits (decided 10 Dec 2026):
    item 2  one question at a time per user ("Please wait for the answer")
    item 3  2 seconds after an answer before the next question, and at
            most 6 questions and 6 voice recordings per minute per user
    daily   30 questions per user per day, typed and spoken together
            (India time; was 100 until 22 Dec 2026), changeable in .env
            (the team confirms the number). A spoken question is counted
            once, when its words reach /chat; a recording that wasn't
            understood is not a question. Recordings have their own, higher
            limit (45), only so that failed or unused recordings can't use
            up the voice quota. USER_DAILY_LIMITS=off switches only
            these daily limits off, for testers; never on a real server
            (docker-compose.prod.yml keeps them on)
    menu    a tap in the menu uses no AI, so it doesn't count towards the
            30 a day (decided 23 Dec 2026); at most 30 taps a minute
    No limit per internet address: on the test screen every request comes
    from the screen's own server, and after integration the login token
    does the job. To revisit only if guest mode (M9) is built.

Storage:
    Redis (decided 10 Dec 2026), so every copy of the bot shares the same
    counters and saved answers. Locally, the bot's own Redis container; at
    launch, the team's Redis (with their OK) by changing REDIS_URL. Every
    key starts with REDIS_KEY_PREFIX ("faqbot:") and expires by itself, so
    the bot's share of a shared Redis stays small. If Redis can't be
    reached, the bot keeps working with counters in its own memory (reset
    on restart, one copy only) and tries Redis again after 30 seconds.
    The AI queue's per-model buckets (M4 step 4, backend/ai_queue.py) are
    kept here too (reserve, shift).
"""

import hashlib
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import redis


logger = logging.getLogger(__name__)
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


REDIS_URL = os.getenv("REDIS_URL", "").strip()
KEY_PREFIX = os.getenv("REDIS_KEY_PREFIX", "faqbot:")

MIN_GAP_SECONDS = env_number("USER_MIN_GAP_SECONDS", 2)
QUESTIONS_PER_MINUTE = int(env_number("USER_QUESTIONS_PER_MINUTE", 6))
RECORDINGS_PER_MINUTE = int(env_number("USER_RECORDINGS_PER_MINUTE", 6))
TAPS_PER_MINUTE = int(env_number("USER_TAPS_PER_MINUTE", 30))
QUESTIONS_PER_DAY = int(env_number("USER_QUESTIONS_PER_DAY", 30))
RECORDINGS_PER_DAY = int(env_number("USER_RECORDINGS_PER_DAY", 45))
# Anything except a clear "off" keeps the daily limits on.
DAILY_LIMITS_ON = os.getenv("USER_DAILY_LIMITS", "on").strip().lower() not in (
    "off", "false", "no", "0",
)

if not DAILY_LIMITS_ON:
    logger.warning(
        "USER_DAILY_LIMITS=off: no daily limit per user (for testing only)"
    )

# Safety nets, in case a request dies without freeing its lock.
QUESTION_LOCK_SECONDS = 180
# How long an unanswered voice question blocks the next recording (M2).
OPEN_VOICE_QUESTION_SECONDS = 120

# Daily limits roll over at midnight India time.
INDIA_TIME = timezone(timedelta(hours=5, minutes=30))

USER_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
USER_ID = re.compile(USER_ID_PATTERN)


# --- Refusals ---------------------------------------------------------------

LIMIT_ERRORS = {
    # code: (HTTP status, message shown and read aloud)
    "missing_user_id": (
        400,
        "Sorry, I couldn't send that. Please refresh the page and try again.",
    ),
    "wait_for_answer": (
        409,
        "Please wait for the answer to your last question.",
    ),
    "too_fast": (
        429,
        "You're asking very quickly. Please wait a few seconds and try "
        "again.",
    ),
    "daily_limit": (
        429,
        "You've reached today's limit of questions. Please come back "
        "tomorrow.",
    ),
    # Too many recordings but questions left: typing still works. The same
    # code and message as when the whole bot's voice allowance is used up.
    "voice_daily_limit": (
        503,
        "Voice questions are taking a break for today. Please type your "
        "question instead.",
    ),
}


class LimitError(Exception):
    """A per-user refusal with a code the website and apps can rely on."""

    def __init__(self, code: str, log_detail: str = ""):
        super().__init__(code)
        self.code = code
        self.status, self.message = LIMIT_ERRORS[code]
        self.log_detail = log_detail

    def public(self) -> dict:
        # These messages have no emojis, amounts or contact details, so
        # they are read aloud exactly as written.
        return {
            "code": self.code,
            "message": self.message,
            "speech": self.message,
        }


def identify_user(anonymous_id: str | None) -> str | None:
    """Who is this user? None means unknown (the request is refused).

    Now: the anonymous ID the screen sends. At integration: the user ID
    from a verified login token (to be added here; nothing else changes).
    """
    if anonymous_id and USER_ID.match(anonymous_id):
        return anonymous_id

    return None


def today() -> str:
    return datetime.now(INDIA_TIME).strftime("%Y-%m-%d")


# --- Storage ----------------------------------------------------------------

class MemoryStore:
    """Used when Redis can't be reached. Same behaviour, one copy only."""

    def __init__(self):
        self._lock = threading.Lock()
        self._values: dict[str, tuple[object, float]] = {}

    def _alive(self, key: str, now: float):
        item = self._values.get(key)

        if item is None:
            return None

        if item[1] <= now:
            del self._values[key]
            return None

        return item

    def _sweep(self, now: float) -> None:
        if len(self._values) > 10000:
            for key in [k for k, (_, end) in self._values.items() if end <= now]:
                del self._values[key]

    def lock(self, key: str, seconds: float) -> bool:
        now = time.time()

        with self._lock:
            self._sweep(now)
            if self._alive(key, now):
                return False
            self._values[key] = (True, now + seconds)
            return True

    def delete(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._values.pop(key, None)

    def get(self, key: str):
        with self._lock:
            item = self._alive(key, time.time())
            return None if item is None else item[0]

    def set(self, key: str, value, seconds: float) -> None:
        with self._lock:
            self._values[key] = (value, time.time() + seconds)

    def add(self, key: str, amount: float, seconds: float) -> float:
        now = time.time()

        with self._lock:
            item = self._alive(key, now)
            value = (item[0] if item else 0) + amount
            end = item[1] if item else now + seconds
            self._values[key] = (value, end)
            return value

    def reserve(self, keys: list, costs: list, max_wait: float) -> float:
        """Book a place in line in every bucket (see backend/ai_queue.py).
        Returns the seconds to wait, or -1 (nothing booked) if that would
        be longer than max_wait."""
        now = time.time()

        with self._lock:
            wait = 0.0
            ends = []

            for key, (cost, window) in zip(keys, costs):
                item = self._alive(key, now)
                end = max(float(item[0]) if item else now, now) + cost
                ends.append(end)
                wait = max(wait, end - window - now)

            if wait > max_wait:
                return -1.0

            for key, end in zip(keys, ends):
                self._values[key] = (end, end + 120)

            return wait

    def shift(self, key: str, seconds: float) -> None:
        """Move a bucket's booking line by `seconds` (a refund if < 0)."""
        with self._lock:
            item = self._alive(key, time.time())
            if item is not None:
                self._values[key] = (float(item[0]) + seconds, item[1])

    def count_recent(self, key: str, window: float, add: bool) -> int:
        """How many events in the last `window` seconds (plus this one if
        add is True)."""
        now = time.time()

        with self._lock:
            item = self._alive(key, now)
            events = [t for t in (item[0] if item else []) if t > now - window]
            if add:
                events.append(now)
            self._values[key] = (events, now + window)
            return len(events)


# The same booking as MemoryStore.reserve, done inside Redis in one step so
# every copy of the bot sees one line. Redis's own clock is used, so copies
# on machines with different clocks still agree. Each key holds the time
# when that bucket's booked work is all paid back.
RESERVE_SCRIPT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local max_wait = tonumber(ARGV[1])
local wait = 0
local ends = {}
for i, key in ipairs(KEYS) do
  local cost = tonumber(ARGV[2 * i])
  local window = tonumber(ARGV[2 * i + 1])
  local stored = tonumber(redis.call('GET', key) or '0')
  local start = math.max(stored, now)
  ends[i] = start + cost
  wait = math.max(wait, ends[i] - window - now)
end
if wait > max_wait then
  return '-1'
end
for i, key in ipairs(KEYS) do
  redis.call('SET', key, tostring(ends[i]), 'EX', math.ceil(ends[i] - now) + 120)
end
return tostring(wait)
"""


class RedisStore:
    def __init__(self, url: str):
        self.client = redis.Redis.from_url(
            url,
            socket_timeout=0.5,
            socket_connect_timeout=0.5,
            decode_responses=True,
        )
        self._reserve = self.client.register_script(RESERVE_SCRIPT)

    def reserve(self, keys: list, costs: list, max_wait: float) -> float:
        args = [max_wait]
        for cost, window in costs:
            args += [cost, window]
        return float(self._reserve(keys=keys, args=args))

    def shift(self, key: str, seconds: float) -> None:
        # Only an existing bucket is moved (a missing one is already empty).
        if self.client.exists(key):
            self.client.incrbyfloat(key, seconds)

    def lock(self, key: str, seconds: float) -> bool:
        return bool(self.client.set(key, "1", nx=True, ex=max(int(seconds), 1)))

    def delete(self, *keys: str) -> None:
        self.client.delete(*keys)

    def get(self, key: str):
        return self.client.get(key)

    def set(self, key: str, value, seconds: float) -> None:
        self.client.set(key, value, ex=max(int(seconds), 1))

    def add(self, key: str, amount: float, seconds: float) -> float:
        value = float(self.client.incrbyfloat(key, amount))
        # Only set the expiry when the key is new, so a daily counter still
        # ends at its first expiry (works on every Redis version).
        if self.client.ttl(key) < 0:
            self.client.expire(key, max(int(seconds), 1))
        return value

    def count_recent(self, key: str, window: float, add: bool) -> int:
        now = time.time()
        pipe = self.client.pipeline()
        pipe.zremrangebyscore(key, 0, now - window)
        if add:
            pipe.zadd(key, {f"{now}:{uuid.uuid4().hex[:6]}": now})
        pipe.zcard(key)
        pipe.expire(key, max(int(window), 1))
        results = pipe.execute()
        return int(results[2] if add else results[1])


class Store:
    """Redis when it's reachable, otherwise memory. Callers never see a
    storage error: a Redis problem never takes the bot down."""

    RETRY_SECONDS = 30

    def __init__(self, url: str):
        self.memory = MemoryStore()
        self.redis = RedisStore(url) if url else None
        self._down_until = 0.0

        if not url:
            logger.warning(
                "REDIS_URL is not set: limits and saved answers are kept in "
                "this process's memory only"
            )

    def _call(self, name: str, *args):
        if name == "delete":
            full_args = tuple(KEY_PREFIX + key for key in args)
        elif name == "reserve":
            full_args = ([KEY_PREFIX + key for key in args[0]],) + args[1:]
        else:
            full_args = (KEY_PREFIX + args[0],) + args[1:] if args else args

        if self.redis is not None and time.monotonic() >= self._down_until:
            try:
                return getattr(self.redis, name)(*full_args)
            except redis.RedisError as error:
                self._down_until = time.monotonic() + self.RETRY_SECONDS
                logger.warning(
                    "Redis unreachable (%s); using memory for %d s",
                    type(error).__name__,
                    self.RETRY_SECONDS,
                )

        return getattr(self.memory, name)(*full_args)

    def lock(self, key, seconds):
        return self._call("lock", key, seconds)

    def delete(self, *keys):
        return self._call("delete", *keys)

    def get(self, key):
        return self._call("get", key)

    def set(self, key, value, seconds):
        return self._call("set", key, value, seconds)

    def add(self, key, amount, seconds):
        return self._call("add", key, amount, seconds)

    def count_recent(self, key, window, add):
        return self._call("count_recent", key, window, add)

    def reserve(self, keys, costs, max_wait):
        return self._call("reserve", keys, costs, max_wait)

    def shift(self, key, seconds):
        return self._call("shift", key, seconds)

    def status(self) -> str:
        if self.redis is None:
            return "memory"
        try:
            self.redis.client.ping()
            return "redis"
        except redis.RedisError:
            return "memory (Redis unreachable)"


store = Store(REDIS_URL)


def short_id(user_id: str | None) -> str:
    if not user_id:
        return "none"
    return hashlib.sha256(user_id.encode()).hexdigest()[:8]


# --- Checks -------------------------------------------------------------------

def _check_speed_and_day(user_id: str, kind: str) -> None:
    """kind "q" (questions) or "v" (voice recordings). Raises LimitError."""
    per_minute = QUESTIONS_PER_MINUTE if kind == "q" else RECORDINGS_PER_MINUTE

    finished = store.get(f"done:{user_id}")

    if finished is not None and time.time() - float(finished) < MIN_GAP_SECONDS:
        raise LimitError("too_fast", "under the minimum gap")

    if store.count_recent(f"minute:{kind}:{user_id}", 60, add=False) >= per_minute:
        raise LimitError("too_fast", f"over {per_minute} per minute")

    if not DAILY_LIMITS_ON:
        return

    def used_today(counted: str) -> float:
        return float(store.get(f"day:{today()}:{counted}:{user_id}") or 0)

    # Typed and spoken questions share this count, so a user with none left
    # is told before a recording is sent to speech to text.
    if used_today("q") >= QUESTIONS_PER_DAY:
        raise LimitError("daily_limit", f"over {QUESTIONS_PER_DAY} today")

    if kind == "v" and used_today("v") >= RECORDINGS_PER_DAY:
        raise LimitError(
            "voice_daily_limit", f"over {RECORDINGS_PER_DAY} recordings today"
        )


def _count(user_id: str, kind: str) -> int:
    store.count_recent(f"minute:{kind}:{user_id}", 60, add=True)
    return int(store.add(f"day:{today()}:{kind}:{user_id}", 1, 2 * 86400))


def start_question(anonymous_id: str | None) -> str:
    """Before answering a /chat question. Returns the user ID; raises
    LimitError. The caller must call finish_question() afterwards."""
    user_id = identify_user(anonymous_id)

    if user_id is None:
        raise LimitError("missing_user_id")

    if not store.lock(f"busy:{user_id}", QUESTION_LOCK_SECONDS):
        raise LimitError("wait_for_answer", "a question is already running")

    try:
        _check_speed_and_day(user_id, "q")
    except LimitError:
        store.delete(f"busy:{user_id}")
        raise

    _count(user_id, "q")
    return user_id


def finish_question(user_id: str | None) -> None:
    """The question was answered (or failed): free the user's locks,
    including an unanswered voice question, and start the 2-second gap."""
    if not user_id:
        return

    store.delete(f"busy:{user_id}", f"voice_open:{user_id}")
    store.set(f"done:{user_id}", str(time.time()), max(MIN_GAP_SECONDS, 1) + 5)


def count_tap(anonymous_id: str | None) -> None:
    """Before answering a tap in the menu. Raises LimitError."""
    user_id = identify_user(anonymous_id)

    if user_id is None:
        raise LimitError("missing_user_id")

    if store.count_recent(f"minute:t:{user_id}", 60, add=True) > TAPS_PER_MINUTE:
        raise LimitError("too_fast", f"over {TAPS_PER_MINUTE} taps per minute")


def start_recording(anonymous_id: str | None) -> tuple[str, int]:
    """Before checking a voice recording. Returns the user ID and how many
    recordings they've sent today; raises LimitError."""
    user_id = identify_user(anonymous_id)

    if user_id is None:
        raise LimitError("missing_user_id")

    if store.get(f"busy:{user_id}") is not None:
        raise LimitError("wait_for_answer", "a question is being answered")

    if not store.lock(f"voice_open:{user_id}", OPEN_VOICE_QUESTION_SECONDS):
        raise LimitError("wait_for_answer", "a voice question is unanswered")

    try:
        _check_speed_and_day(user_id, "v")
    except LimitError:
        store.delete(f"voice_open:{user_id}")
        raise

    return user_id, _count(user_id, "v")


def recording_failed(user_id: str | None) -> None:
    """The recording was refused: the user may record again at once."""
    if user_id:
        store.delete(f"voice_open:{user_id}")


def recording_heard(user_id: str) -> None:
    """The heard words were sent back: block the next recording until they
    are asked through /chat, or for 2 minutes."""
    store.set(f"voice_open:{user_id}", "1", OPEN_VOICE_QUESTION_SECONDS)
