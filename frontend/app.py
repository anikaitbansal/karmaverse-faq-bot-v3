"""KarmaVerse assistant frontend."""

import base64
import os
from urllib.parse import urljoin, urlsplit

import requests
import streamlit as st


API_URL = os.getenv(
    "API_URL",
    "http://backend:8000",
).rstrip("/")

WEB_URL = os.getenv(
    "KARMAVERSE_WEB_URL",
    "",
).rstrip("/")

HISTORY_MESSAGES = 20
HISTORY_CHARS = 12000
MAX_QUESTION_CHARS = 500

ROUTES = {
    "wallet": (
        "Wallet",
        ":material/account_balance_wallet:",
    ),
    "schedule_pickup": (
        "Schedule pickup",
        ":material/local_shipping:",
    ),
    "my_pickups": (
        "My pickups",
        ":material/inventory_2:",
    ),
    "store": (
        "Store",
        ":material/storefront:",
    ),
    "daily_quiz": (
        "Daily quiz",
        ":material/sports_esports:",
    ),
    "refer_friends": (
        "Refer a friend",
        ":material/group_add:",
    ),
}

WELCOME = "Hi there! How can I help you today?"


# ------------------------------------------------------------------
# Avatars
# ------------------------------------------------------------------

def svg_uri(svg):
    encoded = base64.b64encode(
        svg.encode("utf-8")
    ).decode("ascii")

    return f"data:image/svg+xml;base64,{encoded}"


USER_AVATAR = svg_uri(
    """
    <svg xmlns="http://www.w3.org/2000/svg"
         viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="32" fill="#cfdcff"/>
      <path d="M8 64c0-14 11-22 24-22s24 8 24 22"
            fill="#2f4fb8"/>
      <rect x="27" y="35" width="10" height="11"
            rx="3" fill="#e2ab86"/>
      <ellipse cx="32" cy="27" rx="11" ry="13"
               fill="#f2c6a1"/>
      <path d="M21 26c-2-20 25-22 23-1-7-10-16-9-23 1"
            fill="#2b1f1a"/>
      <circle cx="28" cy="28" r="1.4" fill="#2b1f1a"/>
      <circle cx="36" cy="28" r="1.4" fill="#2b1f1a"/>
      <path d="M29 34q3 3 6 0"
            stroke="#b5684a" stroke-width="1.6"
            fill="none" stroke-linecap="round"/>
    </svg>
    """
)

ASSISTANT_AVATAR = svg_uri(
    """
    <svg xmlns="http://www.w3.org/2000/svg"
         viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="32" fill="#fde68a"/>
      <path d="M18 29c0-23 28-23 28 0v19H18"
            fill="#5b3a26"/>
      <path d="M8 64c0-14 11-22 24-22s24 8 24 22"
            fill="#0f766e"/>
      <rect x="27" y="35" width="10" height="11"
            rx="3" fill="#c98f6a"/>
      <ellipse cx="32" cy="28" rx="10.5" ry="12"
               fill="#dda37c"/>
      <path d="M21 27c1-17 21-19 22-1-5-1-8-4-10-8-2 5-6 8-12 9"
            fill="#5b3a26"/>
      <circle cx="28" cy="29" r="1.4" fill="#2b1a12"/>
      <circle cx="36" cy="29" r="1.4" fill="#2b1a12"/>
      <path d="M29 34q3 3 6 0"
            stroke="#8e4a32" stroke-width="1.6"
            fill="none" stroke-linecap="round"/>
    </svg>
    """
)


st.set_page_config(
    page_title="KarmaVerse Assistant",
    page_icon="♻️",
    layout="centered",
    initial_sidebar_state="collapsed",
)


# ------------------------------------------------------------------
# Session state
# ------------------------------------------------------------------

def reset_conversation():
    st.session_state.messages = [
        {
            "role": "assistant",
            "content": WELCOME,
            "data": None,
            "context": False,
            "error": False,
        }
    ]

    st.session_state.history_document_id = None
    st.session_state.selected_route = None
    st.session_state.document_changed = False
    st.session_state.pending = None
    st.session_state.toast = None


