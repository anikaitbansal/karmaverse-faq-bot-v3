"""A light, friendly touch for verified answers: a few emojis.

Runs only after an answer has passed every check, so it never changes
what the answer says. Rules:
- One topic emoji at the start of the answer (coin, truck, wallet ...).
- Streak tier lines get their medal (Bronze ... Royal).
- Only objects and symbols: no faces, no people.
"""

import re


# Checked against the user's (rewritten) question first, then against
# the answer. The first topic that matches picks the emoji.
TOPIC_EMOJIS = [
    ("kyc", re.compile(r"\bkyc\b", re.I), "📝"),
    ("carbon", re.compile(r"\bcarbon\b|\bco2\b|co₂|emission", re.I), "🌱"),
    ("knowledge", re.compile(r"knowledge hub|\barticles?\b", re.I), "📚"),
    ("events", re.compile(r"\bevents?\b|eventhub|\bchallenges?\b", re.I), "📅"),
    ("notifications", re.compile(r"notification|\balerts?\b|bell icon", re.I), "🔔"),
    ("streak", re.compile(r"\bstreak", re.I), "🔥"),
    ("quiz", re.compile(r"\bquiz", re.I), "🎯"),
    ("referral", re.compile(r"\brefer|\breferral|\binvit", re.I), "🎁"),
    # "phone" alone is usually an item to recycle (📱 below), so support
    # only takes phone *numbers* (14 Dec 2026).
    ("support", re.compile(
        r"\bcontact\b|customer care|helpline|support team|help & support|"
        r"phone number|\bphone no\b|\bemail\b|\bcall\b|complain", re.I), "📞"),
    ("device", re.compile(
        r"\b(?:smart ?)?phones?\b|\bmobiles?\b|\bsmartphones?\b", re.I), "📱"),
    ("app", re.compile(
        r"\bmobile app\b|\bandroid\b|\bios\b|\biphone\b|"
        r"play store|app store|\bdownload\b", re.I), "📱"),
    ("store", re.compile(r"\bstore\b|\bshop", re.I), "🛍️"),
    ("wallet", re.compile(
        r"\bwallet\b|\bredeem|cash ?out|payout|withdraw|\bupi\b|"
        r"\bbank\b|\bmoney\b", re.I), "💰"),
    ("coins", re.compile(r"karmacoin|\bcoins?\b|\bxp\b|\bpoints?\b", re.I), "🪙"),
    ("pickup", re.compile(
        r"pick-?ups?\b|\bschedul|\bbooking\b|\bagent\b", re.I), "🚚"),
    ("recycling", re.compile(
        r"recycl|\bwaste\b|plastic|newspaper|e-waste|\bscrap\b", re.I), "♻️"),
    ("green", re.compile(r"carbon|sustainab|planet|\beco\b", re.I), "🌱"),
]

# Streak tiers and their medals, matched by tier name or medal name.
TIER_EMOJIS = {
    "seedling": "🥉", "bronze": "🥉",
    "sapling": "🥈", "silver": "🥈",
    "grove": "🥇", "gold": "🥇",
    "woodland": "🏅", "platinum": "🏅",
    "forest": "💎", "diamond": "💎",
    "evergreen": "👑", "royal": "👑",
}

LIST_ITEM = re.compile(r"^(\s*[-*•]\s+)(.*)$")
TIER_WORD = re.compile(
    r"\b(" + "|".join(TIER_EMOJIS) + r")\b",
    re.I,
)


def topic_emoji(question: str, answer: str) -> str | None:
    for text in (question, answer):
        for _name, pattern, emoji in TOPIC_EMOJIS:
            if pattern.search(text or ""):
                return emoji

    return None


def add_tier_medals(answer: str) -> str:
    lines = []

    for line in answer.split("\n"):
        item = LIST_ITEM.match(line)
        tier = TIER_WORD.search(item.group(2)) if item else None

        # Only list lines that are about a tier, and never twice.
        if (
            item
            and tier
            and re.search(r"\d", item.group(2))
            and TIER_EMOJIS[tier.group(1).lower()] not in line
        ):
            line = (
                item.group(1)
                + TIER_EMOJIS[tier.group(1).lower()]
                + " "
                + item.group(2)
            )

        lines.append(line)

    return "\n".join(lines)


def strip_markdown(answer: str) -> str:
    """The chat shows plain text, so drop stray **bold** and # marks."""
    answer = re.sub(r"\*\*(.+?)\*\*", r"\1", answer)
    answer = re.sub(r"__(.+?)__", r"\1", answer)
    return re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", answer)


def style_answer(answer: str, question: str) -> str:
    answer = strip_markdown(answer)
    answer = add_tier_medals(answer)
    emoji = topic_emoji(question, answer)

    if emoji and not answer.startswith(emoji):
        # An answer that starts with a list gets the emoji on its own line,
        # so the first item still shows as a bullet (14 Dec 2026).
        if LIST_ITEM.match(answer.split("\n", 1)[0]):
            answer = f"{emoji}\n\n{answer}"
        else:
            answer = f"{emoji} {answer}"

    return answer
