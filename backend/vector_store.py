import hashlib
import json
import os
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient, models

from backend.chunking_service import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    chunk_pdf_pages,
)
from backend.embedding_service import (
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL_NAME,
    embed_texts,
)


COLLECTION_NAME = "karmaverse_pdf_chunks"
INDEXING_LOCK = Lock()


def make_document_filter(
    index_id: str,
    ready_only: bool = False,
) -> models.Filter:
    conditions = [
        models.FieldCondition(
            key="index_id",
            match=models.MatchValue(value=index_id),
        )
    ]

    if ready_only:
        conditions.append(
            models.FieldCondition(
                key="ready",
                match=models.MatchValue(value=True),
            )
        )

    return models.Filter(must=conditions)


def ensure_collection(client: QdrantClient) -> None:
    if not client.collection_exists(COLLECTION_NAME):
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(
                size=EMBEDDING_DIMENSION,
                distance=models.Distance.COSINE,
            ),
        )
        return

    collection = client.get_collection(COLLECTION_NAME)
    vector_config = collection.config.params.vectors

    if (
        not isinstance(vector_config, models.VectorParams)
        or vector_config.size != EMBEDDING_DIMENSION
        or vector_config.distance != models.Distance.COSINE
    ):
        raise RuntimeError(
            "Existing collection has incompatible vector settings."
        )


def index_pdf_document(
    document_name: str,
    pages: list[dict],
) -> dict:
    chunks = chunk_pdf_pages(pages)

    if not chunks:
        raise ValueError("No chunks were produced from the PDF.")

    # Identify documents by extracted text and page numbers.
    document_content = json.dumps(
        pages,
        ensure_ascii=False,
        sort_keys=True,
    )

    document_id = hashlib.sha256(
        document_content.encode("utf-8")
    ).hexdigest()

    # Include indexing settings so different configurations
    # do not accidentally share the same point IDs.
    indexing_settings = (
        f"{document_id}|{EMBEDDING_MODEL_NAME}|"
        f"{DEFAULT_CHUNK_SIZE}|{DEFAULT_CHUNK_OVERLAP}|v1"
    )

    index_id = hashlib.sha256(
        indexing_settings.encode("utf-8")
    ).hexdigest()

    # Serialize ingestion within this single backend process.
    with INDEXING_LOCK:
        client = QdrantClient(
            url=os.environ["QDRANT_URL"],
            timeout=60,
        )

        try:
            ensure_collection(client)

            ready_filter = make_document_filter(
                index_id,
                ready_only=True,
            )

            existing_count = client.count(
                collection_name=COLLECTION_NAME,
                count_filter=ready_filter,
                exact=True,
            ).count

            if existing_count == len(chunks):
                return {
                    "status": "already_indexed",
                    "indexed": True,
                    "document_id": document_id,
                    "collection_name": COLLECTION_NAME,
                    "chunk_count": existing_count,
                    "embedding_model": EMBEDDING_MODEL_NAME,
                    "vector_dimensions": EMBEDDING_DIMENSION,
                }

            # Validates every passage before generating vectors.
            vectors = embed_texts(
                [chunk["text"] for chunk in chunks]
            )

            points = []

            for index, (chunk, vector) in enumerate(
                zip(chunks, vectors),
                start=1,
            ):
                chunk_id = str(
                    uuid5(
                        NAMESPACE_URL,
                        f"karmaverse:{index_id}:{index}",
                    )
                )

                points.append(
                    models.PointStruct(
                        id=chunk_id,
                        vector=vector,
                        payload={
                            "document_id": document_id,
                            "index_id": index_id,
                            "document_name": document_name,
                            "source_type": "pdf",
                            "chunk_id": chunk_id,
                            "page_number": chunk["page_number"],
                            "page_chunk_number": (
                                chunk["page_chunk_number"]
                            ),
                            "start_character": (
                                chunk["start_character"]
                            ),
                            "end_character": (
                                chunk["end_character"]
                            ),
                            "text": chunk["text"],
                            "embedding_model": (
                                EMBEDDING_MODEL_NAME
                            ),
                            "chunk_size": DEFAULT_CHUNK_SIZE,
                            "chunk_overlap": (
                                DEFAULT_CHUNK_OVERLAP
                            ),
                            "ready": False,
                        },
                    )
                )

            # Write in batches. Deterministic IDs make retries
            # overwrite the same points instead of duplicating them.
            for start in range(0, len(points), 32):
                client.upsert(
                    collection_name=COLLECTION_NAME,
                    points=points[start:start + 32],
                    wait=True,
                )

            # Mark the document ready only after all writes succeed.
            client.set_payload(
                collection_name=COLLECTION_NAME,
                payload={"ready": True},
                points=make_document_filter(index_id),
                wait=True,
            )

            return {
                "status": "indexed",
                "indexed": True,
                "document_id": document_id,
                "collection_name": COLLECTION_NAME,
                "chunk_count": len(points),
                "embedding_model": EMBEDDING_MODEL_NAME,
                "vector_dimensions": EMBEDDING_DIMENSION,
            }

        finally:
            client.close()