if "messages" not in st.session_state:
    reset_conversation()

for name, default in (
    ("history_document_id", None),
    ("selected_route", None),
    ("document_changed", False),
    ("pending", None),
    ("toast", None),
):
    if name not in st.session_state:
        st.session_state[name] = default

if "kv_dark_mode" not in st.session_state:
    st.session_state.kv_dark_mode = (
        st.query_params.get("theme") == "dark"
    )


# ------------------------------------------------------------------
# Theme
# ------------------------------------------------------------------

# Light mode: soft pastel solids taken from the accents on karmaverse.earth
# (sky blue, lavender, pink, butter yellow). Dark mode: cool blue-slate
# with icy cyan and periwinkle. Text on every coloured surface stays dark
# (light mode) or light (dark mode) for readability.
LIGHT = {
    "bg": "#f8fafc",
    "panel": "#ffffff",
    "panel-border": "#e0e7ff",
    "text": "#1e293b",
    "muted": "#64748b",
    "accent": "#7c3aed",
    "accent-ring": "rgba(56, 189, 248, 0.25)",
    "shadow": "0 6px 18px rgba(30, 41, 59, 0.06)",
    "header-bg": "linear-gradient(110deg, #e0f2fe 0%, #ede9fe 55%, #fce7f3 100%)",
    "header-border": "#dbeafe",
    "header-text": "#1e293b",
    "header-sub": "#475569",
    "pill-bg": "#ffffff",
    "pill-text": "#1e293b",
    "pill-border": "#bae6fd",
    "newchat-bg": "#fbcfe8",
    "newchat-hover": "#f9a8d4",
    "newchat-text": "#831843",
    "user": "#bae6fd",
    "user-border": "#7dd3fc",
    "user-text": "#0c4a6e",
    "user-label": "#0369a1",
    "bot-label": "#7c3aed",
    "chip1-bg": "#bae6fd", "chip1-text": "#075985", "chip1-hover": "#7dd3fc",
    "chip2-bg": "#fbcfe8", "chip2-text": "#9d174d", "chip2-hover": "#f9a8d4",
    "chip3-bg": "#fde68a", "chip3-text": "#854d0e", "chip3-hover": "#fcd34d",
    "input": "#ffffff",
    "input-border": "#bae6fd",
    "input-focus": "#38bdf8",
    "send-bg": "#7dd3fc",
    "send-text": "#0c4a6e",
    "send-disabled": "#e2e8f0",
    "warning": "#fff7ed",
    "warning-border": "#fed7aa",
    "warning-text": "#9a3412",
    "notice": "#f0f9ff",
    "scheme": "light",
}

DARK = {
    "bg": "#0b1324",
    "panel": "#131f36",
    "panel-border": "#1f3150",
    "text": "#e2e8f0",
    "muted": "#94a3b8",
    "accent": "#67e8f9",
    "accent-ring": "rgba(103, 232, 249, 0.22)",
    "shadow": "0 6px 18px rgba(0, 0, 0, 0.35)",
    "header-bg": "linear-gradient(110deg, #10213d 0%, #13294b 60%, #173556 100%)",
    "header-border": "#1f3a5f",
    "header-text": "#f1f5f9",
    "header-sub": "#a5b4c8",
    "pill-bg": "#1c2c4a",
    "pill-text": "#e0f2fe",
    "pill-border": "#2c4470",
    "newchat-bg": "#a5f3fc",
    "newchat-hover": "#cffafe",
    "newchat-text": "#083344",
    "user": "#1e3a5f",
    "user-border": "#2b5584",
    "user-text": "#e0f2fe",
    "user-label": "#7dd3fc",
    "bot-label": "#a5b4fc",
    "chip1-bg": "#a5f3fc", "chip1-text": "#083344", "chip1-hover": "#cffafe",
    "chip2-bg": "#c7d2fe", "chip2-text": "#1e1b4b", "chip2-hover": "#e0e7ff",
    "chip3-bg": "#99f6e4", "chip3-text": "#042f2e", "chip3-hover": "#ccfbf1",
    "input": "#101a2e",
    "input-border": "#2c4470",
    "input-focus": "#67e8f9",
    "send-bg": "#a5f3fc",
    "send-text": "#083344",
    "send-disabled": "#1f3150",
    "warning": "#2a1d10",
    "warning-border": "#7c4a1e",
    "warning-text": "#fdba74",
    "notice": "#14243f",
    "scheme": "dark",
}

