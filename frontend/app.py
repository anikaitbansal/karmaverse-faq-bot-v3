"""KarmaVerse assistant frontend."""

import base64
import html
import io
import json
import os
import re
import uuid
import wave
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

# Voice questions (M2): recordings of 1 to 30 seconds. The backend allows
# a small margin to 31 seconds, and so does this screen.
MIN_VOICE_SECONDS = 1.0
MAX_VOICE_SECONDS = 31.0
VOICE_LABEL = "🎤 Voice question"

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

WELCOME = "Hi there! 👋 How can I help you today?"
MENU_HINT = "Choose a topic, or type your question below."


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
            fill="#15803d"/>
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
    st.session_state.pending_audio = None
    st.session_state.toast = None
    # The tap menu: open at the start of a chat, at its first level.
    st.session_state.menu_open = True
    st.session_state.menu_path = []


def start_new_chat():
    reset_conversation()
    # Stop any reply that is being read aloud.
    set_ui_event("reset")


if "messages" not in st.session_state:
    reset_conversation()

for name, default in (
    ("history_document_id", None),
    ("selected_route", None),
    ("document_changed", False),
    ("pending", None),
    ("pending_audio", None),
    ("toast", None),
    ("ui_event", None),
    ("ui_event_id", 0),
    ("ui_speak", None),
    ("menu_open", True),
    ("menu_path", []),
):
    if name not in st.session_state:
        st.session_state[name] = default

# The anonymous ID the backend uses for its per-user voice safeguards.
# Kept in a cookie (set by the read-aloud script), so it survives a page
# refresh; a new browser gets a new random ID. It identifies nobody.
USER_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

if "kv_uid" not in st.session_state:
    cookie_id = st.context.cookies.get("kv_uid", "")
    st.session_state.kv_uid = (
        cookie_id
        if USER_ID.match(cookie_id or "")
        else "web-" + uuid.uuid4().hex
    )

if "kv_dark_mode" not in st.session_state:
    st.session_state.kv_dark_mode = (
        st.query_params.get("theme") == "dark"
    )


# ------------------------------------------------------------------
# Theme
# ------------------------------------------------------------------

# Both modes use KarmaVerse green and the gold of the KarmaCoin.
# Light mode: white page, deep green header with a gold edge, gold
# button, green question bubbles; gold is darkened to amber wherever it
# is used for text so it stays readable on white.
# Dark mode: black page, black-to-green header with a gold edge, gold
# button, labels and links.
# Text on every coloured surface stays readable.
LIGHT = {
    "bg": "#ffffff",
    "page-bg": (
        "radial-gradient(900px 420px at 0% 0%, rgba(34, 197, 94, 0.10), transparent 70%), "
        "radial-gradient(900px 420px at 100% 0%, rgba(250, 204, 21, 0.14), transparent 70%), "
        "#ffffff"
    ),
    "panel": "#ffffff",
    "panel-border": "#e7ecd9",
    "bot-edge": "#eab308",
    "text": "#0f172a",
    "muted": "#64748b",
    "accent": "#ca8a04",
    "accent-ring": "rgba(234, 179, 8, 0.25)",
    "shadow": "0 6px 20px rgba(22, 101, 52, 0.08)",
    "header-bg": "linear-gradient(115deg, #052e16 0%, #14532d 50%, #16a34a 100%)",
    "header-border": "rgba(234, 179, 8, 0.65)",
    "header-text": "#ffffff",
    "header-sub": "#fde68a",
    "pill-bg": "rgba(250, 204, 21, 0.10)",
    "pill-text": "#fef9c3",
    "pill-border": "rgba(250, 204, 21, 0.45)",
    "newchat-bg": "#facc15",
    "newchat-hover": "#fde047",
    "newchat-text": "#0a0a0a",
    "user": "linear-gradient(135deg, #16a34a 0%, #15803d 100%)",
    "user-border": "#15803d",
    "user-text": "#ffffff",
    "user-label": "#fef08a",
    "bot-label": "#a16207",
    "chip1-bg": "#dcfce7", "chip1-text": "#166534", "chip1-hover": "#bbf7d0",
    "chip2-bg": "#facc15", "chip2-text": "#1a1a1a", "chip2-hover": "#fde047",
    "chip3-bg": "#fef3c7", "chip3-text": "#854d0e", "chip3-hover": "#fde68a",
    "input": "#ffffff",
    "input-border": "#e5e7eb",
    "input-focus": "#eab308",
    "send-bg": "#facc15",
    "send-text": "#0a0a0a",
    "send-disabled": "#e5e7eb",
    "warning": "#fff7ed",
    "warning-border": "#fed7aa",
    "warning-text": "#9a3412",
    "notice": "#fefce8",
    "link": "#15803d",
    "row-bg": "rgba(22, 163, 74, 0.05)",
    "row-border": "rgba(22, 163, 74, 0.16)",
    "row-value-bg": "#fef9c3",
    "row-value-text": "#854d0e",
    "scheme": "light",
}

