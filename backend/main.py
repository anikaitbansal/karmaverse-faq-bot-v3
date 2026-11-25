import logging
from typing import Literal

from fastapi import (
    FastAPI,
    File,
    HTTPException,
    Path,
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
)
from backend.vector_store import index_pdf_document


logger = logging.getLogger(__name__)


class PublicChatResponse(BaseModel):
    """Fields returned to the user-facing frontend."""

    status: Literal["answered", "fallback"]
    answer: str
    navigation: list[NavigationAction] = []
    active_document_id: str | None = None


app = FastAPI(
    title="KarmaVerse FAQ Chatbot API",
    description=(
        "PDF indexing, document controls, "
        "retrieval and document-grounded answers."
    ),
    version="1.5.0",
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
        return answer_from_active_pdf(
            question=request.message,
            history=[
                item.model_dump()
                for item in request.history
            ],
            history_document_id=(
                request.history_document_id
            ),
        )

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
    result = run_rag_answer(request)

    # Citations and diagnostic reasons stay out of public responses.
    return {
        "status": result["status"],
        "answer": result["answer"],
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