LOGO_SVG = (
    '<svg class="kv-logo" viewBox="0 0 48 48" aria-hidden="true">'
    '<circle cx="24" cy="24" r="21.5" fill="#0f172a" stroke="#facc15"'
    ' stroke-width="3"/>'
    '<circle cx="24" cy="24" r="16.5" fill="none" stroke="#facc15"'
    ' stroke-opacity=".35" stroke-width="1"/>'
    '<path d="M18.5 14.5v19M18.5 24.5 29 14.5M21.6 21.6 29.5 33.5"'
    ' stroke="#ffffff" stroke-width="3.6" stroke-linecap="round"'
    ' stroke-linejoin="round" fill="none"/>'
    '</svg>'
)

BASE_CSS = """
html, body, .stApp {
    background: var(--kv-bg) !important;
    color: var(--kv-text);
    color-scheme: var(--kv-scheme);
}

.stApp, .stApp p, .stApp label,
.stApp button, .stApp textarea {
    font-family: system-ui, -apple-system,
                 "Segoe UI", sans-serif;
}

[data-testid="stHeader"] {
    background: transparent;
}

[data-testid="stDecoration"] {
    display: none;
}

.block-container {
    max-width: 820px;
    padding-top: 2.5rem;
    padding-bottom: 1rem;
}

/* Header: navy to indigo, like the site's top bar */

.st-key-kv_header {
    background: var(--kv-header-bg);
    border: 1px solid var(--kv-header-border);
    padding: 14px 18px;
    border-radius: 22px;
    margin-bottom: 10px;
    box-shadow: var(--kv-shadow);
}

.kv-brand {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
}

.kv-logo {
    width: 44px;
    height: 44px;
    flex: 0 0 44px;
    filter: drop-shadow(0 2px 6px rgba(250, 204, 21, .35));
}

.kv-brand-title {
    font-size: 1.3rem;
    font-weight: 800;
    color: var(--kv-header-text);
    line-height: 1.25;
    letter-spacing: -.01em;
}

.kv-brand-sub {
    color: var(--kv-header-sub);
    font-size: .83rem;
    margin-top: 2px;
}

.st-key-kv_header [data-testid="stMarkdownContainer"] p {
    margin: 0;
}

/* Dark mode switch: solid white pill so it reads clearly */

.st-key-kv_theme_pill {
    background: var(--kv-pill-bg);
    border: 1.5px solid var(--kv-pill-border);
    border-radius: 999px;
    padding: 6px 14px 6px 10px;
    box-shadow: 0 2px 8px rgba(15, 23, 42, .06);
    width: auto !important;
    flex: 0 0 auto !important;
}

.st-key-kv_theme_pill label,
.st-key-kv_theme_pill label p,
.st-key-kv_theme_pill [data-testid="stWidgetLabel"] p {
    color: var(--kv-pill-text) !important;
    font-weight: 700 !important;
    font-size: .92rem !important;
}

/* New chat: light solid colour (pink in light mode, ice cyan in dark) */

.st-key-kv_new_chat button {
    background: var(--kv-newchat-bg) !important;
    border: 0 !important;
    color: var(--kv-newchat-text) !important;
    font-weight: 800 !important;
    min-height: 42px !important;
    padding: 0 18px !important;
    border-radius: 999px !important;
    box-shadow: 0 2px 8px rgba(15, 23, 42, .08);
}

.stApp .st-key-kv_new_chat button p,
.stApp .st-key-kv_new_chat button span,
.stApp .st-key-kv_new_chat button div {
    color: var(--kv-newchat-text) !important;
    font-weight: 800 !important;
}

.st-key-kv_new_chat button:hover {
    background: var(--kv-newchat-hover) !important;
}

.st-key-kv_new_chat button:disabled {
    opacity: .6;
}

/* Chat messages */

[data-testid="stChatMessage"] {
    background: var(--kv-panel);
    border: 1px solid var(--kv-panel-border);
    border-radius: 20px;
    border-top-left-radius: 6px;
    padding: 16px;
    gap: 12px;
    box-shadow: var(--kv-shadow);
}

/* The user's own questions: solid violet bubbles on the right */

[class*="st-key-kv_msg_user_"]
[data-testid="stChatMessage"] {
    background: var(--kv-user);
    border-color: var(--kv-user-border);
    flex-direction: row-reverse;
    border-radius: 20px;
    border-top-right-radius: 6px;
    width: fit-content;
    max-width: 90%;
    margin-left: auto;
}

[class*="st-key-kv_msg_user_"] .kv-name {
    text-align: right;
    color: var(--kv-user-label);
}

.stApp [class*="st-key-kv_msg_user_"] [data-testid="stText"],
.stApp [class*="st-key-kv_msg_user_"] [data-testid="stText"] span {
    color: var(--kv-user-text) !important;
}

[data-testid="stChatMessageAvatarImage"] {
    width: 40px;
    height: 40px;
    border-radius: 50%;
}

[data-testid="stChatMessageContent"] {
    min-width: 0;
}

.kv-name {
    color: var(--kv-bot-label);
    font-size: .75rem;
    font-weight: 750;
    text-transform: uppercase;
    letter-spacing: .06em;
    margin-bottom: 4px;
}

.stApp [data-testid="stText"],
.stApp [data-testid="stText"] span {
    color: var(--kv-text) !important;
    font-size: .98rem;
    line-height: 1.65;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
}

[class*="_err"] [data-testid="stChatMessage"] {
    background: var(--kv-warning);
    border-color: var(--kv-warning-border);
}

.stApp [class*="_err"] [data-testid="stText"],
.stApp [class*="_err"] [data-testid="stText"] span {
    color: var(--kv-warning-text) !important;
}

[data-testid="stCaptionContainer"],
[data-testid="stCaptionContainer"] p {
    color: var(--kv-muted) !important;
}

[data-testid="stMarkdownContainer"] {
    color: var(--kv-text);
}

/* General buttons */

[data-testid="stButton"] button,
[data-testid="stLinkButton"] a {
    background: var(--kv-panel);
    border: 1px solid var(--kv-panel-border);
    color: var(--kv-text);
    border-radius: 999px;
    min-height: 40px;
}

[data-testid="stButton"] button p,
[data-testid="stButton"] button span,
[data-testid="stLinkButton"] a p,
[data-testid="stLinkButton"] a span {
    color: inherit !important;
}

[data-testid="stButton"] button:hover,
[data-testid="stLinkButton"] a:hover {
    border-color: var(--kv-accent);
    color: var(--kv-accent);
}

/* Navigation buttons below answers: light solid chips, each a different
   colour (sky, pink, yellow in light mode; cyan, periwinkle, teal in dark). */

[class*="st-key-kv_answer_actions_"] {
    padding-top: 4px;
}

[class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button,
[class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a {
    --chip-bg: var(--kv-chip1-bg);
    --chip-text: var(--kv-chip1-text);
    --chip-hover: var(--kv-chip1-hover);
    background: var(--chip-bg) !important;
    color: var(--chip-text) !important;
    border: 0 !important;
    border-radius: 999px;
    min-height: 44px;
    padding: 0 18px;
    font-weight: 700;
    box-shadow: 0 2px 6px rgba(15, 23, 42, .08);
}

[class*="st-key-kv_answer_actions_"] > div:nth-child(3n+2) button,
[class*="st-key-kv_answer_actions_"] > div:nth-child(3n+2) a {
    --chip-bg: var(--kv-chip2-bg);
    --chip-text: var(--kv-chip2-text);
    --chip-hover: var(--kv-chip2-hover);
}

[class*="st-key-kv_answer_actions_"] > div:nth-child(3n+3) button,
[class*="st-key-kv_answer_actions_"] > div:nth-child(3n+3) a {
    --chip-bg: var(--kv-chip3-bg);
    --chip-text: var(--kv-chip3-text);
    --chip-hover: var(--kv-chip3-hover);
}

.stApp [class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button p,
.stApp [class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button span,
.stApp [class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a p,
.stApp [class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a span {
    color: var(--chip-text) !important;
    font-weight: 700;
}

[class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button:hover,
[class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a:hover {
    background: var(--chip-hover) !important;
    color: var(--chip-text) !important;
}

[class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button:focus-visible,
[class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a:focus-visible {
    outline: 3px solid var(--kv-input-focus);
    outline-offset: 3px;
}

[class*="st-key-kv_answer_actions_"]
[data-testid="stButton"] button:disabled,
[class*="st-key-kv_answer_actions_"]
[data-testid="stLinkButton"] a[aria-disabled="true"] {
    opacity: .55;
}

/* Notices and loading */

.kv-notice {
    background: var(--kv-notice);
    border: 1px solid var(--kv-panel-border);
    color: var(--kv-text);
    border-radius: 14px;
    padding: 12px;
}

.kv-typing {
    color: var(--kv-muted);
    padding-top: 4px;
}

/* Message input */

[data-testid="stBottom"],
[data-testid="stBottom"] > div {
    background: var(--kv-bg) !important;
}

[data-testid="stBottomBlockContainer"] {
    max-width: 820px;
    padding-top: .6rem;
    padding-bottom: 1rem;
}

[data-testid="stChatInput"] > div {
    background: var(--kv-input) !important;
    border: 2px solid var(--kv-input-border) !important;
    border-radius: 28px !important;
    min-height: 58px;
    padding: 4px 8px 4px 12px;
    box-shadow: var(--kv-shadow);
    display: flex;
    align-items: center;
}

[data-testid="stChatInput"] > div:hover {
    border-color: var(--kv-input-focus) !important;
}

[data-testid="stChatInput"] > div:focus-within {
    border-color: var(--kv-input-focus) !important;
    box-shadow: 0 0 0 4px var(--kv-accent-ring), var(--kv-shadow);
}

[data-testid="stChatInput"] > div > div,
[data-testid="stChatInput"] > div > div > div {
    background: transparent !important;
}

[data-testid="stChatInput"] textarea {
    background: transparent !important;
    color: var(--kv-text) !important;
    -webkit-text-fill-color: var(--kv-text) !important;
    caret-color: var(--kv-input-focus);
    font-size: 1rem;
}

[data-testid="stChatInput"] textarea::placeholder {
    color: var(--kv-muted) !important;
    -webkit-text-fill-color: var(--kv-muted) !important;
    opacity: 1;
}

/* Send button: light solid circle, vertically centred in the field */

[data-testid="stChatInputSubmitButton"] {
    background: var(--kv-send-bg) !important;
    color: var(--kv-send-text) !important;
    border-radius: 50% !important;
    width: 42px !important;
    height: 42px !important;
    min-width: 42px !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    align-self: center !important;
    margin: 0 !important;
}

/* The "20/500" character counter takes its own row and pushes the send
   button down, so it is hidden. The 500-character limit still applies. */
[data-testid="stChatInput"] [data-testid="InputInstructions"],
[data-testid="stChatInput"] #stChatInputInstructions {
    display: none !important;
}

[data-testid="stChatInputSubmitButton"] {
    flex-shrink: 0;
}

/* Streamlit switches to a stacked "expanded" layout as soon as the text
   measures a pixel taller than one line, which drops the send button
   to the bottom. Keep text and button side by side, button centred. */
[data-testid="stChatInput"] > div > div {
    flex-direction: row !important;
    align-items: center !important;
    width: 100%;
}

[data-testid="stChatInput"] > div > div > div:first-child {
    flex: 1 1 auto;
    min-width: 0;
}

[data-testid="stChatInput"] > div > div > div:last-child {
    flex: 0 0 auto !important;
    width: auto !important;
    align-items: center;
    justify-content: flex-end;
}

[data-testid="stChatInputSubmitButton"] svg {
    width: 22px;
    height: 22px;
}

[data-testid="stChatInputSubmitButton"]:disabled {
    background: var(--kv-send-disabled) !important;
    color: var(--kv-muted) !important;
}

/* Toast notifications */

[data-testid="stToast"] {
    background: var(--kv-panel) !important;
    color: var(--kv-text) !important;
}

[data-testid="stToast"] p {
    color: var(--kv-text) !important;
}

/* Small screens */

@media (max-width: 640px) {
    .block-container {
        padding: 2rem .85rem .5rem;
    }

    [data-testid="stBottomBlockContainer"] {
        padding: .5rem .85rem .8rem;
    }

    .st-key-kv_header {
        padding: 12px;
    }

    .kv-logo {
        width: 36px;
        height: 36px;
        flex-basis: 36px;
    }

    .kv-brand-title {
        font-size: 1.08rem;
    }

    .kv-brand-sub {
        display: none;
    }

    [data-testid="stChatMessage"] {
        padding: 12px;
        gap: 9px;
    }

    [data-testid="stChatMessageAvatarImage"] {
        width: 34px;
        height: 34px;
    }

    .st-key-kv_theme_pill label p {
        font-size: .82rem !important;
    }

    .st-key-kv_new_chat button {
        padding: 0 14px !important;
    }
}
"""


