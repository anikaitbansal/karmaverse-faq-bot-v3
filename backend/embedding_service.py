import threading
from functools import lru_cache

from fastembed import TextEmbedding
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer


EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIMENSION = 384
MAX_INPUT_TOKENS = 512

MODEL_CACHE_DIRECTORY = "/model-cache"

# M4 step 6: only one thread loads the model and tokenizer. Without this,
# when many questions arrived before the model was loaded (right after a
# start), every one of them loaded its own copy at the same time, and the
# backend ran out of memory and stopped (seen in the 16 Dec 2026 load
# test). main.py also loads them once at start, in the background.
_LOAD_LOCK = threading.Lock()


def get_tokenizer() -> Tokenizer:
    """The model's tokenizer, loaded once."""
    with _LOAD_LOCK:
        return _load_tokenizer()


@lru_cache(maxsize=1)
def _load_tokenizer() -> Tokenizer:
    """Load the model's tokenizer without automatic truncation."""
    tokenizer_path = hf_hub_download(
        repo_id="BAAI/bge-small-en-v1.5",
        filename="tokenizer.json",
        cache_dir=f"{MODEL_CACHE_DIRECTORY}/tokenizer",
    )

    tokenizer = Tokenizer.from_file(tokenizer_path)
    tokenizer.no_truncation()
    tokenizer.no_padding()

    return tokenizer


def count_tokens(text: str) -> int:
    """Count tokens, including the model's special tokens."""
    tokenizer = get_tokenizer()

    return len(
        tokenizer.encode(
            text,
            add_special_tokens=True,
        ).ids
    )


def validate_texts(texts: list[str]) -> None:
    """Reject empty or oversized passages before embedding."""
    for index, text in enumerate(texts, start=1):
        if not text.strip():
            raise ValueError(
                f"Passage {index} is empty."
            )

        token_count = count_tokens(text)

        if token_count > MAX_INPUT_TOKENS:
            raise ValueError(
                f"Passage {index} contains {token_count} tokens. "
                f"The maximum is {MAX_INPUT_TOKENS}. "
                "Reduce chunk size before indexing."
            )


def get_embedding_model() -> TextEmbedding:
    """The embedding model, loaded once."""
    with _LOAD_LOCK:
        return _load_embedding_model()


def load_in_background() -> None:
    """Load the tokenizer and model now, so the first questions after a
    start don't wait for them (called by main.py at start)."""

    def load():
        try:
            get_tokenizer()
            get_embedding_model()
        except Exception:
            # The first question will try again and report any problem.
            pass

    threading.Thread(target=load, name="load-search-model", daemon=True).start()


@lru_cache(maxsize=1)
def _load_embedding_model() -> TextEmbedding:
    """Download if needed, then load once per process."""
    return TextEmbedding(
        model_name=EMBEDDING_MODEL_NAME,
        cache_dir=MODEL_CACHE_DIRECTORY,
        threads=2,
    )


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Validate passages and convert them into vectors."""
    if not texts:
        return []

    validate_texts(texts)

    model = get_embedding_model()

    vectors = [
        vector.tolist()
        for vector in model.embed(texts, batch_size=8)
    ]

    if len(vectors) != len(texts):
        raise RuntimeError(
            "The number of embeddings does not match "
            "the number of text passages."
        )

    if any(
        len(vector) != EMBEDDING_DIMENSION
        for vector in vectors
    ):
        raise RuntimeError("Unexpected embedding dimension.")

    return vectors