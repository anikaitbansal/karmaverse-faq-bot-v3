from typing import Literal, Optional
from pydantic import BaseModel, Field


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