DARK = {
    "bg": "#050505",
    "page-bg": (
        "radial-gradient(900px 420px at 0% 0%, rgba(34, 197, 94, 0.12), transparent 70%), "
        "radial-gradient(900px 420px at 100% 0%, rgba(250, 204, 21, 0.08), transparent 70%), "
        "#050505"
    ),
    "panel": "#111111",
    "panel-border": "#1f2a1f",
    "bot-edge": "#facc15",
    "text": "#f5f5f5",
    "muted": "#a3a3a3",
    "accent": "#facc15",
    "accent-ring": "rgba(250, 204, 21, 0.22)",
    "shadow": "0 6px 20px rgba(0, 0, 0, 0.55)",
    "header-bg": "linear-gradient(115deg, #0a0a0a 0%, #0f2a17 55%, #166534 100%)",
    "header-border": "rgba(250, 204, 21, 0.45)",
    "header-text": "#ffffff",
    "header-sub": "#fde68a",
    "pill-bg": "rgba(250, 204, 21, 0.08)",
    "pill-text": "#fef9c3",
    "pill-border": "rgba(250, 204, 21, 0.40)",
    "newchat-bg": "#facc15",
    "newchat-hover": "#fde047",
    "newchat-text": "#0a0a0a",
    "user": "linear-gradient(135deg, #166534 0%, #14532d 100%)",
    "user-border": "#22c55e",
    "user-text": "#f0fdf4",
    "user-label": "#bbf7d0",
    "bot-label": "#facc15",
    "chip1-bg": "#14532d", "chip1-text": "#bbf7d0", "chip1-hover": "#166534",
    "chip2-bg": "#facc15", "chip2-text": "#1a1a1a", "chip2-hover": "#fde047",
    "chip3-bg": "#3f3a10", "chip3-text": "#fef08a", "chip3-hover": "#524a14",
    "input": "#0d0d0d",
    "input-border": "#2e2e2e",
    "input-focus": "#facc15",
    "send-bg": "#facc15",
    "send-text": "#0a0a0a",
    "send-disabled": "#262626",
    "warning": "#2a1d10",
    "warning-border": "#7c4a1e",
    "warning-text": "#fdba74",
    "notice": "#14140a",
    "link": "#facc15",
    "row-bg": "rgba(255, 255, 255, 0.03)",
    "row-border": "rgba(250, 204, 21, 0.16)",
    "row-value-bg": "rgba(250, 204, 21, 0.14)",
    "row-value-text": "#fde68a",
    "scheme": "dark",
}

LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">'
    '<circle cx="24" cy="24" r="21.5" fill="#0a0a0a" stroke="#facc15"'
    ' stroke-width="3"/>'
    '<circle cx="24" cy="24" r="16.5" fill="none" stroke="#facc15"'
    ' stroke-opacity=".35" stroke-width="1"/>'
    '<path d="M18.5 14.5v19M18.5 24.5 29 14.5M21.6 21.6 29.5 33.5"'
    ' stroke="#ffffff" stroke-width="3.6" stroke-linecap="round"'
    ' stroke-linejoin="round" fill="none"/>'
    '</svg>'
)

# st.html removes inline <svg> tags, so the logo is shown as an image.
LOGO_IMG = (
    f'<img class="kv-logo" src="{svg_uri(LOGO_SVG)}" alt="" '
    'aria-hidden="true">'
)

