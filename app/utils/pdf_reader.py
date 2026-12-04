from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from pypdf import PdfReader
from pypdf.errors import EmptyFileError, PdfReadError


@dataclass
class PDFExtractionResult:
    status: str  # "ok", "scanned_ocr_required", "empty", "corrupted", "encrypted"
    text: str = ""
    pages: list[dict[str, Any]] = field(default_factory=list)
    page_count: int = 0
    total_images: int = 0
    is_scanned: bool = False
    error_message: str | None = None
    embedded_images: list[tuple[bytes, str]] = field(default_factory=list)
    file_size_bytes: int | None = None


def _guess_mime_type(name: str) -> str:
    lower = (name or "").lower()
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lower.endswith(".webp"):
        return "image/webp"
    return "image/png"


def extract_pdf_details(uploaded_file) -> PDFExtractionResult:
    """Safely extract per-page text, metadata, and scanned-PDF diagnostics."""
    if uploaded_file is None:
        return PDFExtractionResult(
            status="empty",
            error_message="No PDF file was provided.",
        )

    raw_bytes: bytes | None = None
    file_size: int | None = None

    try:
        if hasattr(uploaded_file, "seek"):
            uploaded_file.seek(0)
        if hasattr(uploaded_file, "read"):
            raw_bytes = uploaded_file.read()
            if hasattr(uploaded_file, "seek"):
                uploaded_file.seek(0)
        elif isinstance(uploaded_file, (bytes, bytearray)):
            raw_bytes = bytes(uploaded_file)
    except Exception as exc:
        return PDFExtractionResult(
            status="corrupted",
            error_message=f"Could not read the uploaded file stream: {exc}",
        )

    if raw_bytes is not None:
        file_size = len(raw_bytes)
        if file_size == 0:
            return PDFExtractionResult(
                status="empty",
                file_size_bytes=0,
                error_message="The uploaded PDF file is empty (0 bytes).",
            )
        stream: Any = BytesIO(raw_bytes)
    else:
        stream = uploaded_file

    try:
        reader = PdfReader(stream)
    except (PdfReadError, EmptyFileError, ValueError, OSError) as exc:
        return PDFExtractionResult(
            status="corrupted",
            file_size_bytes=file_size,
            error_message=f"This file does not appear to be a valid, uncorrupted PDF ({exc}).",
        )
    except Exception as exc:
        return PDFExtractionResult(
            status="corrupted",
            file_size_bytes=file_size,
            error_message=f"Unable to open PDF: {exc}",
        )

    if getattr(reader, "is_encrypted", False):
        try:
            decrypt_status = reader.decrypt("")
            if not decrypt_status:
                return PDFExtractionResult(
                    status="encrypted",
                    file_size_bytes=file_size,
                    error_message="This PDF is password-protected/encrypted and cannot be analyzed.",
                )
        except Exception:
            return PDFExtractionResult(
                status="encrypted",
                file_size_bytes=file_size,
                error_message="This PDF is password-protected/encrypted and cannot be analyzed.",
            )

    pages: list[dict[str, Any]] = []
    text_parts: list[str] = []
    total_images = 0
    embedded_images: list[tuple[bytes, str]] = []

    try:
        num_pages = len(reader.pages)
    except Exception as exc:
        return PDFExtractionResult(
            status="corrupted",
            file_size_bytes=file_size,
            error_message=f"Could not read PDF pages: {exc}",
        )

    if num_pages == 0:
        return PDFExtractionResult(
            status="empty",
            page_count=0,
            file_size_bytes=file_size,
            error_message="The PDF contains zero pages.",
        )

    for page_idx, page in enumerate(reader.pages, start=1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception:
            page_text = ""

        page_images = []
        try:
            page_images = list(getattr(page, "images", []) or [])
        except Exception:
            page_images = []

        total_images += len(page_images)
        if not page_text and page_images and len(embedded_images) < 6:
            for img in page_images:
                if len(embedded_images) >= 6:
                    break
                data = getattr(img, "data", None)
                name = getattr(img, "name", "page.png")
                if data:
                    embedded_images.append((data, _guess_mime_type(name)))

        pages.append(
            {
                "page_number": page_idx,
                "text": page_text,
                "image_count": len(page_images),
            }
        )
        if page_text:
            text_parts.append(page_text)

    combined_text = "\n".join(text_parts).strip()

    if not combined_text:
        if total_images > 0:
            return PDFExtractionResult(
                status="scanned_ocr_required",
                text="",
                pages=pages,
                page_count=num_pages,
                total_images=total_images,
                is_scanned=True,
                embedded_images=embedded_images,
                file_size_bytes=file_size,
                error_message=(
                    "No selectable text was found in this PDF, and embedded images were detected. "
                    "This appears to be a scanned PDF requiring OCR."
                ),
            )
        return PDFExtractionResult(
            status="empty",
            text="",
            pages=pages,
            page_count=num_pages,
            total_images=0,
            is_scanned=False,
            file_size_bytes=file_size,
            error_message="No readable text was found in this PDF.",
        )

    return PDFExtractionResult(
        status="ok",
        text=combined_text,
        pages=pages,
        page_count=num_pages,
        total_images=total_images,
        is_scanned=False,
        embedded_images=embedded_images,
        file_size_bytes=file_size,
    )


def extract_text_from_pdf(uploaded_file) -> str:
    """Backwards-compatible text extractor for PDFs; raises ValueError on corrupted/encrypted PDFs."""
    result = extract_pdf_details(uploaded_file)
    if result.status in {"corrupted", "encrypted"}:
        raise ValueError(result.error_message or "Unable to read PDF.")
    return result.text
