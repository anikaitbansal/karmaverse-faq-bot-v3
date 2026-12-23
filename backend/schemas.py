from typing import Literal, Optional
from pydantic import BaseModel, Field, model_validator

# The anonymous ID each screen keeps for its user until login exists
# (M2 safeguards; M3 and M5 use the same ID).
USER_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"

# The earlier chat sent with a question: at most 20 messages and 12,000
# characters in total, the same window the chat screen sends (M3 item 6).
MAX_HISTORY_CHARS = 12000


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)

    history: list[HistoryMessage] = Field(
        default_factory=list,
        max_length=20,
    )

    history_document_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
    )

    # Required by /chat since M3 (the per-user limits); a request without
    # it gets the "missing_user_id" refusal. Also frees the user's voice
    # lock once this question is answered.
    user_id: Optional[str] = Field(
        default=None,
        pattern=USER_ID_PATTERN,
    )

    @model_validator(mode="after")
    def history_fits(self):
        total = sum(len(item.content) for item in self.history)

        if total > MAX_HISTORY_CHARS:
            raise ValueError(
                f"history is {total} characters; the limit is "
                f"{MAX_HISTORY_CHARS}"
            )

        return self


class MenuAnswerRequest(BaseModel):
    """A tapped menu question, exactly as GET /menu gave it."""

    question: str = Field(min_length=1, max_length=500)
    user_id: Optional[str] = Field(default=None, pattern=USER_ID_PATTERN)


class NavigationAction(BaseModel):
    route_id: str
    label: str
    url: str


class ChatResponse(BaseModel):
    status: str
    faq_id: Optional[str] = None
    answer: str
    navigation: Optional[NavigationAction] = None
    source: Optional[str] = None
    confidence: Optional[float] = None
    matched_by: str


class Citation(BaseModel):
    source_id: str
    document_id: str
    document_name: str
    page_number: int
    chunk_id: str
    quote: str


class RAGChatResponse(BaseModel):
    status: Literal["answered", "fallback"]
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    navigation: list[NavigationAction] = Field(default_factory=list)
    active_document_id: Optional[str] = None


class TranscribeResponse(BaseModel):
    """What POST /voice/transcribe returns: the words the bot heard.
    The screen shows them as the user's message and then sends them to
    POST /chat like a typed question."""

    text: str
    seconds: float


class VoiceErrorDetail(BaseModel):
    """Sent as "detail" when a recording is refused."""

    code: str
    message: str
    speech: str