BASE_CSS = """
html, body {
    background: var(--kv-bg) !important;
    color: var(--kv-text);
    color-scheme: var(--kv-scheme);
}

/* Soft colour glows in the top corners so the page isn't flat. */
.stApp {
    background: var(--kv-page-bg) !important;
    background-attachment: fixed !important;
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

/* Header: deep green bar (light mode) or black-to-green bar (dark mode),
   both with a gold edge. Brand on the left, controls on the right, both
   vertically centred. */

.st-key-kv_header {
    background: var(--kv-header-bg);
    border: 1px solid var(--kv-header-border);
    padding: 14px 18px;
    border-radius: 22px;
    margin-bottom: 10px;
    box-shadow: var(--kv-shadow);
}

.st-key-kv_header {
    align-items: center !important;
    justify-content: space-between !important;
}

.st-key-kv_header [data-testid="stElementContainer"]:has(.kv-brand),
.st-key-kv_header [data-testid="stHtml"]:has(.kv-brand) {
    flex: 1 1 auto !important;
    width: auto !important;
    min-width: 0;
    margin: 0 !important;
    display: flex;
    align-items: center;
}

.kv-brand {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
    margin: 0;
}

.kv-brand-text {
    display: flex;
    flex-direction: column;
    justify-content: center;
    min-width: 0;
}

.st-key-kv_header_controls {
    flex: 0 0 auto !important;
    width: auto !important;
    margin-left: auto;
    align-items: center !important;
    justify-content: flex-end;
}

.st-key-kv_header_controls [data-testid="stElementContainer"] {
    width: auto !important;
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
    line-height: 1.3;
    margin-top: 2px;
}

.st-key-kv_header [data-testid="stMarkdownContainer"] p {
    margin: 0;
}

/* Dark mode switch: see-through pill on the header */

.st-key-kv_theme_pill {
    background: var(--kv-pill-bg);
    border: 1.5px solid var(--kv-pill-border);
    border-radius: 999px;
    padding: 6px 14px 6px 10px;
    width: auto !important;
    flex: 0 0 auto !important;
    min-height: 42px;
    display: flex;
    align-items: center;
}

.st-key-kv_theme_pill [data-testid="stElementContainer"],
.st-key-kv_theme_pill [data-testid="stCheckbox"],
.st-key-kv_theme_pill label {
    margin: 0 !important;
}

.st-key-kv_theme_pill label {
    white-space: nowrap;
}

.st-key-kv_theme_pill label,
.st-key-kv_theme_pill label p,
.st-key-kv_theme_pill [data-testid="stWidgetLabel"] p {
    color: var(--kv-pill-text) !important;
    font-weight: 700 !important;
    font-size: .92rem !important;
}

/* New chat: gold with black text in both modes */

.st-key-kv_new_chat button {
    background: var(--kv-newchat-bg) !important;
    border: 0 !important;
    color: var(--kv-newchat-text) !important;
    font-weight: 800 !important;
    min-height: 42px !important;
    padding: 0 18px !important;
    border-radius: 999px !important;
    box-shadow: none;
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

/* The user's own questions: green bubbles on the right */

/* The bot's answers get a gold edge on the left. */
[class*="st-key-kv_msg_assistant_"]
[data-testid="stChatMessage"] {
    border-left: 3px solid var(--kv-bot-edge);
}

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
.stApp [class*="st-key-kv_msg_user_"] [data-testid="stText"] span,
.stApp [class*="st-key-kv_msg_user_"] .kv-text {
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

/* Bot answers are rendered as HTML so the email address and phone
   number can be links; they look the same as plain text otherwise. */
.kv-text {
    color: var(--kv-text);
    font-size: .98rem;
    line-height: 1.65;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
}

/* Answers with lists: bullet points, and "name: value" lines (like the
   streak tiers) shown as neat rows with the value in a gold pill. */
.kv-rich {
    white-space: normal;
}

.kv-p {
    margin: 0 0 .55rem 0;
}

.kv-p:last-child {
    margin-bottom: 0;
}

.stApp .kv-list {
    list-style: none;
    margin: .2rem 0 .65rem 0 !important;
    padding: 0 !important;
    display: flex;
    flex-direction: column;
    gap: 6px;
}

.kv-list:last-child {
    margin-bottom: 0;
}

.stApp .kv-li {
    position: relative;
    padding-left: 1.15rem;
    margin: 0 !important;
}

.kv-li::before {
    content: "";
    position: absolute;
    left: .2rem;
    top: .68em;
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--kv-bot-edge);
}

.stApp .kv-li.kv-sub {
    margin-left: 1.15rem !important;
}

.kv-li.kv-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 4px 12px;
    padding: 7px 8px 7px 12px;
    border-radius: 12px;
    background: var(--kv-row-bg);
    border: 1px solid var(--kv-row-border);
}

.kv-li.kv-row::before {
    display: none;
}

.kv-row-label {
    flex: 1 1 auto;
    min-width: 0;
}

.kv-row-value {
    font-weight: 700;
    white-space: nowrap;
    padding: 2px 11px;
    border-radius: 999px;
    background: var(--kv-row-value-bg);
    color: var(--kv-row-value-text);
}

.stApp .kv-text a.kv-link {
    color: var(--kv-link) !important;
    font-weight: 650;
    text-decoration: underline;
    text-underline-offset: 2px;
    white-space: nowrap;
    cursor: pointer;
}

.stApp .kv-text a.kv-link:hover {
    text-decoration-thickness: 2px;
}

.stApp .kv-text a.kv-link:focus-visible {
    outline: 2px solid var(--kv-input-focus);
    outline-offset: 2px;
    border-radius: 4px;
}

/* Leave room above a question when it is scrolled into view, so it is
   not hidden under Streamlit's top bar. */
[class*="st-key-kv_msg_user_"] {
    scroll-margin-top: 72px;
}

/* Holds the small scroll / focus script; takes no space on the page. */
.st-key-kv_scripts {
    display: none !important;
}

[class*="_err"] [data-testid="stChatMessage"] {
    background: var(--kv-warning);
    border-color: var(--kv-warning-border);
}

.stApp [class*="_err"] [data-testid="stText"],
.stApp [class*="_err"] [data-testid="stText"] span,
.stApp [class*="_err"] .kv-text {
    color: var(--kv-warning-text) !important;
}

.stApp [class*="_err"] .kv-text a.kv-link {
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

/* The tap menu */

.st-key-kv_menu {
    background: var(--kv-panel);
    border: 1px solid var(--kv-panel-border);
    border-radius: 20px;
    padding: 14px 16px 16px;
    box-shadow: var(--kv-shadow);
}

.kv-menu-title {
    color: var(--kv-muted);
    font-size: .88rem;
    font-weight: 650;
    padding-bottom: 4px;
}

.stApp .st-key-kv_menu [class*="st-key-kv_menu_item_"] button {
    background: var(--kv-row-bg);
    border: 1.5px solid var(--kv-row-border);
    font-weight: 650;
    min-height: 42px;
    padding: 0 16px;
    justify-content: flex-start;
    border-radius: 14px;
}

.stApp .st-key-kv_menu [class*="st-key-kv_menu_item_"] button > div {
    justify-content: flex-start;
}

.stApp .st-key-kv_menu [class*="st-key-kv_menu_item_"] button:hover {
    border-color: var(--kv-accent);
}

.stApp .st-key-kv_menu button:focus-visible,
.stApp .st-key-kv_menu_open button:focus-visible {
    outline: 3px solid var(--kv-input-focus);
    outline-offset: 2px;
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

/* Voice (M2): the mic in the chat box, and the Listen/Stop button under
   each bot reply (shown only when the browser has a built-in voice). */

[data-testid="stChatInputMicButton"],
[data-testid="stChatInputCancelButton"],
[data-testid="stChatInputApproveButton"] {
    border-radius: 50% !important;
    width: 42px !important;
    height: 42px !important;
    min-width: 42px !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    align-self: center !important;
    flex-shrink: 0;
    color: var(--kv-link) !important;
}

[data-testid="stChatInputMicButton"]:hover {
    background: var(--kv-accent-ring) !important;
}

[data-testid="stChatInputApproveButton"] {
    background: var(--kv-send-bg) !important;
    color: var(--kv-send-text) !important;
}

[data-testid="stChatInputMicButton"]:disabled {
    color: var(--kv-muted) !important;
}

.kv-listen-row {
    padding-top: 6px;
}

.kv-listen {
    display: none;
    align-items: center;
    gap: 6px;
    min-height: 32px;
    padding: 0 12px;
    border-radius: 999px;
    border: 1px solid var(--kv-panel-border);
    background: transparent;
    color: var(--kv-link);
    font: inherit;
    font-size: .85rem;
    font-weight: 600;
    cursor: pointer;
}

html.kv-tts .kv-listen {
    display: inline-flex;
}

.kv-listen:hover {
    border-color: var(--kv-accent);
}

.kv-listen:focus-visible {
    outline: 3px solid var(--kv-input-focus);
    outline-offset: 2px;
}

.kv-listen.kv-speaking {
    background: var(--kv-accent-ring);
    border-color: var(--kv-accent);
}

.kv-listen-icon {
    font-size: .7rem;
}

.kv-mic-notice {
    position: fixed;
    left: 50%;
    bottom: 96px;
    transform: translateX(-50%);
    max-width: min(92vw, 560px);
    z-index: 1000;
    background: var(--kv-warning);
    border: 1px solid var(--kv-warning-border);
    color: var(--kv-warning-text);
    border-radius: 14px;
    padding: 10px 14px;
    box-shadow: var(--kv-shadow);
    display: none;
}

.kv-mic-notice.kv-show {
    display: block;
}

/* Holds the read-aloud script; takes no space on the page. */
.st-key-kv_speech {
    display: none !important;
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
        row-gap: 10px !important;
    }

    /* Brand on its own row, the two controls side by side below it,
       each taking half the width, so the header stays balanced. */
    .st-key-kv_header [data-testid="stElementContainer"]:has(.kv-brand),
    .st-key-kv_header [data-testid="stHtml"]:has(.kv-brand) {
        flex: 1 1 100% !important;
        width: 100% !important;
    }

    .st-key-kv_header
    [data-testid="stLayoutWrapper"]:has(> .st-key-kv_header_controls),
    .st-key-kv_header_controls {
        flex: 1 1 100% !important;
        width: 100% !important;
        margin-left: 0;
    }

    .st-key-kv_header_controls > div {
        flex: 1 1 0 !important;
        width: auto !important;
        min-width: 0;
    }

    .st-key-kv_header_controls .st-key-kv_theme_pill {
        flex: 1 1 auto !important;
        width: 100% !important;
        justify-content: center;
    }

    .st-key-kv_header_controls .st-key-kv_new_chat [data-testid="stButton"],
    .st-key-kv_header_controls .st-key-kv_new_chat button {
        width: 100% !important;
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
        font-size: .78rem;
    }

    .stApp .kv-li.kv-sub {
        margin-left: 0 !important;
    }

    .kv-li.kv-row {
        padding: 7px 8px 7px 10px;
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
SUPPORT_PHONE = os.getenv("SUPPORT_PHONE", "+91 99071 91928")
CONTACT_LINE = (
    "For further guidance, please contact the KarmaVerse team "
    f"at {SUPPORT_EMAIL} or call {SUPPORT_PHONE}."
)

# Voice messages shown (and read aloud) by this screen itself. All other
# voice messages come from the backend with their own read-aloud text.
MSG_DIDNT_CATCH = "I didn't catch that. Please tap the mic and try again."
MSG_TOO_LONG = (
    "That was longer than 30 seconds. Please ask your question again "
    "in a shorter way."
)
MSG_MIC_BLOCKED = (
    "Please allow the microphone for this site to ask by voice, or type "
    "your question."
)
MSG_VOICE_BUSY = (
    "Voice questions are busy right now. Please try again in a minute, "
    "or type your question. " + CONTACT_LINE
)

EMOJI = re.compile(
    "[\U0001F000-\U0001FBFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
    "\uFE0E\uFE0F\u200D\u20E3]+"
)


def spoken_contact(text):
    """This screen's own fixed messages, as they should be read aloud.
    Bot replies come with their read-aloud text from the backend."""
    local, _, domain = SUPPORT_EMAIL.partition("@")
    email = f"{local} at {domain.replace('.', ' dot ')}"
    # Digit by digit in groups, or the voice reads "99071" as
    # "ninety-nine thousand and seventy-one".
    groups = re.findall(r"\d+", SUPPORT_PHONE)
    phone = ("plus " if SUPPORT_PHONE.strip().startswith("+") else "") + (
        ", ".join(" ".join(group) for group in groups)
    )

    text = text.replace(SUPPORT_EMAIL, email)
    text = text.replace(SUPPORT_PHONE, phone)
    text = EMOJI.sub(" ", text)
    return " ".join(text.split())


# Email addresses and phone numbers (with a + country code) in bot replies
# become links: mailto: opens the email app with the address filled in,
# tel: starts a call on phones.
CONTACT_PATTERN = re.compile(
    r"(?P<email>[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
    r"\.[A-Za-z]{2,})"
    r"|(?P<phone>\+\d{1,3}(?:[ -]?\d){8,12})"
)


def plain_html(text):
    """Text as safe HTML, with nothing turned into a link."""
    return '<div class="kv-text">' + html.escape(text) + "</div>"


def linkify(text):
    """Escaped text with email addresses and phone numbers as links."""
    parts = []
    last = 0

    for match in CONTACT_PATTERN.finditer(text):
        parts.append(html.escape(text[last:match.start()]))

        value = match.group(0)

        if match.group("email"):
            href = "mailto:" + value
            label = "Email " + value
        else:
            href = "tel:+" + re.sub(r"\D", "", value)
            label = "Call " + value

        parts.append(
            f'<a class="kv-link" href="{html.escape(href, quote=True)}" '
            f'aria-label="{html.escape(label, quote=True)}">'
            f"{html.escape(value)}</a>"
        )
        last = match.end()

    parts.append(html.escape(text[last:]))

    return "".join(parts)


# "- item" lines become bullet points; an indented "  - item" is a
# sub-point. "Name: short value with a number" items (like
# "Seedling (Bronze), day 1-2: 100 coins = ₹1") become rows with the
# value in a pill.
LIST_LINE = re.compile(r"^(?P<indent>[ \t]*)[-*•][ \t]+(?P<body>\S.*)$")
ROW_ITEM = re.compile(r"^(?P<label>.+?):[ \t]+(?P<value>[^:]{1,28})$")


def reply_html(text):
    """Bot reply as safe HTML: paragraphs, bullet lists and links.

    Everything is escaped first (in linkify), so text from the backend
    can never add its own HTML; only the tags built here are added.
    """
    blocks = []
    paragraph = []
    items = []

    def close_paragraph():
        if paragraph:
            blocks.append(
                '<p class="kv-p">'
                + "<br>".join(linkify(line) for line in paragraph)
                + "</p>"
            )
            paragraph.clear()

    def close_list():
        if items:
            blocks.append('<ul class="kv-list">' + "".join(items) + "</ul>")
            items.clear()

    for line in text.split("\n"):
        item = LIST_LINE.match(line)

        if item:
            close_paragraph()

            body = item.group("body").strip()
            row = ROW_ITEM.match(body)
            classes = ["kv-li"]

            if len(item.group("indent").expandtabs(4)) >= 2:
                classes.append("kv-sub")

            if row and re.search(r"\d", row.group("value")):
                classes.append("kv-row")
                inner = (
                    '<span class="kv-row-label">'
                    # Keep ranges like "day 1-2" on one line.
                    + linkify(
                        re.sub(
                            r"(?<=\d)-(?=\d)",
                            "\u2011",
                            row.group("label").strip(),
                        )
                    )
                    + '</span><span class="kv-row-value">'
                    + linkify(row.group("value").strip())
                    + "</span>"
                )
            else:
                inner = linkify(body)

            items.append(f'<li class="{" ".join(classes)}">{inner}</li>')

        elif line.strip():
            close_list()
            paragraph.append(line.strip())

        else:
            close_list()
            close_paragraph()

    close_list()
    close_paragraph()

    return '<div class="kv-text kv-rich">' + "".join(blocks) + "</div>"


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

    # Refusals with a code (M3 per-user limits: "Please wait for the
    # answer...", "You're asking very quickly...", the daily limit) carry
    # their own message, the same on every screen.
    try:
        detail = response.json().get("detail") if response is not None else None
    except (ValueError, AttributeError):
        detail = None

    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return detail["message"]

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
    speech=None,
    voice=False,
):
    st.session_state.messages.append(
        {
            "role": role,
            "content": content,
            "data": data,
            "context": context,
            "error": error,
            # What the Listen button reads.
            "speech": (
                speech
                if speech is not None
                else spoken_contact(content)
            ),
            # The user's question was spoken (shown with a mic mark).
            "voice": voice,
        }
    )


# ------------------------------------------------------------------
# Tap menu (token cut, step 7): ready answers, no AI
# ------------------------------------------------------------------

@st.cache_data(ttl=30, show_spinner=False)
def load_menu():
    """The menu from the backend; empty (not shown) if it can't be read."""
    try:
        response = requests.get(f"{API_URL}/menu", timeout=(3, 8))
        response.raise_for_status()
        data = response.json()

        if isinstance(data.get("items"), list):
            return data
    except (requests.RequestException, ValueError, AttributeError):
        pass

    return {"active_document_id": None, "items": []}