def apply_theme(dark):
    palette = DARK if dark else LIGHT

    variables = ";".join(
        f"--kv-{key}:{value}"
        for key, value in palette.items()
    )

    st.html(
        "<style>:root{"
        + variables
        + "}"
        + BASE_CSS
        + "</style>"
    )


# ------------------------------------------------------------------
# History and navigation
# ------------------------------------------------------------------

def history_payload(messages):
    history = [
        {
            "role": item["role"],
            "content": item["content"][:2000],
        }
        for item in messages
        if (
            item.get("context")
            and item["role"] in ("user", "assistant")
        )
    ][-HISTORY_MESSAGES:]

    while (
        history
        and sum(
            len(item["content"])
            for item in history
        ) > HISTORY_CHARS
    ):
        del history[:2]

    return history


def navigation_items(data):
    if not isinstance(data, dict):
        return []

    # Fallback answers should never display navigation.
    if data.get("status") != "answered":
        return []

    raw = data.get("navigation")
    candidates = raw if isinstance(raw, list) else [raw]

    items = []
    seen = set()

    for item in candidates:
        if not isinstance(item, dict):
            continue

        route_id = item.get("route_id")

        if route_id in ROUTES and route_id not in seen:
            seen.add(route_id)
            items.append(item)

    return items


def action_url(navigation):
    path = navigation.get("url", "")
    base = urlsplit(WEB_URL)

    if (
        navigation.get("route_id") not in ROUTES
        or not WEB_URL
        or base.scheme not in ("http", "https")
        or not base.netloc
        or not isinstance(path, str)
        or not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(
            character.isspace()
            for character in path
        )
    ):
        return None

    return urljoin(WEB_URL + "/", path)


