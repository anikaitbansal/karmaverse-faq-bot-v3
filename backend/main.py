import logging
import os
import secrets
from contextlib import asynccontextmanager
from typing import Literal

import anyio

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Path,
    Request,
    UploadFile,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from backend.limits import (
    LimitError,
    count_tap,
    finish_question,
    start_question,
    store,
)
from backend.document_service import (
    DocumentNotFoundError,
    activate_document,
    delete_document,
    get_active_document_id,
    list_documents,
)
from backend.pdf_service import extract_uploaded_pdf
from backend.rag_service import (
    GenerationUnavailableError,
    InvalidGeneratedAnswerError,
    answer_from_active_pdf,
    ready_answer_result,
)
from backend.retrieval_service import retrieve_chunks
from backend.llm_service import AIBusyError, describe_models, models_line
from backend.saved_answers import clear_saved_answers, saved_answer_stats
from backend.schemas import (
    ChatRequest,
    MenuAnswerRequest,
    NavigationAction,
    TranscribeResponse,
    VoiceErrorDetail,
)
from backend.vector_store import index_pdf_document
from backend.embedding_service import load_in_background
from backend import ready_answers
from backend.voice_service import (
    MAX_AUDIO_BYTES,
    VoiceError,
    log_voice,
    speech_text,
    transcribe_question,
)


logger = logging.getLogger(__name__)


def env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


# M3 item 10 (decided 10 Dec 2026). Upload, activate and delete need this
# key in the X-Admin-Key header; with no key set they are switched off.
ADMIN_KEY = os.getenv("ADMIN_KEY", "").strip()
# The /debug routes show the bot's insides (passages, reasons). Off unless
# DEBUG_ROUTES=true in .env (local testing and the test script need them).
DEBUG_ROUTES = env_flag("DEBUG_ROUTES")

# M3 item 6 (decided 10 Dec 2026): requests are refused before they are
# read if they are bigger than this. The largest real chat request is
# about 75 KB (12,000 characters of earlier chat, all in Hindi script).
# Voice has its own 2 MB limit; PDF uploads (admin only) up to 10 MB.
MAX_REQUEST_BYTES = 128 * 1024
MAX_UPLOAD_BYTES = 11 * 1024 * 1024
OWN_SIZE_LIMIT_PATHS = ("/voice/transcribe",)


class PublicChatResponse(BaseModel):
    """Fields returned to the user-facing frontend."""

    status: Literal["answered", "fallback"]
    answer: str
    # The answer as it should be read aloud: no emojis or list marks,
    # rupees, kilograms, phone and email said the way people say them.
    speech: str = ""
    navigation: list[NavigationAction] = []
    active_document_id: str | None = None


def web_threads() -> int:
    """How many requests the backend works on at the same time (M4 step 6).

    Chat and document routes run in a pool of threads; most of a
    question's time is spent waiting for the AI, so a bigger pool lets
    more people be answered at once. FastAPI's own default is 40; 100 was
    clearly faster in the 16 Dec 2026 load test (100 people at once:
    typical 6.1 s instead of 7.5 s, slowest 7.1 s instead of 10.4 s).
    """
    try:
        return max(int(os.getenv("WEB_THREADS", "100")), 1)
    except ValueError:
        return 100


@asynccontextmanager
async def lifespan(_app):
    anyio.to_thread.current_default_thread_limiter().total_tokens = (
        web_threads()
    )
    logger.warning("Web threads: %s at the same time", web_threads())
    # Load the search model now, in the background, instead of during the
    # first questions (M4 step 6).
    load_in_background()
    ready_answers.load_in_background()
    yield


app = FastAPI(
    title="KarmaVerse FAQ Chatbot API",
    description=(
        "PDF indexing, document controls, "
        "retrieval and document-grounded answers."
    ),
    version="1.8.0",
    lifespan=lifespan,
)