def menu_level(items, path):
    """The titles and items of the level that is open."""
    titles = []

    for title in path:
        group = next(
            (
                item for item in items
                if item.get("label") == title and "items" in item
            ),
            None,
        )

        # The menu changed: show what is still there.
        if group is None:
            break

        titles.append(title)
        items = group["items"]

    return titles, items


def open_menu(path):
    st.session_state.menu_open = True
    st.session_state.menu_path = path


def same_document(document_id):
    """A conversation is tied to one reference PDF (as in
    submit_question)."""
    previous_id = st.session_state.history_document_id

    if previous_id is not None and previous_id != document_id:
        path = st.session_state.menu_path
        reset_conversation()
        st.session_state.menu_path = path
        st.session_state.document_changed = True

    st.session_state.history_document_id = document_id


def tap_prompt(item, document_id):
    """A menu item whose answer depends on what the user types next. Both
    messages are kept as context, so the AI knows what "old laptop" is
    about."""
    st.session_state.document_changed = False
    same_document(document_id)
    add_message("user", item["question"], context=True)
    add_message("assistant", item["prompt"], context=True)
    st.session_state.menu_open = False
    set_ui_event("answered")


def tap_question(question):
    """Show the ready answer of a tapped question."""
    st.session_state.selected_route = None
    st.session_state.document_changed = False

    try:
        response = requests.post(
            f"{API_URL}/menu/answer",
            json={
                "question": question,
                "user_id": st.session_state.kv_uid,
            },
            timeout=(5, 15),
        )
        response.raise_for_status()
        data = response.json()

        if not isinstance(data.get("answer"), str) or not data["answer"].strip():
            raise ValueError("Invalid menu answer")
    except requests.RequestException as error:
        add_message("user", question)
        add_message("assistant", service_message(error), error=True)
    except (ValueError, AttributeError):
        add_message("user", question)
        add_message(
            "assistant",
            "I couldn't read the service response. Please try again.",
            error=True,
        )
    else:
        same_document(data.get("active_document_id"))
        # Kept as context, so a typed follow-up ("how long does that
        # take?") is understood.
        add_message("user", question, context=True)
        add_message(
            "assistant",
            data["answer"],
            data=data,
            context=True,
            speech=data.get("speech") or None,
        )

    # "sent": scroll to the question and stop any reply being read aloud.
    set_ui_event("sent")