def select_route(navigation):
    label = ROUTES[navigation["route_id"]][0]

    st.session_state.selected_route = navigation
    st.session_state.toast = (
        f"Preview mode: {label} will open on the KarmaVerse "
        "website once the website connection is configured."
    )


def render_action(navigation, key, disabled=False):
    route_id = navigation.get("route_id")

    if route_id not in ROUTES:
        return

    label, icon = ROUTES[route_id]
    target = action_url(navigation)

    if target:
        st.link_button(
            label,
            target,
            icon=icon,
            disabled=disabled,
        )
    else:
        st.button(
            label,
            key=key,
            icon=icon,
            disabled=disabled,
            help="Preview — website connection pending",
            on_click=select_route,
            args=(navigation,),
        )


# ------------------------------------------------------------------
# Backend requests
# ------------------------------------------------------------------

SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "info@karmaverse.earth")
SUPPORT_PHONE = os.getenv("SUPPORT_PHONE", "+91 70931 98828")
CONTACT_LINE = (
    "For further guidance, please contact the KarmaVerse team "
    f"at {SUPPORT_EMAIL} or call {SUPPORT_PHONE}."
)


def service_message(error):
    if isinstance(error, requests.Timeout):
        return (
            "That took longer than expected. Please try again in a "
            "moment. " + CONTACT_LINE
        )

    if isinstance(error, requests.ConnectionError):
        return (
            "I can't reach the KarmaVerse assistant right now. Please "
            "try again shortly. " + CONTACT_LINE
        )

    response = getattr(error, "response", None)

    status = (
        response.status_code
        if response is not None
        else None
    )

    if status == 422:
        return (
            "Please enter a question containing "
            "between 1 and 500 characters."
        )

    if status == 429:
        return (
            "Too many questions at once. Please wait a moment "
            "and try again."
        )

    if status == 502:
        return (
            "Sorry, I couldn't find a verified answer to that. "
            + CONTACT_LINE
        )

    return (
        "The KarmaVerse assistant is busy right now. Please try "
        "again in a minute. " + CONTACT_LINE
    )


