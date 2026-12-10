import logging
from typing import Literal

from fastapi import (
    FastAPI,
    File,
    Header,
    HTTPException,
    Path,
    Request,
    UploadFile,
)
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from backend.document_service import (
    DocumentNotFoundError,
    activate_document,
    delete_document,
    list_documents,
)
from backend.pdf_service import extract_uploaded_pdf
from backend.rag_service import (
    GenerationUnavailableError,
    InvalidGeneratedAnswerError,
    answer_from_active_pdf,
)
from backend.retrieval_service import retrieve_chunks
from backend.schemas import (
    ChatRequest,
    NavigationAction,
    TranscribeResponse,
    VoiceErrorDetail,
)
from backend.vector_store import index_pdf_document
from backend.voice_service import (
    MAX_AUDIO_BYTES,
    VoiceError,
    log_voice,
    open_questions,
    speech_text,
    transcribe_question,
)


logger = logging.getLogger(__name__)


class PublicChatResponse(BaseModel):
    """Fields returned to the user-facing frontend."""

    status: Literal["answered", "fallback"]
    answer: str
    # The answer as it should be read aloud: no emojis or list marks,
    # rupees, kilograms, phone and email said the way people say them.
    speech: str = ""
    navigation: list[NavigationAction] = []
    active_document_id: str | None = None


app = FastAPI(
    title="KarmaVerse FAQ Chatbot API",
    description=(
        "PDF indexing, document controls, "
        "retrieval and document-grounded answers."
    ),
    version="1.6.0",
)


@app.get("/")
def root():
    return {
        "message": (
            "KarmaVerse FAQ Chatbot API is running"
        )
    }


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.post("/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
):
    supplied_name = file.filename or "uploaded.pdf"

    document_name = (
        supplied_name
        .replace("\\", "/")
        .split("/")[-1][:200]
        or "uploaded.pdf"
    )

    extracted = await extract_uploaded_pdf(file)

    try:
        result = await run_in_threadpool(
            index_pdf_document,
            document_name,
            extracted["pages"],
        )

    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from None

    except Exception:
        logger.exception("PDF indexing failed")

        raise HTTPException(
            status_code=503,
            detail=(
                "PDF indexing failed. "
                "Check backend logs."
            ),
        ) from None

    return {
        **result,
        "page_count": extracted["page_count"],
        "pages_with_text": len(extracted["pages"]),
        "empty_page_numbers": (
            extracted["empty_page_numbers"]
        ),
    }


def run_document_action(action, *args):
    try:
        return action(*args)

    except DocumentNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        ) from None

    except Exception:
        logger.exception(
            "Document operation failed"
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Document operation failed. "
                "Check backend logs."
            ),
        ) from None


@app.get("/documents")
def get_documents():
    return run_document_action(
        list_documents
    )


@app.post("/documents/{document_id}/activate")
def activate_pdf(
    document_id: str = Path(
        pattern=r"^[a-f0-9]{64}$"
    ),
):
    return run_document_action(
        activate_document,
        document_id,
    )


@app.delete("/documents/{document_id}")
def delete_pdf(
    document_id: str = Path(
        pattern=r"^[a-f0-9]{64}$"
    ),
):
    return run_document_action(
        delete_document,
        document_id,
    )


@app.post("/debug/retrieve")
def debug_retrieve(request: ChatRequest):
    """Raw retrieval without question normalization."""

    try:
        return retrieve_chunks(
            request.message
        )

    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from None

    except Exception:
        logger.exception(
            "PDF retrieval failed"
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Retrieval failed. "
                "Check backend logs."
            ),
        ) from None


def run_rag_answer(
    request: ChatRequest,
) -> dict:
    try:
        result = answer_from_active_pdf(
            question=request.message,
            history=[
                item.model_dump()
                for item in request.history
            ],
            history_document_id=(
                request.history_document_id
            ),
        )
        result["speech"] = speech_text(result["answer"])
        return result

    except GenerationUnavailableError as error:
        raise HTTPException(
            status_code=503,
            detail=str(error),
        ) from None

    except InvalidGeneratedAnswerError as error:
        raise HTTPException(
            status_code=502,
            detail=str(error),
        ) from None

    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from None

    except Exception:
        logger.exception(
            "RAG answer generation failed"
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Answer generation failed. "
                "Check backend logs."
            ),
        ) from None

    finally:
        # The question was answered (or failed), so this user may record
        # the next voice question (safeguard 4).
        open_questions.release(request.user_id)


@app.post(
    "/chat",
    response_model=PublicChatResponse,
)
def chat(request: ChatRequest):
    result = run_rag_answer(request)

    # Citations and diagnostic reasons stay out of public responses.
    return {
        "status": result["status"],
        "answer": result["answer"],
        "speech": result["speech"],
        "navigation": result.get("navigation") or [],
        "active_document_id": result.get(
            "active_document_id"
        ),
    }


@app.post("/debug/answer")
def debug_answer(request: ChatRequest):
    # Internal development endpoint: includes validated citations
    # and the fallback reason.
    return run_rag_answer(request)


async def read_audio(request: Request) -> bytes:
    """Read the recording, stopping at 2 MB so a huge upload can't tie
    up the backend. Kept in memory only; never written to disk."""
    declared = request.headers.get("content-length", "")

    if declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise VoiceError("too_large", f"declared {declared} bytes")

    data = bytearray()

    async for chunk in request.stream():
        data.extend(chunk)

        if len(data) > MAX_AUDIO_BYTES:
            raise VoiceError("too_large", "over 2 MB")

    return bytes(data)


@app.post(
    "/voice/transcribe",
    response_model=TranscribeResponse,
    responses={
        400: {"model": VoiceErrorDetail},
        409: {"model": VoiceErrorDetail},
        413: {"model": VoiceErrorDetail},
        415: {"model": VoiceErrorDetail},
        422: {"model": VoiceErrorDetail},
        503: {"model": VoiceErrorDetail},
    },
)
async def voice_transcribe(
    request: Request,
    x_user_id: str | None = Header(default=None),
):
    """Step 1 of a voice question: the recording (WAV, WebM, OGG or M4A,
    1 to 30 seconds, at most 2 MB) is sent as the raw request body, with
    the user's anonymous ID in the X-User-Id header. Returns the heard
    words. Step 2 is the normal POST /chat with those words and the same
    user_id. Refusals come back as {"detail": {code, message, speech}}."""
    size = 0

    try:
        audio = await read_audio(request)
        size = len(audio)

        return await run_in_threadpool(
            transcribe_question,
            audio,
            x_user_id,
        )

    except VoiceError as error:
        if error.code == "too_large":
            log_voice(x_user_id, error.code, size, detail=error.log_detail)

        raise HTTPException(
            status_code=error.status,
            detail=error.public(),
        ) from None