def render_menu():
    menu = load_menu()

    if not menu["items"]:
        return

    if not st.session_state.menu_open:
        st.button(
            "Menu",
            key="kv_menu_open",
            icon=":material/apps:",
            on_click=open_menu,
            args=([],),
        )
        return

    titles, items = menu_level(menu["items"], st.session_state.menu_path)

    with st.container(key="kv_menu", gap="small"):
        st.markdown(
            '<div class="kv-menu-title">'
            + html.escape(" › ".join(titles) or MENU_HINT)
            + "</div>",
            unsafe_allow_html=True,
        )

        # One below the other, so the list is easy to scan on a phone.
        with st.container(key="kv_menu_items", gap="xsmall"):
            for item in items:
                if "items" in item:
                    action, args = open_menu, ([*titles, item["label"]],)
                elif "prompt" in item:
                    action = tap_prompt
                    args = (item, menu["active_document_id"])
                else:
                    action, args = tap_question, (item["question"],)

                st.button(
                    item["label"],
                    key="kv_menu_item_" + "_".join(
                        re.sub(r"\W+", "-", part)
                        for part in (*titles, item["label"])
                    ),
                    icon=item.get("icon"),
                    width="stretch",
                    on_click=action,
                    args=args,
                )

            if titles:
                st.button(
                    "Back",
                    key="kv_menu_back",
                    icon=":material/arrow_back:",
                    on_click=open_menu,
                    args=(titles[:-1],),
                )


def submit_question(question, voice=False):
    user_item = {
        "role": "user",
        "content": question,
        "data": None,
        "context": False,
        "error": False,
        "voice": voice,
    }

    appended = False

    st.session_state.selected_route = None
    st.session_state.document_changed = False

    try:
        document_response = requests.get(
            # M4 step 1: the light check (one saved line, no lock).
            f"{API_URL}/documents/active",
            timeout=(5, 15),
        )
        document_response.raise_for_status()

        current_id = document_response.json()[
            "active_document_id"
        ]

        previous_id = (
            st.session_state.history_document_id
        )

        # A conversation is tied to one reference PDF. previous_id is None
        # before the first answer (or after New chat): nothing to clear
        # then, so refused voice attempts above stay on screen.
        if previous_id is not None and previous_id != current_id:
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
                # Lets this user record the next voice question once
                # this one is answered.
                "user_id": st.session_state.kv_uid,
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
            "speech": (
                data.get("speech")
                if isinstance(data.get("speech"), str)
                and data["speech"].strip()
                else spoken_contact(data["answer"])
            ),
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
            speech=public_data["speech"],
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