def add_message(
    role,
    content,
    data=None,
    context=False,
    error=False,
):
    st.session_state.messages.append(
        {
            "role": role,
            "content": content,
            "data": data,
            "context": context,
            "error": error,
        }
    )


def submit_question(question):
    user_item = {
        "role": "user",
        "content": question,
        "data": None,
        "context": False,
        "error": False,
    }

    appended = False

    st.session_state.selected_route = None
    st.session_state.document_changed = False

    try:
        document_response = requests.get(
            f"{API_URL}/documents",
            timeout=(5, 15),
        )
        document_response.raise_for_status()

        current_id = document_response.json()[
            "active_document_id"
        ]

        previous_id = (
            st.session_state.history_document_id
        )

        if previous_id != current_id:
            had_context = any(
                message.get("context")
                for message in st.session_state.messages
            )

            reset_conversation()
            st.session_state.document_changed = had_context

        st.session_state.history_document_id = current_id

        history = history_payload(
            st.session_state.messages
        )

        st.session_state.messages.append(user_item)
        appended = True

        response = requests.post(
            f"{API_URL}/chat",
            json={
                "message": question,
                "history": history,
                "history_document_id": current_id,
            },
            timeout=(5, 240),
        )
        response.raise_for_status()

        data = response.json()

        if (
            not isinstance(data, dict)
            or data.get("status") not in (
                "answered",
                "fallback",
            )
            or not isinstance(data.get("answer"), str)
            or not data["answer"].strip()
        ):
            raise ValueError("Invalid chat response")

        # Store only the fields required by the user interface.
        public_data = {
            "status": data["status"],
            "answer": data["answer"],
            "navigation": (
                data.get("navigation")
                if data["status"] == "answered"
                else None
            ),
            "active_document_id": data.get(
                "active_document_id"
            ),
        }

        response_id = public_data["active_document_id"]

        if response_id != current_id:
            reset_conversation()

            st.session_state.document_changed = True
            st.session_state.history_document_id = response_id
            st.session_state.messages.append(user_item)

            add_message(
                "assistant",
                "The reference document changed while I was "
                "answering. Please send your question again.",
                error=True,
            )
            return

        user_item["context"] = True

        add_message(
            "assistant",
            public_data["answer"],
            data=public_data,
            context=True,
        )

    except requests.RequestException as error:
        if not appended:
            st.session_state.messages.append(user_item)

        add_message(
            "assistant",
            service_message(error),
            error=True,
        )

    except (ValueError, KeyError, TypeError):
        if not appended:
            st.session_state.messages.append(user_item)

        add_message(
            "assistant",
            "I couldn't read the service response. "
            "Please try again.",
            error=True,
        )


