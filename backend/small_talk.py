"""Friendly replies to greetings and small talk (KAR-689).

Messages like "Hi", "How are you?", "thanks", "bye", "ok" or "no thanks"
are answered here
with a fixed reply, before the PDF search. This keeps the generic
"couldn't find an answer" fallback for real questions only, and it uses
no Groq quota.

A message counts as small talk only when *every* word in it is small
talk. "Hi, how do I redeem coins?" still goes to the normal answer flow.
"""

import re


MAX_SMALL_TALK_CHARS = 60

# Checked in this order. Longer phrases come first inside each group so
# "good night" is matched before "good".
SMALL_TALK_PATTERNS = {
    "how_are_you": [
        r"how (?:are|r) (?:you|u|ya)(?: doing)?(?: today)?",
        r"how (?:is|s) it going",
        r"hows it going",
        r"how have you been",
        r"how do you do",
        r"(?:whats|wats|what is) up",
        r"wh?at?s ?up",
        r"wassup",
        r"sup",
        r"(?:aap )?kaise (?:ho|hai|hain|hu)(?: aap)?",
        r"kya haal(?: hai| hain| chaal)?",
        r"(?:आप )?कैसे (?:हो|हैं)(?: आप)?",
    ],
    "thanks": [
        r"thank(?:s|u| you| u)?(?: (?:so|very) much| a lot| a ton)?",
        r"thnx|thx|tysm|ty",
        r"dhan[yn]a?w?vaa?d|dhanyawaa?d",
        r"shukriya",
        r"धन्यवाद|शुक्रिया",
    ],
    "bye": [
        r"good ?bye",
        r"bye(?: bye)?",
        r"see (?:you|u|ya)(?: later| soon)?",
        r"cya",
        r"take care",
        r"good night|gn",
        r"alvida|tata",
        r"अलविदा",
    ],
    "greeting": [
        r"good (?:morning|afternoon|evening|day)",
        r"gm",
        r"h+i+|h+e+y+(?:a+)?|h+e+l+o+w?|hel+o+|hlo+|hiya|howdy",
        r"yo|hola|greetings",
        r"namaste|namaskar|namaskaar|ram ram|sat sri akal|salaam",
        r"नमस्ते|नमस्कार",
    ],
    # M1 gap 2 (14 Dec 2026): a plain "no" after an answer. Checked before
    # "acknowledge", and replied to first, so "no thanks" ends politely
    # instead of asking "anything else?" again.
    "decline": [
        r"no(?:pe|o+)?|nah|nothing(?: else)?(?: for now)?",
        r"thats (?:all|it)|that is (?:all|it)|all good|im good|i am good",
        r"nahi+n?|nai+|nhi|bas(?: itna)?|kuch nahi+n?|kuch nhi",
        r"नहीं|नही|बस|कुछ नहीं",
    ],
    # M1 gap 2: acknowledgements after an answer.
    "acknowledge": [
        r"o?kk*|ok(?:ay|ey|ie|i)?|okie dokie|k+",
        r"got it|gotcha|understood|i see|noted|makes sense",
        r"alright|all right|sure|fine|right|done|cool|great|nice|good|"
        r"awesome|perfect|super|wow|amazing|helpful|that helps|that helped",
        r"h+m+|m+h+m+|mm+|yes|yeah|yep|yup|ya|yea",
        r"ac+h+a|acha|thi+k(?: hai| h)?|thee+k(?: hai| h)?|haa*n?|han|ji haa*n?",
        r"ठीक(?: है)?|अच्छा|हाँ|हां",
    ],
}

# Words that may sit next to a greeting without changing its meaning,
# e.g. "hi there", "hello ji", "thanks bot".
FILLER_WORDS = {
    "there", "ji", "bro", "buddy", "dear", "sir", "madam", "mam", "maam",
    "team", "karmaverse", "bot", "chatbot", "guide", "assistant",
    "friend", "dost", "bhai", "yaar", "again", "everyone", "all",
    "and", "aur", "very", "much", "oh", "ok", "okay", "aap", "you",
}

REPLIES = {
    "how_are_you": (
        "I'm doing great, thanks for asking! 🌱 "
        "How can I help you with KarmaVerse today?"
    ),
    "greeting": "Hi there! 👋 How can I help you with KarmaVerse today?",
    "thanks": (
        "You're welcome! 🌿 Is there anything else I can help you "
        "with on KarmaVerse?"
    ),
    "bye": (
        "Goodbye! 👋 Come back anytime you have a question "
        "about KarmaVerse."
    ),
    "acknowledge": "Glad that helped! Anything else about KarmaVerse?",
    "decline": "Alright! I'm here whenever you need help with KarmaVerse. 🌱",
}

# When one message mixes kinds, the reply follows this order:
# "thanks, bye" gets the goodbye, "hi, how are you" gets the how-are-you,
# "no thanks" gets the decline, "ok thanks" gets the thanks.
REPLY_ORDER = [
    "bye", "decline", "thanks", "how_are_you", "greeting", "acknowledge",
]

# Matching order: longer, more specific phrases first ("good morning" is a
# greeting before "good" can be an acknowledgement).
MATCH_ORDER = [
    "how_are_you", "thanks", "bye", "greeting", "decline", "acknowledge",
]

COMPILED = {
    kind: [
        # Whole words only: a phrase must start and end at a space or at
        # the start/end of the message.
        re.compile(r"(?<!\S)(?:" + pattern + r")(?!\S)")
        for pattern in patterns
    ]
    for kind, patterns in SMALL_TALK_PATTERNS.items()
}


def normalize(message: str) -> str:
    text = message.lower().replace("'", "").replace("’", "")
    # Keep English letters and Hindi (Devanagari) letters; anything else
    # (punctuation, emoji, digits) becomes a space.
    text = re.sub(r"[^a-zऀ-ॣ०-ॿ\s]", " ", text)
    # "hiiiii" -> "hii", "byeeee" -> "byee": long stretched letters.
    text = re.sub(r"([a-z])\1{2,}", r"\1\1", text)
    return re.sub(r"\s+", " ", text).strip()


def small_talk_kind(message: str) -> str | None:
    """Return the kind of small talk, or None for a real question."""
    if len(message) > MAX_SMALL_TALK_CHARS:
        return None

    text = normalize(message)

    if not text:
        return None

    found = set()

    for kind in MATCH_ORDER:
        for pattern in COMPILED[kind]:
            text, count = pattern.subn(" ", text)

            if count:
                found.add(kind)

    leftover = [
        word
        for word in text.split()
        if word not in FILLER_WORDS
    ]

    if leftover or not found:
        return None

    return next(kind for kind in REPLY_ORDER if kind in found)


def small_talk_reply(message: str) -> str | None:
    kind = small_talk_kind(message)
    return REPLIES[kind] if kind else None