def wav_seconds(data):
    """Length of the chat box's WAV recording, or None if unreadable."""
    try:
        with wave.open(io.BytesIO(data)) as recording:
            rate = recording.getframerate()
            return recording.getnframes() / rate if rate else None
    except (wave.Error, EOFError):
        return None


def refuse_voice(message, speech=None):
    """A voice question that can't be answered: show the mic mark as the
    user's message and the reason as the bot's reply."""
    add_message("user", VOICE_LABEL, voice=True)
    add_message("assistant", message, error=True, speech=speech)


def voice_refusal(response):
    """The backend's message for a refused recording (error codes in
    backend/voice_service.py)."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None

    if (
        isinstance(detail, dict)
        and isinstance(detail.get("message"), str)
    ):
        return detail["message"], detail.get("speech")

    return MSG_VOICE_BUSY, None


def submit_voice_question(audio, heard_slot, typing_slot):
    """Step 1: send the recording, get the heard words and show them as
    the user's message. Step 2: ask them like a typed question."""
    try:
        response = requests.post(
            f"{API_URL}/voice/transcribe",
            data=audio,
            headers={
                "X-User-Id": st.session_state.kv_uid,
                "Content-Type": "audio/wav",
            },
            timeout=(5, 120),
        )
    except requests.RequestException:
        refuse_voice(MSG_VOICE_BUSY)
        return

    if response.status_code != 200:
        refuse_voice(*voice_refusal(response))
        return

    try:
        question = str(response.json().get("text", "")).strip()
    except (ValueError, AttributeError):
        question = ""

    if not question:
        refuse_voice(MSG_DIDNT_CATCH)
        return

    question = question[:MAX_QUESTION_CHARS]

    heard_slot.html(plain_html(question))
    typing_slot.markdown(
        '<div class="kv-name">KarmaVerse guide</div>'
        '<div class="kv-typing" role="status" '
        'aria-live="polite">Finding an answer…</div>',
        unsafe_allow_html=True,
    )

    submit_question(question, voice=True)


def set_ui_event(kind, speak_last=False):
    """Ask the next page run to scroll (and maybe refocus the input).
    speak_last: read the newest bot reply aloud (after a spoken question)."""
    st.session_state.ui_event_id += 1
    st.session_state.ui_event = kind
    st.session_state.ui_speak = None

    if speak_last:
        for index in range(len(st.session_state.messages) - 1, -1, -1):
            message = st.session_state.messages[index]

            if message["role"] == "assistant":
                st.session_state.ui_speak = (
                    index,
                    message.get("speech") or "",
                )
                break


UI_SCRIPT = """
<script>
(function () {
  var kind = "%(kind)s";  /* event %(event_id)s */
  var doc = window.document;
  var speakText = %(speak_text)s;
  var speakId = %(speak_id)s;

  /* M2: a new question or a new chat stops any reply being read. After
     a spoken question, the answer is read aloud (the script that does the
     reading may still be loading, so it is retried for 2 seconds). */
  if (kind === "sent" || kind === "reset") {
    if (window.kvSpeech) { window.kvSpeech.stop(); }
  }

  function speakWhenReady(triesLeft) {
    if (window.kvSpeech) {
      window.kvSpeech.speak(speakText, speakId);
    } else if (triesLeft > 0) {
      setTimeout(function () { speakWhenReady(triesLeft - 1); }, 100);
    }
  }

  if (speakText) {
    speakWhenReady(20);
  }

  /* KAR-697: bring the latest question into view, with the answer (or
     "Finding an answer...") below it, even if the user had scrolled up. */
  function scrollToLatest() {
    var items = doc.querySelectorAll('[class*="st-key-kv_msg_user_"]');
    var target = items.length ? items[items.length - 1] : null;
    if (target) {
      target.scrollIntoView({block: "start", behavior: "smooth"});
    }
  }

  /* KAR-695: the input is locked while an answer is loading, which drops
     the cursor. Once the answer is shown, put the cursor back so the user
     can type the next question straight away. Skipped on touch screens
     (it would open the keyboard over the answer) and when the user has
     already clicked something else. */
  function focusInput(triesLeft) {
    var box = doc.querySelector('[data-testid="stChatInput"] textarea');
    var active = doc.activeElement;
    var elsewhere = active && active !== doc.body && active !== box;
    if (elsewhere) {
      return;
    }
    if (box && !box.disabled) {
      box.focus({preventScroll: true});
      return;
    }
    if (triesLeft > 0) {
      setTimeout(function () { focusInput(triesLeft - 1); }, 100);
    }
  }

  setTimeout(scrollToLatest, 60);
  setTimeout(scrollToLatest, 450);

  if (kind === "answered"
      && window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
    focusInput(20);
  }
})();
</script>
"""


def js_value(value):
    """A Python value as a JavaScript literal, safe inside <script>."""
    return json.dumps(value).replace("</", "<\\/")


def render_ui_event():
    kind = st.session_state.ui_event

    if not kind:
        return

    speak = st.session_state.ui_speak
    st.session_state.ui_event = None
    st.session_state.ui_speak = None

    with st.container(key="kv_scripts"):
        st.html(
            UI_SCRIPT % {
                "kind": kind,
                "event_id": st.session_state.ui_event_id,
                "speak_text": js_value(speak[1] if speak else ""),
                "speak_id": js_value(str(speak[0]) if speak else ""),
            },
            unsafe_allow_javascript=True,
        )


