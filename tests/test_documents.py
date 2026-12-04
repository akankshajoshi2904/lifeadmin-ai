from io import BytesIO
from unittest.mock import patch

from PIL import Image
from pypdf import PdfWriter

from app.document_analyzer import (
    DocumentActionModel,
    DocumentAmountModel,
    DocumentDateModel,
    StructuredDocumentModel,
    analyze_document,
    prepare_document_action_tasks,
)
from app.utils.pdf_reader import extract_pdf_details, extract_text_from_pdf


def _build_text_pdf(pages_lines: list[list[str]]) -> BytesIO:
    """Create a genuine valid multi-page text-based PDF 1.4 in memory."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder
    pages_id = add_obj(b"")    # placeholder
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids = []
    for lines in pages_lines:
        commands = ["BT", "/F1 11 Tf", "50 750 Td", "14 TL"]
        for idx, line in enumerate(lines):
            escaped = (
                line.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            if idx == 0:
                commands.append(f"({escaped}) Tj")
            else:
                commands.append(f"T* ({escaped}) Tj")
        commands.append("ET")
        stream_data = "\n".join(commands).encode("latin-1", errors="replace")
        content_id = add_obj(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode("ascii"))
        out.write(body)
        out.write(b"\nendobj\n")

    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode("ascii"))

    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    out.seek(0)
    return out


def _build_scanned_image_pdf() -> BytesIO:
    """Create a valid PDF whose page contains only an embedded image and zero text."""
    img = Image.new("RGB", (200, 80), color=(255, 255, 255))
    img_pdf_buf = BytesIO()
    img.save(img_pdf_buf, format="PDF")
    img_pdf_buf.seek(0)
    return img_pdf_buf


def test_valid_multipage_pdf_extraction_and_analysis():
    pdf_stream = _build_text_pdf(
        [
            [
                "Final Year Project Guidelines - National University",
                "Submit the final project report by 20 December 2026.",
                "Urgent: late submissions incur a penalty fee of Rs. 1500.",
            ],
            [
                "Review meeting is scheduled on 22 December 2026.",
                "Please prepare presentation slides before the review.",
            ],
        ]
    )

    info = extract_pdf_details(pdf_stream)
    assert info.status == "ok"
    assert info.page_count == 2
    assert "20 December 2026" in info.text
    assert info.pages[0]["page_number"] == 1
    assert info.pages[1]["page_number"] == 2

    analysis = analyze_document(info.text, pages=info.pages, filename="guidelines.pdf", pdf_info=info, allow_llm=False)
    assert analysis["status"] == "ok"
    assert analysis["document_type"] == "Education"
    assert any(d["date"] == "20 December 2026" and d["page"] == 1 for d in analysis["important_dates"])
    assert any(d["date"] == "22 December 2026" and d["page"] == 2 for d in analysis["important_dates"])
    assert any("1500" in a["amount"] for a in analysis["financial_amounts"])
    assert len(analysis["action_items"]) >= 2
    assert analysis["priority"] == "High"


def test_empty_pdf_and_blank_page_pdf():
    empty_bytes = BytesIO(b"")
    res_empty = extract_pdf_details(empty_bytes)
    assert res_empty.status == "empty"
    analysis_empty = analyze_document("", pdf_info=res_empty, allow_llm=False)
    assert analysis_empty["status"] == "empty"

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    blank_buf = BytesIO()
    writer.write(blank_buf)
    blank_buf.seek(0)
    res_blank = extract_pdf_details(blank_buf)
    assert res_blank.status == "empty"


def test_corrupted_pdf_handled_cleanly():
    bad = BytesIO(b"this is definitely not a pdf file %%%%")
    res = extract_pdf_details(bad)
    assert res.status == "corrupted"
    assert res.error_message

    analysis = analyze_document("", pdf_info=res, allow_llm=False)
    assert analysis["status"] == "corrupted"
    assert analysis["error"]


def test_encrypted_pdf_detected():
    base_pdf = _build_text_pdf([["Confidential document"]])
    writer = PdfWriter()
    writer.append(base_pdf)
    writer.encrypt("secret-password")
    enc_buf = BytesIO()
    writer.write(enc_buf)
    enc_buf.seek(0)

    res = extract_pdf_details(enc_buf)
    assert res.status == "encrypted"
    assert "encrypted" in res.error_message.lower()


def test_scanned_pdf_requires_ocr_and_never_fakes_analysis():
    scanned_pdf = _build_scanned_image_pdf()
    info = extract_pdf_details(scanned_pdf)
    assert info.status == "scanned_ocr_required"
    assert info.is_scanned is True
    assert info.total_images >= 1

    # Without OCR / API key, must report OCR required and return zero fabricated items.
    with patch("app.document_analyzer.has_openai_api_key", return_value=False):
        analysis = analyze_document(info.text, pdf_info=info)
        assert analysis["status"] == "scanned_ocr_required"
        assert analysis["ocr_required"] is True
        assert analysis["action_items"] == []
        assert analysis["important_dates"] == []


def test_scanned_pdf_with_mocked_vision_ocr():
    scanned_pdf = _build_scanned_image_pdf()
    info = extract_pdf_details(scanned_pdf)
    with (
        patch("app.document_analyzer.has_openai_api_key", return_value=True),
        patch(
            "app.document_analyzer.ask_ai_vision_ocr",
            return_value="Pay electricity bill of Rs. 2,400 by 15 December 2026.",
        ),
        patch(
            "app.document_analyzer.ask_ai_structured",
            side_effect=RuntimeError("skip"),
        ),
    ):
        analysis = analyze_document(info.text, pdf_info=info)
        assert analysis["status"] == "ok"
        assert analysis["ocr_used"] is True
        assert analysis["amount"] == "Rs. 2,400"


def test_uncertain_dates_and_source_verification():
    text = (
        "Notice: Please submit the application on 03/04/2026.\n"
        "Fee payable is $150.00."
    )
    analysis = analyze_document(text, allow_llm=False)
    assert analysis["status"] == "ok"
    assert analysis["important_dates"][0]["is_uncertain"] is True
    assert analysis["financial_amounts"][0]["amount"] == "$150.00"


def test_llm_hallucinated_items_are_filtered_out_by_source_verification():
    text = "Submit the project report by 20 December 2026."
    fake_llm = StructuredDocumentModel(
        document_title="Project Notice",
        document_type="Education",
        summary="Contains project report deadline.",
        important_dates=[
            DocumentDateModel(
                label="Report deadline",
                date_text="20 December 2026",
                page=1,
                source_quote="Submit the project report by 20 December 2026.",
            ),
            DocumentDateModel(
                label="Fake hallucinated date",
                date_text="99 January 2099",
                page=1,
                source_quote="Completely fabricated sentence not in pdf.",
            ),
        ],
        action_items=[
            DocumentActionModel(
                title="Submit the project report",
                due_date_text="20 December 2026",
                priority="High",
                page=1,
                source_quote="Submit the project report by 20 December 2026.",
            ),
            DocumentActionModel(
                title="Fake action",
                due_date_text="1 January 2099",
                priority="High",
                page=1,
                source_quote="Nonexistent quote xyz123.",
            ),
        ],
        financial_amounts=[
            DocumentAmountModel(
                amount="$99,999",
                context="Fake fee",
                page=1,
                source_quote="Fake quote not present",
            )
        ],
    )

    with (
        patch("app.document_analyzer.has_openai_api_key", return_value=True),
        patch("app.document_analyzer.ask_ai_structured", return_value=fake_llm),
    ):
        analysis = analyze_document(text, allow_llm=True)

    assert len(analysis["important_dates"]) == 1
    assert analysis["important_dates"][0]["date"] == "20 December 2026"
    assert len(analysis["action_items"]) == 1
    assert analysis["action_items"][0]["title"] == "Submit the project report"
    assert analysis["financial_amounts"] == []


def test_convert_selected_actions_into_tasks_and_prevent_duplicates():
    selected = [
        {
            "title": "Submit the final project report",
            "due_date": "20 December 2026",
            "priority": "High",
            "category": "Education",
            "page": 1,
            "source_quote": "Submit the final project report by 20 December 2026.",
        },
        {
            "title": "Prepare presentation slides",
            "due_date": "22 December 2026",
            "priority": "Medium",
            "category": "Education",
            "page": 2,
            "source_quote": "Prepare presentation slides before the review.",
        },
    ]
    existing = [
        {
            "id": 10,
            "title": "submit the final project report",
            "due_date": "20 December 2026",
            "priority": "High",
            "status": "Pending",
        }
    ]

    proposals, skipped = prepare_document_action_tasks(selected, existing)
    assert len(skipped) == 1
    assert skipped[0]["title"] == "Submit the final project report"
    assert len(proposals) == 1
    assert proposals[0]["title"] == "Prepare presentation slides"
    assert "Page 2" in proposals[0]["notes"]


def test_backwards_compatible_extract_text_from_pdf():
    pdf = _build_text_pdf([["Hello LifeAdmin PDF"]])
    text = extract_text_from_pdf(pdf)
    assert "Hello LifeAdmin PDF" in text
