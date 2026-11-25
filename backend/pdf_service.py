from io import BytesIO

from fastapi import HTTPException, UploadFile
from pypdf import PdfReader
from pypdf.errors import PyPdfError


MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_PAGES = 100


async def extract_uploaded_pdf(file: UploadFile) -> dict:
    try:
        # Read only enough bytes to enforce the upload limit.
        content = await file.read(MAX_FILE_SIZE + 1)
    finally:
        await file.close()

    if not content:
        raise HTTPException(
            status_code=400,
            detail="The uploaded file is empty.",
        )

    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail="PDF must be no larger than 10 MB.",
        )

    # Validate file content rather than trusting its filename.
    if not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=400,
            detail="The uploaded file does not have a valid PDF header.",
        )

    try:
        reader = PdfReader(BytesIO(content))

        if reader.is_encrypted:
            raise HTTPException(
                status_code=400,
                detail="Password-protected PDFs are not supported.",
            )

        page_count = len(reader.pages)

        if page_count == 0:
            raise HTTPException(
                status_code=400,
                detail="The PDF contains no pages.",
            )

        if page_count > MAX_PAGES:
            raise HTTPException(
                status_code=400,
                detail=f"PDF must contain no more than {MAX_PAGES} pages.",
            )

        pages = []
        empty_page_numbers = []

        for page_number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()

            if text:
                pages.append(
                    {
                        "page_number": page_number,
                        "text": text,
                    }
                )
            else:
                empty_page_numbers.append(page_number)

    except HTTPException:
        raise
    except (PyPdfError, ValueError, TypeError, KeyError, OSError):
        raise HTTPException(
            status_code=400,
            detail="The PDF could not be read. Try another PDF.",
        ) from None

    if not pages:
        raise HTTPException(
            status_code=422,
            detail=(
                "No readable text was found. "
                "Scanned or image-only PDFs require OCR, "
                "which is not included yet."
            ),
        )

    return {
        "page_count": page_count,
        "pages": pages,
        "empty_page_numbers": empty_page_numbers,
    }