# The browser's own voice reads replies aloud (M2, subtopic 2): free, on
# the device, nothing sent anywhere. Installed once per page; it survives
# Streamlit's reruns. Listen/Stop buttons are plain in-page buttons, since
# a Streamlit button reloads the page and would cut the voice off.
SPEECH_SCRIPT = """
<script>
(function () {
  var w = window;
  var doc = w.document;

  /* The anonymous user ID, kept for a year so a refresh keeps it. */
  var uid = %(uid)s;
  if (uid && !/(?:^|; )kv_uid=/.test(doc.cookie)) {
    doc.cookie = "kv_uid=" + uid + "; path=/; max-age=31536000; SameSite=Lax";
  }

  if (w.kvSpeech) { return; }

  var micMessage = %(mic_message)s;
  var micSpeech = %(mic_speech)s;
  var synth = w.speechSynthesis;

  if (!synth || typeof w.SpeechSynthesisUtterance === "undefined") {
    /* No built-in voice: the Listen buttons stay hidden. */
    w.kvSpeech = {speak: function () {}, stop: function () {}};
    return;
  }

  doc.documentElement.classList.add("kv-tts");

  var current = null;   /* id of the reply being read, or null */
  var token = null;     /* changes on every new reading */

  /* Indian English first, then UK, then US, then any English; within a
     language the device's default voice (decided 8 Dec 2026). */
  function pickVoice() {
    var voices = synth.getVoices() || [];
    function lang(v) { return (v.lang || "").replace("_", "-").toLowerCase(); }
    function find(test) {
      var fallback = null;
      for (var i = 0; i < voices.length; i++) {
        if (test(lang(voices[i]))) {
          if (voices[i]["default"]) { return voices[i]; }
          if (!fallback) { fallback = voices[i]; }
        }
      }
      return fallback;
    }
    return find(function (l) { return l === "en-in"; })
      || find(function (l) { return l === "en-gb"; })
      || find(function (l) { return l === "en-us"; })
      || find(function (l) { return l.indexOf("en") === 0; });
  }

  if (synth.onvoiceschanged !== undefined) {
    synth.onvoiceschanged = function () { synth.getVoices(); };
  }
  synth.getVoices();

  /* Chrome stops long readings after about 15 seconds, so the text is
     read a few sentences at a time. */
  function pieces(text) {
    var sentences = text.match(/[^.!?]+[.!?]*\\s*/g) || [text];
    var out = [];
    var part = "";
    for (var i = 0; i < sentences.length; i++) {
      if (part && (part + sentences[i]).length > 200) {
        out.push(part);
        part = "";
      }
      part += sentences[i];
    }
    if (part.trim()) { out.push(part); }
    return out;
  }

  function showButtons() {
    var buttons = doc.querySelectorAll(".kv-listen");
    for (var i = 0; i < buttons.length; i++) {
      var b = buttons[i];
      var on = current !== null
        && b.getAttribute("data-kv-listen") === String(current);
      /* Only change what differs: every change is seen by the watcher
         below, and rewriting the same text would set it off again. */
      if (b.classList.contains("kv-speaking") === on) { continue; }
      b.classList.toggle("kv-speaking", on);
      b.setAttribute("aria-label", on ? "Stop reading" : "Listen to this reply");
      var icon = b.querySelector(".kv-listen-icon");
      var label = b.querySelector(".kv-listen-label");
      if (icon) { icon.textContent = on ? "\u25A0" : "\u25B6"; }
      if (label) { label.textContent = on ? "Stop" : "Listen"; }
    }
  }

  function stop() {
    current = null;
    token = null;
    synth.cancel();
    showButtons();
  }

  function speak(text, id) {
    stop();
    if (!text) { return; }

    var mine = {};
    token = mine;
    current = id;
    showButtons();

    /* A short pause after cancel(), or some browsers skip the start. */
    setTimeout(function () {
      if (token !== mine) { return; }
      var voice = pickVoice();
      var parts = pieces(text);
      for (var i = 0; i < parts.length; i++) {
        var u = new w.SpeechSynthesisUtterance(parts[i]);
        u.lang = voice ? voice.lang : "en-IN";
        try { if (voice) { u.voice = voice; } } catch (e) { /* keep lang */ }
        u.rate = 1;
        if (i === parts.length - 1) {
          u.onend = u.onerror = function () {
            if (token === mine) { current = null; token = null; showButtons(); }
          };
        }
        synth.speak(u);
      }
      if (synth.paused) { synth.resume(); }
    }, 60);
  }

  /* Message 4: the browser blocks the microphone. Streamlit shows its own
     notice on the mic; ours sits above the chat box and is read aloud. */
  function showMicBlocked() {
    var note = doc.getElementById("kv-mic-notice");
    if (!note) {
      note = doc.createElement("div");
      note.id = "kv-mic-notice";
      note.className = "kv-mic-notice";
      note.setAttribute("role", "alert");
      doc.body.appendChild(note);
    }
    note.textContent = micMessage;
    note.classList.add("kv-show");
    clearTimeout(note.kvTimer);
    note.kvTimer = setTimeout(function () { note.classList.remove("kv-show"); }, 9000);
    speak(micSpeech, "mic");
  }

  function checkMic() {
    var permissions = w.navigator.permissions;
    if (!permissions || !permissions.query) { return; }
    permissions.query({name: "microphone"}).then(function (status) {
      if (status.state === "denied") { showMicBlocked(); return; }
      status.onchange = function () {
        if (status.state === "denied") { showMicBlocked(); }
      };
    }).catch(function () {});
  }

  doc.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || !target.closest) { return; }

    var button = target.closest(".kv-listen");
    if (button) {
      var id = button.getAttribute("data-kv-listen");
      if (current !== null && String(current) === id) {
        stop();
      } else {
        speak(button.getAttribute("data-kv-speech") || "", id);
      }
      return;
    }

    /* Reading stops on a mic tap, a new question or New chat. */
    if (target.closest('[data-testid="stChatInputMicButton"]')) {
      stop();
      checkMic();
      return;
    }

    if (target.closest('[data-testid="stChatInputSubmitButton"]')
        || target.closest(".st-key-kv_new_chat")) {
      stop();
    }
  }, true);

  doc.addEventListener("keydown", function (event) {
    var target = event.target;
    if (event.key === "Enter" && !event.shiftKey && target && target.closest
        && target.closest('[data-testid="stChatInput"]')) {
      stop();
    }
  }, true);

  /* Streamlit may redraw a reply while it is being read; keep its button
     showing Stop. */
  new w.MutationObserver(function () {
    if (current !== null) { showButtons(); }
  }).observe(doc.body, {childList: true, subtree: true});

  w.kvSpeech = {speak: speak, stop: stop};
})();
</script>
"""


