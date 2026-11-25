DEFAULT_CHUNK_SIZE = 1000
DEFAULT_CHUNK_OVERLAP = 150


def chunk_pdf_pages(
    pages: list[dict],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[dict]:
    """Split each PDF page into overlapping character chunks."""

    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero.")

    if not 0 <= chunk_overlap < chunk_size:
        raise ValueError(
            "chunk_overlap must be zero or greater "
            "and smaller than chunk_size."
        )

    chunks = []

    for page in pages:
        text = page["text"]
        page_number = page["page_number"]

        start = 0
        page_chunk_number = 0

        while start < len(text):
            end = min(start + chunk_size, len(text))
            chunk_text = text[start:end]

            if chunk_text.strip():
                page_chunk_number += 1

                chunks.append(
                    {
                        "page_number": page_number,
                        "page_chunk_number": page_chunk_number,
                        "start_character": start,
                        "end_character": end,
                        "text": chunk_text,
                    }
                )

            # Stop once the final characters have been included.
            if end == len(text):
                break

            start = end - chunk_overlap

    return chunks