# One log line after every start, so a model switch in .env is easy to
# confirm ("docker compose logs backend"). Keys are never shown.
logger.warning("AI models in use: %s", models_line())


class RequestTooLarge(Exception):
    pass


TOO_LARGE_DETAIL = {
    "code": "request_too_large",
    "message": "Sorry, that message is too long to send.",
    "speech": "Sorry, that message is too long to send.",
}


class RequestSizeLimit:
    """Refuses oversized requests before they are read into memory: by
    the declared size when given, otherwise while the body arrives."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")

        if scope["type"] != "http" or path in OWN_SIZE_LIMIT_PATHS:
            await self.app(scope, receive, send)
            return

        limit = (
            MAX_UPLOAD_BYTES
            if path == "/documents/upload"
            else MAX_REQUEST_BYTES
        )
        declared = dict(scope.get("headers") or []).get(b"content-length", b"")

        if declared.isdigit() and int(declared) > limit:
            await self.refuse(scope, receive, send, int(declared))
            return

        received = 0
        too_large = False
        refused = False

        async def counted_receive():
            nonlocal received, too_large
            message = await receive()

            if message["type"] == "http.request":
                received += len(message.get("body", b""))

                if received > limit:
                    too_large = True
                    raise RequestTooLarge()

            return message

        async def guarded_send(message):
            # FastAPI turns the stopped read into its own "400" reply;
            # send the size refusal in its place.
            nonlocal refused
            if not too_large:
                await send(message)
            elif not refused:
                refused = True
                await self.refuse(scope, receive, send, received)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except RequestTooLarge:
            if not refused:
                await self.refuse(scope, receive, send, received)

    @staticmethod
    async def refuse(scope, receive, send, size):
        logger.warning(
            "Request refused: %s %s is %d bytes",
            scope.get("method"),
            scope.get("path"),
            size,
        )
        response = JSONResponse({"detail": TOO_LARGE_DETAIL}, status_code=413)
        await response(scope, receive, send)


app.add_middleware(RequestSizeLimit)


def require_admin(x_admin_key: str | None = Header(default=None)):
    """M3 item 10: the admin key, or the route is refused."""
    if not ADMIN_KEY:
        raise HTTPException(
            status_code=403,
            detail="Document routes are switched off. Set ADMIN_KEY in .env.",
        )

    if not x_admin_key or not secrets.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(
            status_code=401,
            detail="Missing or wrong X-Admin-Key.",
        )


def require_debug_routes():
    """The /debug routes exist only when DEBUG_ROUTES=true."""
    if not DEBUG_ROUTES:
        raise HTTPException(status_code=404, detail="Not Found")


@app.get("/")
def root():
    return {
        "message": (
            "KarmaVerse FAQ Chatbot API is running"
        )
    }


@app.get("/health")
def health_check():
    # "storage" shows where limits and saved answers are kept: "redis",
    # or "memory" when Redis isn't set or can't be reached.
    return {"status": "healthy", "storage": store.status()}


@app.post("/documents/upload", dependencies=[Depends(require_admin)])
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


# M4 step 1: the light "which PDF is active?" check, asked before every
# question. It only reads the one saved line (no lock, no counting of PDF
# pieces), so many users can ask at once without queueing. The website and
# apps use this route too.
@app.get("/documents/active")
def get_active_document():
    return run_document_action(
        lambda: {"active_document_id": get_active_document_id()}
    )


# The full list of PDFs (names, pieces, pages) is for admins only since
# M4 step 1; the chat screen no longer needs it.
@app.get("/documents", dependencies=[Depends(require_admin)])
def get_documents():
    return run_document_action(
        list_documents
    )


@app.post(
    "/documents/{document_id}/activate",
    dependencies=[Depends(require_admin)],
)
def activate_pdf(
    document_id: str = Path(
        pattern=r"^[a-f0-9]{64}$"
    ),
):
    return run_document_action(
        activate_document,
        document_id,
    )


@app.delete(
    "/documents/{document_id}",
    dependencies=[Depends(require_admin)],
)
def delete_pdf(
    document_id: str = Path(
        pattern=r"^[a-f0-9]{64}$"
    ),
):
    return run_document_action(
        delete_document,
        document_id,
    )


@app.get("/debug/models", dependencies=[Depends(require_debug_routes)])
def debug_models():
    """Which provider and model each AI job uses (answers, rewrite, voice),
    read from .env. Keys are never shown, only whether one is set. Used
    after switching a model: tests/check_vague_questions.py --models."""
    return describe_models()


@app.post("/debug/retrieve", dependencies=[Depends(require_debug_routes)])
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
    use_saved_answers: bool = False,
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
            use_saved_answers=use_saved_answers,
        )
        result["speech"] = speech_text(result["answer"])
        return result

    except AIBusyError as error:
        # M4 step 4: too many people at once. A fixed code and message the
        # website and apps can rely on, like the per-user limits.
        raise HTTPException(
            status_code=503,
            detail={
                "code": "ai_busy",
                "message": str(error),
                "speech": str(error),
            },
        ) from None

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



@app.post(
    "/chat",
    response_model=PublicChatResponse,
)
def chat(request: ChatRequest):
    # M3 items 2 and 3 and the daily cap: one question at a time per user,
    # 2 seconds after an answer, 6 a minute, 30 a day (backend/limits.py).
    try:
        user_id = start_question(request.user_id)
    except LimitError as error:
        logger.info("Question refused: %s %s", error.code, error.log_detail)
        raise HTTPException(
            status_code=error.status,
            detail=error.public(),
        ) from None

    try:
        # M3 item 11: /chat may reuse an answer saved in the last 24 hours.
        result = run_rag_answer(request, use_saved_answers=True)
    finally:
        # Answered or failed: the user may ask (or record) again.
        finish_question(user_id)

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


# Token cut, step 7 (Dec 2026): the tap menu shown at the start of a chat.
# The website and apps can use the same two routes. No AI is used.
@app.get("/menu")
def get_menu():
    def read_menu():
        document_id = get_active_document_id()
        return {
            "active_document_id": document_id,
            "items": ready_answers.menu_for(document_id) if document_id else [],
        }

    return run_document_action(read_menu)


@app.post("/menu/answer", response_model=PublicChatResponse)
def answer_menu_tap(request: MenuAnswerRequest):
    try:
        count_tap(request.user_id)
    except LimitError as error:
        raise HTTPException(
            status_code=error.status,
            detail=error.public(),
        ) from None

    def read_answer():
        document_id = get_active_document_id()
        entry = document_id and ready_answers.find_tapped_answer(
            request.question, document_id
        )
        return ready_answer_result(entry, document_id) if entry else None

    result = run_document_action(read_answer)

    if result is None:
        # The PDF changed after the menu was shown.
        message = (
            "That question isn't in the menu any more. Please type your "
            "question instead."
        )
        raise HTTPException(
            status_code=404,
            detail={
                "code": "menu_changed",
                "message": message,
                "speech": message,
            },
        )

    return {**result, "speech": speech_text(result["answer"])}


@app.post("/debug/answer", dependencies=[Depends(require_debug_routes)])
def debug_answer(request: ChatRequest):
    # Internal development endpoint: includes validated citations
    # and the fallback reason. Never uses saved answers, so tests always
    # check the AI.
    return run_rag_answer(request)


# M3 item 11: how often saved answers were reused today, and a way to
# clear them all (for example after spotting a wrong answer).
@app.get("/saved-answers", dependencies=[Depends(require_admin)])
def saved_answers_today():
    return saved_answer_stats()


@app.delete("/saved-answers", dependencies=[Depends(require_admin)])
def clear_all_saved_answers():
    clear_saved_answers()
    return {"status": "cleared"}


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
        429: {"model": VoiceErrorDetail},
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