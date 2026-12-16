import os
import sqlite3
from contextlib import closing
from pathlib import Path

from qdrant_client import QdrantClient, models

from backend.embedding_service import EMBEDDING_MODEL_NAME
from backend.vector_store import COLLECTION_NAME, INDEXING_LOCK


# Which PDF is active. Kept in data/ on a laptop; a server sets STATE_DIR
# to a folder that survives rebuilds (docker-compose.prod.yml, M4 step 6).
STATE_FILE = (
    Path(
        os.getenv("STATE_DIR")
        or Path(__file__).resolve().parent.parent / "data"
    )
    / "document_settings.sqlite3"
)


class DocumentNotFoundError(Exception):
    pass


def open_state_database():
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(STATE_FILE, timeout=30)

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS active_document (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            document_id TEXT
        )
        """
    )
    connection.commit()

    return connection


def get_active_document_id() -> str | None:
    with closing(open_state_database()) as connection:
        row = connection.execute(
            "SELECT document_id FROM active_document WHERE id = 1"
        ).fetchone()

    return row[0] if row else None


def set_active_document_id(document_id: str | None) -> None:
    with closing(open_state_database()) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO active_document (id, document_id)
                VALUES (1, ?)
                ON CONFLICT(id)
                DO UPDATE SET document_id = excluded.document_id
                """,
                (document_id,),
            )


def document_filter(document_id: str) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(
                key="document_id",
                match=models.MatchValue(value=document_id),
            )
        ]
    )


def create_client() -> QdrantClient:
    return QdrantClient(
        url=os.environ["QDRANT_URL"],
        timeout=30,
    )


def list_documents() -> dict:
    with INDEXING_LOCK:
        active_id = get_active_document_id()

        with closing(create_client()) as client:
            documents = {}

            if client.collection_exists(COLLECTION_NAME):
                offset = None

                while True:
                    points, offset = client.scroll(
                        collection_name=COLLECTION_NAME,
                        scroll_filter=models.Filter(
                            must=[
                                models.FieldCondition(
                                    key="ready",
                                    match=models.MatchValue(
                                        value=True
                                    ),
                                )
                            ]
                        ),
                        limit=256,
                        offset=offset,
                        with_payload=[
                            "document_id",
                            "document_name",
                            "page_number",
                        ],
                        with_vectors=False,
                    )

                    for point in points:
                        payload = point.payload or {}
                        document_id = payload["document_id"]

                        if document_id not in documents:
                            documents[document_id] = {
                                "document_id": document_id,
                                "document_name": (
                                    payload["document_name"]
                                ),
                                "chunk_count": 0,
                                "pages": set(),
                                "active": document_id == active_id,
                            }

                        document = documents[document_id]
                        document["chunk_count"] += 1
                        document["pages"].add(
                            payload["page_number"]
                        )

                    if offset is None:
                        break

            result = []

            for document in documents.values():
                document["pages_with_text"] = len(
                    document.pop("pages")
                )
                result.append(document)

            return {
                "active_document_id": active_id,
                "documents": sorted(
                    result,
                    key=lambda item: item["document_name"],
                ),
            }


def activate_document(document_id: str) -> dict:
    with INDEXING_LOCK:
        with closing(create_client()) as client:
            if not client.collection_exists(COLLECTION_NAME):
                raise DocumentNotFoundError(
                    "No indexed documents exist."
                )

            ready_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="document_id",
                        match=models.MatchValue(
                            value=document_id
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
            )

            count = client.count(
                collection_name=COLLECTION_NAME,
                count_filter=ready_filter,
                exact=True,
            ).count

            if count == 0:
                raise DocumentNotFoundError(
                    "This document has no compatible ready chunks."
                )

            set_active_document_id(document_id)

            return {
                "status": "activated",
                "active_document_id": document_id,
                "chunk_count": count,
            }


def delete_document(document_id: str) -> dict:
    with INDEXING_LOCK:
        with closing(create_client()) as client:
            if not client.collection_exists(COLLECTION_NAME):
                raise DocumentNotFoundError(
                    "No indexed documents exist."
                )

            selected = document_filter(document_id)

            count = client.count(
                collection_name=COLLECTION_NAME,
                count_filter=selected,
                exact=True,
            ).count

            if count == 0:
                raise DocumentNotFoundError(
                    "Document not found."
                )

            client.delete(
                collection_name=COLLECTION_NAME,
                points_selector=models.FilterSelector(
                    filter=selected
                ),
                wait=True,
            )

            if get_active_document_id() == document_id:
                set_active_document_id(None)

            return {
                "status": "deleted",
                "document_id": document_id,
                "deleted_chunk_count": count,
                "active_document_id": (
                    get_active_document_id()
                ),
            }