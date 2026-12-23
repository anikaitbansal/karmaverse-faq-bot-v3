"""Keyword search next to the meaning search (token cut, step 5, Dec 2026).

The Qdrant search finds FAQ pages by meaning. This finds them by exact
words (BM25, the usual formula for keyword search), so a page the meaning
search ranks low is still found: "(search hint: textiles)" leads straight
to the page with the textile rates. With both, 3 passages are enough
instead of 5 (rag_service.retrieve_for_questions).

It runs inside the backend, uses no AI and takes about 2 ms for a FAQ of
94 pages. The pages of the active PDF are kept in memory and read again
when another PDF becomes active.
"""

import math
import re
import threading
from collections import Counter

from qdrant_client import models

from backend.chunking_service import DEFAULT_CHUNK_OVERLAP
from backend.embedding_service import EMBEDDING_MODEL_NAME
from backend.retrieval_service import shared_client
from backend.vector_store import COLLECTION_NAME


# The usual BM25 settings: how much a repeated word counts, and how much a
# long page is held back.
K1 = 1.2
B = 0.75

COMMON_WORDS = frozenset(
    "the a an is of to and or in for on my i it what how do does can you "
    "your from with are be at this that if when will not have has get many "
    "much".split()
)
# The rewrite says "KarmaCoins"; most FAQ pages say "coins".
SAME_WORD = {"karmacoins": "coin", "karmacoin": "coin", "xp": "coin"}
# The FAQ only says "shoes", but the rewrite's hint for them is "footwear".
SAME_WORD.update(
    dict.fromkeys(
        "shoe footwear sneaker sneakers sandal sandals chappal chappals "
        "slipper slippers boot boots".split(),
        "shoes",
    )
)
ENDINGS = ("ing", "ies", "es", "s", "ed")
WORD = re.compile(r"[a-z0-9\u20b9]+")

# A page a little over the piece size leaves a second piece that is nearly
# all overlap. It repeats the first one, so it only takes up a place.
LEFTOVER_NEW_CHARACTERS = 100


def words_in(text: str) -> list[str]:
    found = []

    for word in WORD.findall((text or "").lower()):
        word = SAME_WORD.get(word, word)

        if word in COMMON_WORDS:
            continue

        for ending in ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                word = word[: -len(ending)]
                break

        found.append(word)

    return found


def is_leftover(chunk: dict) -> bool:
    """True for a piece that only repeats the end of the piece before it."""
    length = chunk["end_character"] - chunk["start_character"]

    return (
        chunk["page_chunk_number"] > 1
        and length - DEFAULT_CHUNK_OVERLAP < LEFTOVER_NEW_CHARACTERS
    )


class KeywordIndex:
    def __init__(self, chunks: list[dict]):
        self.chunks = [chunk for chunk in chunks if not is_leftover(chunk)]
        self.counts = [Counter(words_in(chunk["text"])) for chunk in self.chunks]
        self.lengths = [sum(count.values()) for count in self.counts]
        self.average = (
            sum(self.lengths) / len(self.lengths) if self.lengths else 0
        ) or 1
        self.pages_with = Counter(
            word for count in self.counts for word in count
        )

    def search(self, text: str) -> list[dict]:
        """Passages with at least one of the words, best first."""
        total = len(self.chunks)
        scores = []

        for index, count in enumerate(self.counts):
            score = 0.0

            for word in set(words_in(text)):
                if word not in count:
                    continue

                pages = self.pages_with[word]
                rarity = math.log(1 + (total - pages + 0.5) / (pages + 0.5))
                length = 1 - B + B * self.lengths[index] / self.average
                score += (
                    rarity * count[word] * (K1 + 1)
                    / (count[word] + K1 * length)
                )

            if score:
                scores.append((-score, index))

        return [self.chunks[index] for _, index in sorted(scores)]


_index: tuple[str, KeywordIndex] | None = None
_index_lock = threading.Lock()


def _read_chunks(document_id: str) -> list[dict]:
    chunks = []
    offset = None

    while True:
        points, offset = shared_client().scroll(
            collection_name=COLLECTION_NAME,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="document_id",
                        match=models.MatchValue(value=document_id),
                    ),
                    models.FieldCondition(
                        key="ready",
                        match=models.MatchValue(value=True),
                    ),
                    models.FieldCondition(
                        key="embedding_model",
                        match=models.MatchValue(value=EMBEDDING_MODEL_NAME),
                    ),
                ]
            ),
            limit=256,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )

        for point in points:
            payload = point.payload or {}
            # The same fields as retrieve_chunks, but no meaning score.
            chunks.append(
                {
                    "chunk_id": str(point.id),
                    "document_id": payload["document_id"],
                    "document_name": payload["document_name"],
                    "page_number": payload["page_number"],
                    "page_chunk_number": payload["page_chunk_number"],
                    "start_character": payload["start_character"],
                    "end_character": payload["end_character"],
                    "score": None,
                    "text": payload["text"],
                }
            )

        if offset is None:
            break

    # A fixed order, so equal scores always give the same page.
    return sorted(
        chunks,
        key=lambda chunk: (chunk["page_number"], chunk["page_chunk_number"]),
    )


def keyword_chunks(text: str, document_id: str) -> list[dict]:
    """The active PDF's passages that contain the words of `text`, best
    first."""
    global _index

    with _index_lock:
        if _index is None or _index[0] != document_id:
            _index = (document_id, KeywordIndex(_read_chunks(document_id)))

        index = _index[1]

    return index.search(text)