def queue_question():
    value = st.session_state.get("kv_prompt")

    question = (
        value.strip()
        if isinstance(value, str)
        else ""
    )

    if question and not st.session_state.pending:
        st.session_state.pending = (
            question[:MAX_QUESTION_CHARS]
        )


# ------------------------------------------------------------------
# Page
# ------------------------------------------------------------------

apply_theme(st.session_state.kv_dark_mode)

busy = bool(st.session_state.pending)

with st.container(
    key="kv_header",
    horizontal=True,
    wrap=True,
    vertical_alignment="center",
    gap="small",
):
    st.markdown(
        '<div class="kv-brand">'
        + LOGO_SVG
        + '<div>'
        '<div class="kv-brand-title">Karmaverse Guide</div>'
        '<div class="kv-brand-sub">'
        'A little help. A greener day.'
        '</div>'
        '</div>'
        '</div>',
        unsafe_allow_html=True,
        width="stretch",
    )

    with st.container(key="kv_theme_pill", width="content"):
        st.toggle(
            "Dark mode",
            key="kv_dark_mode",
            disabled=busy,
        )

    st.button(
        "New chat",
        key="kv_new_chat",
        icon=":material/add_comment:",
        disabled=busy,
        on_click=reset_conversation,
    )

# Preserve the selected theme when the page is refreshed.
if st.session_state.kv_dark_mode:
    if st.query_params.get("theme") != "dark":
        st.query_params["theme"] = "dark"