def render_speech_script():
    with st.container(key="kv_speech"):
        st.html(
            SPEECH_SCRIPT % {
                "uid": js_value(st.session_state.kv_uid),
                "mic_message": js_value(MSG_MIC_BLOCKED),
                "mic_speech": js_value(spoken_contact(MSG_MIC_BLOCKED)),
            },
            unsafe_allow_javascript=True,
        )


def listen_button(index, speech):
    """One Listen/Stop button under a bot reply (hidden when the browser
    has no built-in voice)."""
    return (
        '<div class="kv-listen-row">'
        '<button type="button" class="kv-listen" '
        f'data-kv-listen="{index}" '
        f'data-kv-speech="{html.escape(speech, quote=True)}" '
        'aria-label="Listen to this reply">'
        '<span class="kv-listen-icon" aria-hidden="true">&#9654;</span>'
        '<span class="kv-listen-label">Listen</span>'
        "</button></div>"
    )


def queue_question():
    value = st.session_state.get("kv_prompt")

    if st.session_state.pending or st.session_state.pending_audio:
        return

    # With the mic on, the chat box returns the typed text and/or a
    # 16 kHz WAV recording.
    if value is None or isinstance(value, str):
        text, audio = value or "", None
    else:
        text = value.get("text") or ""
        audio = value.get("audio")

    if audio is not None:
        data = audio.getvalue()
        seconds = wav_seconds(data)

        # Checked here first, so these use no quota (the backend checks
        # again).
        if seconds is not None and seconds < MIN_VOICE_SECONDS:
            refuse_voice(MSG_DIDNT_CATCH)
            set_ui_event("answered", speak_last=True)
            return

        if seconds is not None and seconds > MAX_VOICE_SECONDS:
            refuse_voice(MSG_TOO_LONG)
            set_ui_event("answered", speak_last=True)
            return

        st.session_state.pending_audio = data
        set_ui_event("sent")
        return

    question = text.strip()

    if question:
        st.session_state.pending = (
            question[:MAX_QUESTION_CHARS]
        )
        set_ui_event("sent")


# ------------------------------------------------------------------
# Page
# ------------------------------------------------------------------

apply_theme(st.session_state.kv_dark_mode)
render_speech_script()

busy = bool(
    st.session_state.pending
    or st.session_state.pending_audio
)

with st.container(
    key="kv_header",
    horizontal=True,
    wrap=True,
    vertical_alignment="center",
    gap="small",
):
    # st.html has no paragraph margins, so the logo, title and tagline
    # sit exactly in the vertical centre of the header.
    st.html(
        '<div class="kv-brand">'
        + LOGO_IMG
        + '<div class="kv-brand-text">'
        '<div class="kv-brand-title">KarmaVerse Guide</div>'
        '<div class="kv-brand-sub">'
        'A little help. A greener day.'
        '</div>'
        '</div>'
        '</div>',
    )

    # The two controls stay together on the right (or share one row
    # below the brand on small screens).
    with st.container(
        key="kv_header_controls",
        horizontal=True,
        width="content",
        vertical_alignment="center",
        gap="small",
    ):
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
            on_click=start_new_chat,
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
            ("You · spoken" if message.get("voice") else "You")
            if is_user
            else "KarmaVerse guide"
        )

        st.markdown(
            f'<div class="kv-name">{name}</div>',
            unsafe_allow_html=True,
        )

        # Both sides are escaped HTML (so they share one font and style).
        # Bot replies also turn email addresses and phone numbers into
        # links; the user's own text never gets links.
        if is_user:
            st.html(plain_html(message["content"]))
        else:
            st.html(
                reply_html(message["content"])
                + listen_button(
                    index,
                    message.get("speech")
                    or spoken_contact(message["content"]),
                )
            )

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

voice_busy = bool(st.session_state.pending_audio)

if not busy:
    render_menu()

if busy:
    # After a typed or spoken question the menu is one tap away.
    st.session_state.menu_open = False
    st.session_state.menu_path = []

    with (
        st.container(key="kv_msg_user_pending"),
        st.chat_message(
            "user",
            avatar=USER_AVATAR,
        ),
    ):
        st.markdown(
            '<div class="kv-name">'
            + ("You · spoken" if voice_busy else "You")
            + "</div>",
            unsafe_allow_html=True,
        )

        # For a spoken question the heard words replace this once
        # they arrive.
        heard_slot = st.empty()
        heard_slot.html(
            plain_html(
                VOICE_LABEL + "…"
                if voice_busy
                else st.session_state.pending
            )
        )

    with (
        st.container(key="kv_msg_assistant_pending"),
        st.chat_message(
            "assistant",
            avatar=ASSISTANT_AVATAR,
        ),
    ):
        typing_slot = st.empty()
        typing_slot.markdown(
            '<div class="kv-name">KarmaVerse guide</div>'
            '<div class="kv-typing" role="status" '
            'aria-live="polite">'
            + ("Listening…" if voice_busy else "Finding an answer…")
            + "</div>",
            unsafe_allow_html=True,
        )

# The mic sits inside the chat box (Streamlit's recorder, 16 kHz WAV).
# The whole box, mic included, is locked until the answer is shown.
st.chat_input(
    (
        "Finding an answer…"
        if busy
        else "Type your question, or tap the mic…"
    ),
    key="kv_prompt",
    max_chars=MAX_QUESTION_CHARS,
    accept_audio=True,
    audio_sample_rate=16000,
    disabled=busy,
    on_submit=queue_question,
)

render_ui_event()

if busy:
    if voice_busy:
        audio = st.session_state.pending_audio
        st.session_state.pending_audio = None

        submit_voice_question(audio, heard_slot, typing_slot)

        # A spoken question gets its answer (or the reason it couldn't
        # be answered) read aloud.
        set_ui_event("answered", speak_last=True)
    else:
        question = st.session_state.pending
        st.session_state.pending = None

        submit_question(question)
        set_ui_event("answered")
    st.rerun()