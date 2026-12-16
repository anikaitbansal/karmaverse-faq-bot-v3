import os
import threading
from time import perf_counter

from qdrant_client import QdrantClient, models

from backend.document_service import get_active_document_id
from backend.embedding_service import (
    EMBEDDING_MODEL_NAME,
    embed_texts,
)
from backend.vector_store import COLLECTION_NAME


DEFAULT_TOP_K = 5

# M4 step 6: one connection to the search database, shared by every
# question, instead of opening and closing one per question. The client
# is safe to use from many threads and reconnects by itself if Qdrant
# restarts.
_client = None
_client_lock = threading.Lock()


def shared_client() -> QdrantClient:
    global _client

    with _client_lock:
        if _client is None:
            _client = QdrantClient(
                url=os.environ["QDRANT_URL"],
                timeout=30,
            )

        return _client


def retrieve_chunks(
    question: str,
    top_k: int = DEFAULT_TOP_K,
) -> dict:
    question = question.strip()

    if not question:
        raise ValueError("The question cannot be empty.")

    if not 1 <= top_k <= 10:
        raise ValueError("top_k must be between 1 and 10.")

    started = perf_counter()
    active_id = get_active_document_id()

    def build_result(status: str, chunks: list) -> dict:
        return {
            "status": status,
            "question": question,
            "active_document_id": active_id,
            "retrieval_method": "semantic",
            "chunk_count": len(chunks),
            "chunks": chunks,
            "retrieval_time_ms": round(
                (perf_counter() - started) * 1000,
                2,
            ),
        }

    if active_id is None:
        return build_result("no_active_document", [])

    client = shared_client()

    if not client.collection_exists(COLLECTION_NAME):
        return build_result(
            "active_document_unavailable",
            [],
        )

    question_vector = embed_texts([question])[0]

    results = client.query_points(
        collection_name=COLLECTION_NAME,
        query=question_vector,
        query_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="document_id",
                    match=models.MatchValue(
                        value=active_id
                    ),
                ),
                models.FieldCondition(
                    key="ready",
                    match=models.MatchValue(value=True),
                ),
                models.FieldCondition(
                    key="embedding_model",
                    match=models.MatchValue(
                        value=EMBEDDING_MODEL_NAME
                    ),
                ),
            ]
        ),
        limit=top_k,
        with_payload=True,
        with_vectors=False,
    ).points

    chunks = []

    for result in results:
        payload = result.payload or {}

        chunks.append(
            {
                "chunk_id": str(result.id),
                "document_id": payload["document_id"],
                "document_name": payload["document_name"],
                "page_number": payload["page_number"],
                "page_chunk_number": (
                    payload["page_chunk_number"]
                ),
                "start_character": (
                    payload["start_character"]
                ),
                "end_character": payload["end_character"],
                "score": float(result.score),
                "text": payload["text"],
            }
        )

    return build_result(
        "candidates_found" if chunks else "no_chunks",
        chunks,
    )