elif "theme" in st.query_params:
    del st.query_params["theme"]

if st.session_state.toast:
    st.toast(
        st.session_state.toast,
        icon=":material/info:",
    )
    st.session_state.toast = None

if st.session_state.document_changed:
    st.markdown(
        '<div class="kv-notice">'
        'The reference document changed, so a fresh '
        'conversation has started.'
        '</div>',
        unsafe_allow_html=True,
    )

for index, message in enumerate(
    st.session_state.messages
):
    is_user = message["role"] == "user"

    suffix = (
        "_err"
        if message.get("error")
        else ""
    )

    with (
        st.container(
            key=(
                f"kv_msg_{message['role']}_"
                f"{index}{suffix}"
            )
        ),
        st.chat_message(
            message["role"],
            avatar=(
                USER_AVATAR
                if is_user
                else ASSISTANT_AVATAR
            ),
        ),
    ):
        name = (
            "You"
            if is_user
            else "KarmaVerse guide"
        )

        st.markdown(
            f'<div class="kv-name">{name}</div>',
            unsafe_allow_html=True,
        )

        # User and backend content are displayed as plain text.
        st.text(message["content"])

        data = message.get("data")

        # Navigation appears only below its corresponding answer.
        # Citations are intentionally not displayed.
        if data and not is_user:
            actions = navigation_items(data)

            if actions:
                with st.container(
                    key=f"kv_answer_actions_{index}",
                    horizontal=True,
                    gap="small",
                ):
                    for navigation in actions:
                        render_action(
                            navigation,
                            (
                                f"answer_{index}_"
                                f"{navigation['route_id']}"
                            ),
                            disabled=busy,
                        )

if busy:
    with (
        st.container(key="kv_msg_user_pending"),
        st.chat_message(
            "user",
            avatar=USER_AVATAR,
        ),
    ):
        st.markdown(
            '<div class="kv-name">You</div>',
            unsafe_allow_html=True,
        )

        st.text(st.session_state.pending)

    with (
        st.container(key="kv_msg_assistant_pending"),
        st.chat_message(
            "assistant",
            avatar=ASSISTANT_AVATAR,
        ),
    ):
        st.markdown(
            '<div class="kv-name">KarmaVerse guide</div>'
            '<div class="kv-typing" role="status" '
            'aria-live="polite">Finding an answer…</div>',
            unsafe_allow_html=True,
        )

st.chat_input(
    (
        "Finding an answer…"
        if busy
        else "Type your question here…"
    ),
    key="kv_prompt",
    max_chars=MAX_QUESTION_CHARS,
    disabled=busy,
    on_submit=queue_question,
)

if busy:
    question = st.session_state.pending
    st.session_state.pending = None

    submit_question(question)
    st.rerun()