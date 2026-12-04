import re
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.task_date_parser import MONTH_PATTERN, parse_date_and_time
from app.agents.task_parser import infer_category, suggest_priority
from app.ai_client import (
    OpenAIRequestError,
    OpenAIUnavailableError,
    ask_ai_structured,
    ask_ai_vision_ocr,
    has_openai_api_key,
)
from app.utils.pdf_reader import PDFExtractionResult


class DocumentDateModel(BaseModel):
    label: str = Field(description="What this date refers to, e.g. 'Final report submission'.")
    date_text: str = Field(description="Date string exactly as written in the document.")
    is_uncertain: bool = Field(default=False, description="True if the date is approximate, incomplete, or ambiguous.")
    page: int | None = None
    source_quote: str = Field(description="Short verbatim snippet from the document containing this date.")


class DocumentActionModel(BaseModel):
    title: str = Field(description="Clear, concise, actionable task title.")
    due_date_text: str | None = Field(default=None, description="Explicit date phrase from the document if one exists.")
    due_time: str | None = None
    priority: Literal["Low", "Medium", "High"] = "Medium"
    category: str | None = None
    notes: str | None = None
    page: int | None = None
    source_quote: str = Field(description="Verbatim sentence or bullet supporting this action item.")
    is_uncertain: bool = False


class DocumentAmountModel(BaseModel):
    amount: str = Field(description="Exact monetary amount string from the document.")
    context: str = Field(description="What the amount represents.")
    page: int | None = None
    source_quote: str


class StructuredDocumentModel(BaseModel):
    document_title: str = Field(description="Document title or best descriptive heading from the text.")
    document_type: str = Field(description="Category such as Academic, Bill / Invoice, Rent / Lease, Insurance, Career, Warranty, or General.")
    summary: str = Field(description="Concise 1-3 sentence factual summary grounded only in the document.")
    important_dates: list[DocumentDateModel] = Field(default_factory=list)
    action_items: list[DocumentActionModel] = Field(default_factory=list)
    financial_amounts: list[DocumentAmountModel] = Field(default_factory=list)
    organizations_and_people: list[str] = Field(default_factory=list)
    important_instructions: list[str] = Field(default_factory=list)
    priority_statements: list[str] = Field(default_factory=list)


ACTION_SENTENCE_PATTERNS = [
    r"\bsubmit(?:s|ted|ting)?\b",
    r"\bpay(?:s|ment|ing|paid)?\b",
    r"\brenew(?:s|al|ed|ing)?\b",
    r"\battend(?:s|ed|ing)?\b",
    r"\bprepare(?:s|d|ing)?\b",
    r"\breview(?:s|ed|ing)?\b",
    r"\bemail(?:s|ed|ing)?\b",
    r"\bapply(?:s|ied|ing)?\b",
    r"\bregister(?:s|ed|ing)?\b",
    r"\brespond(?:s|ed|ing)?\b",
    r"\bcomplete(?:s|d|ing)?\b",
    r"\bsend\b",
    r"\bupload\b",
    r"\bsign\b",
    r"\bmust\b",
    r"\brequired to\b",
]

AMOUNT_REGEX = re.compile(
    r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s*[\d,]+(?:\.\d{1,2})?",
    re.IGNORECASE,
)

DATE_REGEXES = [
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_PATTERN})\s*,?\s*\d{{4}}\b", re.IGNORECASE),
    re.compile(rf"\b(?:{MONTH_PATTERN})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,?\s*\d{{4}})\b", re.IGNORECASE),
    re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b"),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_PATTERN})\b", re.IGNORECASE),
]

PRIORITY_KEYWORDS = (
    "urgent", "urgently", "immediately", "overdue", "final deadline",
    "high priority", "mandatory", "strictly", "late fee", "penalty", "must",
)

ORG_OR_PERSON_REGEX = re.compile(
    r"\b(?:[A-Z][a-zA-Z&]+(?:\s+[A-Z][a-zA-Z&]+){1,4}\s+"
    r"(?:University|Institute|College|Bank|Ltd\.?|Limited|Inc\.?|Corp\.?|Corporation|Insurance|Department|Authority|Board)"
    r"|(?:Prof\.|Dr\.|Mr\.|Ms\.|Mrs\.)\s+[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\b"
)


def _detect_document_type(text: str) -> str:
    text_lower = text.lower()
    if any(p in text_lower for p in ("project report", "project submission", "assignment", "coursework", "college", "university", "academic", "student", "exam")):
        return "Education"
    if any(p in text_lower for p in ("rental agreement", "rent agreement", "lease agreement", "tenancy agreement", "landlord", "tenant")):
        return "Rent / Lease"
    if any(p in text_lower for p in ("insurance policy", "insurance premium", "insured person", "insurance")):
        return "Insurance"
    if any(p in text_lower for p in ("invoice", "payment due", "amount payable", "utility bill", "electricity bill", "bill")):
        return "Bill / Invoice"
    if "warranty" in text_lower:
        return "Warranty"
    if any(p in text_lower for p in ("offer letter", "internship", "interview", "employment", "hr ")):
        return "Career / Employment"
    return "General Document"


def _split_sentences_with_pages(text: str, pages: list[dict] | None = None) -> list[tuple[int | None, str]]:
    """Split text into sentences/lines preserving 1-based page numbers without breaking 'Rs.' etc."""
    split_pattern = (
        r"(?<!\bRs\.)(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bProf\.)(?<!\bNo\.)(?<!\bLtd\.)(?<!\bInc\.)"
        r"(?<=[.!?])\s+|\n+"
    )
    items: list[tuple[int | None, str]] = []
    if pages:
        for page in pages:
            pnum = page.get("page_number")
            ptext = page.get("text") or ""
            for chunk in re.split(split_pattern, ptext):
                cleaned = re.sub(r"\s+", " ", chunk).strip()
                if cleaned:
                    items.append((pnum, cleaned))
    else:
        for chunk in re.split(split_pattern, text):
            cleaned = re.sub(r"\s+", " ", chunk).strip()
            if cleaned:
                items.append((None, cleaned))
    return items


def _clean_action_title(sentence: str) -> str:
    title = re.sub(r"^(?:please\s+|note:\s+|action:\s+|important:\s+|[-*•\d.)\s]+)+", "", sentence, flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title).strip(" .;:-")
    return title[:140]


def _verify_quote_in_text(quote: str, full_text: str) -> bool:
    if not quote or not full_text:
        return False
    norm_quote = re.sub(r"\s+", " ", quote).strip().lower()
    norm_text = re.sub(r"\s+", " ", full_text).strip().lower()
    if norm_quote in norm_text:
        return True
    words = [w for w in re.findall(r"[a-z0-9]+", norm_quote) if len(w) > 2]
    if not words:
        return False
    hits = sum(1 for w in words if w in norm_text)
    return hits / len(words) >= 0.7


def _deterministic_extract(
    text: str,
    pages: list[dict] | None = None,
    filename: str | None = None,
) -> dict:
    sentences = _split_sentences_with_pages(text, pages)
    doc_type = _detect_document_type(text)

    # Title from first non-empty meaningful line or filename
    first_lines = [s for _, s in sentences if len(s) >= 4]
    doc_title = first_lines[0][:100] if first_lines else (filename or "Uploaded Document")

    important_dates: list[dict] = []
    seen_date_keys: set[tuple[str, str]] = set()
    financial_amounts: list[dict] = []
    seen_amounts: set[tuple[str, str]] = set()
    action_items: list[dict] = []
    seen_actions: set[str] = set()
    important_instructions: list[str] = []
    priority_statements: list[str] = []

    for page_num, sentence in sentences:
        sentence_lower = sentence.lower()

        # Dates
        matched_spans: list[str] = []
        for regex in DATE_REGEXES:
            for m in regex.finditer(sentence):
                raw_date = m.group(0).strip()
                if any(raw_date in prev and raw_date != prev for prev in matched_spans):
                    continue
                matched_spans.append(raw_date)
                parsed = parse_date_and_time(raw_date)
                is_uncertain = parsed.is_ambiguous or parsed.is_invalid or (parsed.due_date is None)
                if not re.search(r"\b\d{4}\b", raw_date):
                    is_uncertain = True
                norm_date = parsed.due_date or raw_date
                key = (raw_date.lower(), sentence[:50].lower())
                if key not in seen_date_keys:
                    seen_date_keys.add(key)
                    label = sentence[:80].strip(" .;:-")
                    important_dates.append(
                        {
                            "label": label,
                            "date": norm_date,
                            "raw_text": raw_date,
                            "is_uncertain": is_uncertain,
                            "page": page_num,
                            "source_quote": sentence,
                        }
                    )

        # Financial amounts
        for m in AMOUNT_REGEX.finditer(sentence):
            amt = re.sub(r"\s+", " ", m.group(0)).strip()
            key = (amt, sentence[:40].lower())
            if key not in seen_amounts:
                seen_amounts.add(key)
                financial_amounts.append(
                    {
                        "amount": amt,
                        "context": sentence[:100],
                        "page": page_num,
                        "source_quote": sentence,
                    }
                )

        # Priority statements
        if any(kw in sentence_lower for kw in PRIORITY_KEYWORDS):
            if sentence not in priority_statements:
                priority_statements.append(sentence)

        # Important instructions
        if re.search(r"\b(?:must|required|mandatory|ensure|please|note that|instructions?)\b", sentence_lower):
            if sentence not in important_instructions and len(important_instructions) < 8:
                important_instructions.append(sentence)

        # Action items
        if any(re.search(pat, sentence_lower) for pat in ACTION_SENTENCE_PATTERNS):
            title = _clean_action_title(sentence)
            norm_title = title.lower()
            if title and norm_title not in seen_actions:
                seen_actions.add(norm_title)
                date_info = parse_date_and_time(sentence)
                explicit_prio = "High" if any(kw in sentence_lower for kw in PRIORITY_KEYWORDS) else None
                prio, prio_source, _ = suggest_priority(
                    title=title,
                    due_date=date_info.due_date,
                    user_request=sentence,
                    explicit_priority=explicit_prio,
                )
                action_items.append(
                    {
                        "title": title,
                        "due_date": date_info.due_date,
                        "due_time": date_info.due_time,
                        "priority": prio,
                        "priority_source": prio_source,
                        "category": infer_category(sentence) or doc_type,
                        "notes": None,
                        "page": page_num,
                        "source_quote": sentence,
                        "is_uncertain": date_info.is_ambiguous or date_info.is_invalid,
                    }
                )

    entities = []
    for m in ORG_OR_PERSON_REGEX.finditer(text):
        ent = re.sub(r"\s+", " ", m.group(0)).strip()
        if ent not in entities:
            entities.append(ent)

    summary_parts = [f"{doc_type} document"]
    if important_dates:
        summary_parts.append(f"with {len(important_dates)} key date(s)")
    if action_items:
        summary_parts.append(f"and {len(action_items)} action item(s)")
    if financial_amounts:
        summary_parts.append(f"(mentions {financial_amounts[0]['amount']})")
    summary = " ".join(summary_parts) + "."

    return {
        "document_title": doc_title,
        "document_type": doc_type,
        "summary": summary,
        "important_dates": important_dates,
        "action_items": action_items,
        "financial_amounts": financial_amounts,
        "organizations_and_people": entities[:10],
        "important_instructions": important_instructions,
        "priority_statements": priority_statements[:8],
    }


def analyze_document(
    text: str,
    *,
    pages: list[dict] | None = None,
    filename: str | None = None,
    pdf_info: PDFExtractionResult | None = None,
    attempt_ocr: bool = True,
    allow_llm: bool = True,
) -> dict:
    """
    Analyze extracted document text using deterministic verification + optional OpenAI structured analysis.
    Preserves backwards-compatible top-level fields while providing full structured intelligence.
    """
    ocr_used = False
    ocr_required = False
    warnings: list[str] = []

    if pdf_info is not None:
        if pdf_info.status in {"corrupted", "encrypted"}:
            return {
                "status": pdf_info.status,
                "ocr_required": False,
                "ocr_used": False,
                "error": pdf_info.error_message,
                "document_type": "Unknown",
                "important_date": None,
                "amount": None,
                "action_required": None,
                "priority": "Low",
                "important_dates": [],
                "action_items": [],
                "financial_amounts": [],
                "organizations_and_people": [],
                "important_instructions": [],
                "priority_statements": [],
            }

        if pdf_info.status == "scanned_ocr_required":
            if attempt_ocr and allow_llm and has_openai_api_key() and pdf_info.embedded_images:
                try:
                    ocr_text = ask_ai_vision_ocr(
                        pdf_info.embedded_images,
                        "Transcribe all readable text verbatim from these document images. "
                        "Do not summarize or invent anything. If unreadable, reply UNREADABLE.",
                    )
                    if ocr_text and "UNREADABLE" not in ocr_text.upper():
                        text = ocr_text
                        pages = [{"page_number": 1, "text": ocr_text, "image_count": pdf_info.total_images}]
                        ocr_used = True
                except Exception as exc:
                    warnings.append(f"OCR fallback could not run: {exc}")

            if not (text or "").strip():
                return {
                    "status": "scanned_ocr_required",
                    "ocr_required": True,
                    "ocr_used": False,
                    "error": pdf_info.error_message or "Scanned PDF detected. OCR is required to analyze this document.",
                    "document_type": "Unknown",
                    "important_date": None,
                    "amount": None,
                    "action_required": None,
                    "priority": "Low",
                    "important_dates": [],
                    "action_items": [],
                    "financial_amounts": [],
                    "organizations_and_people": [],
                    "important_instructions": [],
                    "priority_statements": [],
                }

        elif pdf_info.status == "empty":
            return {
                "status": "empty",
                "ocr_required": False,
                "ocr_used": False,
                "error": pdf_info.error_message or "The uploaded PDF contains no readable text.",
                "document_type": "Unknown",
                "important_date": None,
                "amount": None,
                "action_required": None,
                "priority": "Low",
                "important_dates": [],
                "action_items": [],
                "financial_amounts": [],
                "organizations_and_people": [],
                "important_instructions": [],
                "priority_statements": [],
            }

        if not pages and pdf_info.pages:
            pages = pdf_info.pages

    if not (text or "").strip():
        return {
            "status": "empty",
            "ocr_required": ocr_required,
            "ocr_used": ocr_used,
            "error": "No readable text was provided for analysis.",
            "document_type": "Unknown",
            "important_date": None,
            "amount": None,
            "action_required": None,
            "priority": "Low",
            "important_dates": [],
            "action_items": [],
            "financial_amounts": [],
            "organizations_and_people": [],
            "important_instructions": [],
            "priority_statements": [],
        }

    det = _deterministic_extract(text, pages=pages, filename=filename)
    analysis_source = "rules"

    if allow_llm and has_openai_api_key():
        if pages:
            labeled = "\n\n".join(
                f"[Page {p.get('page_number')}]\n{p.get('text', '')}"
                for p in pages
                if p.get("text")
            )
        else:
            labeled = text

        try:
            llm_doc = ask_ai_structured(
                prompt=f"Filename: {filename or 'document.pdf'}\n\nDocument text:\n{labeled[:18000]}",
                text_format=StructuredDocumentModel,
                instructions=(
                    "Analyze this document accurately and return structured findings. "
                    "STRICT GROUNDING RULES: Never invent dates, amounts, names, or action items. "
                    "Every date, amount, and action item MUST include a verbatim source_quote from the document "
                    "and the exact page number if shown. If a date is approximate, ambiguous, or missing a year, "
                    "set is_uncertain=true."
                ),
            )
            analysis_source = "hybrid_llm"

            if llm_doc.document_title:
                det["document_title"] = llm_doc.document_title
            if llm_doc.document_type:
                det["document_type"] = llm_doc.document_type
            if llm_doc.summary:
                det["summary"] = llm_doc.summary

            # Verify LLM items against actual document text before accepting.
            verified_dates = []
            for d in llm_doc.important_dates:
                if _verify_quote_in_text(d.source_quote, text) or _verify_quote_in_text(d.date_text, text):
                    parsed = parse_date_and_time(d.date_text)
                    verified_dates.append(
                        {
                            "label": d.label,
                            "date": parsed.due_date or d.date_text,
                            "raw_text": d.date_text,
                            "is_uncertain": bool(d.is_uncertain or parsed.is_ambiguous or parsed.is_invalid or not parsed.due_date),
                            "page": d.page,
                            "source_quote": d.source_quote,
                        }
                    )
            if verified_dates:
                det["important_dates"] = verified_dates

            verified_actions = []
            for a in llm_doc.action_items:
                if _verify_quote_in_text(a.source_quote, text):
                    parsed = parse_date_and_time(a.due_date_text or "")
                    verified_actions.append(
                        {
                            "title": a.title.strip(),
                            "due_date": parsed.due_date,
                            "due_time": a.due_time or parsed.due_time,
                            "priority": a.priority,
                            "priority_source": "ai_suggested",
                            "category": a.category or det["document_type"],
                            "notes": a.notes,
                            "page": a.page,
                            "source_quote": a.source_quote,
                            "is_uncertain": bool(a.is_uncertain or parsed.is_ambiguous or parsed.is_invalid),
                        }
                    )
            if verified_actions:
                det["action_items"] = verified_actions

            verified_amounts = [
                {
                    "amount": amt.amount,
                    "context": amt.context,
                    "page": amt.page,
                    "source_quote": amt.source_quote,
                }
                for amt in llm_doc.financial_amounts
                if _verify_quote_in_text(amt.amount, text) or _verify_quote_in_text(amt.source_quote, text)
            ]
            if verified_amounts:
                det["financial_amounts"] = verified_amounts

            if llm_doc.organizations_and_people:
                det["organizations_and_people"] = [
                    e for e in llm_doc.organizations_and_people if _verify_quote_in_text(e, text)
                ] or det["organizations_and_people"]

            if llm_doc.important_instructions:
                det["important_instructions"] = llm_doc.important_instructions

            if llm_doc.priority_statements:
                det["priority_statements"] = llm_doc.priority_statements

        except (OpenAIUnavailableError, OpenAIRequestError, Exception) as exc:
            warnings.append(f"AI analysis unavailable ({exc}); used deterministic extraction.")

    # Populate backwards-compatible top-level summary fields.
    first_date = det["important_dates"][0]["date"] if det["important_dates"] else None
    first_amount = det["financial_amounts"][0]["amount"] if det["financial_amounts"] else None
    first_action = det["action_items"][0]["title"] if det["action_items"] else None

    if det["action_items"]:
        priorities = [item.get("priority", "Medium") for item in det["action_items"]]
        if "High" in priorities or det["priority_statements"]:
            top_priority = "High"
        elif "Medium" in priorities:
            top_priority = "Medium"
        else:
            top_priority = "Low"
    elif det["priority_statements"]:
        top_priority = "High"
    else:
        top_priority = "Low"

    return {
        "status": "ok",
        "ocr_required": ocr_required,
        "ocr_used": ocr_used,
        "error": None,
        "warnings": warnings,
        "analysis_source": analysis_source,
        "document_title": det["document_title"],
        "document_type": det["document_type"],
        "summary": det["summary"],
        "important_date": first_date,
        "amount": first_amount,
        "action_required": first_action,
        "priority": top_priority,
        "important_dates": det["important_dates"],
        "action_items": det["action_items"],
        "financial_amounts": det["financial_amounts"],
        "organizations_and_people": det["organizations_and_people"],
        "important_instructions": det["important_instructions"],
        "priority_statements": det["priority_statements"],
        "source_pages": pages or [{"page_number": 1, "text": text, "image_count": 0}],
    }


def prepare_document_action_tasks(
    selected_items: list[dict],
    existing_tasks: list[dict] | list[tuple],
) -> tuple[list[dict], list[dict]]:
    """
    Build approval-ready task proposals from selected document action items,
    preventing duplicates against existing Pending tasks.
    """
    existing_keys: set[tuple[str, str | None]] = set()
    for task in existing_tasks or []:
        if isinstance(task, dict):
            status = task.get("status", "Pending")
            title = (task.get("title") or "").strip().lower()
            due_date = task.get("due_date")
        else:
            status = task[4] if len(task) > 4 else "Pending"
            title = str(task[1]).strip().lower()
            due_date = task[2] if len(task) > 2 else None
        if str(status) == "Pending" and title:
            existing_keys.add((title, due_date))

    proposals: list[dict] = []
    duplicates: list[dict] = []
    seen_new: set[tuple[str, str | None]] = set()

    for item in selected_items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        due_date = item.get("due_date")
        key = (title.lower(), due_date)
        if key in existing_keys or key in seen_new:
            duplicates.append(item)
            continue
        seen_new.add(key)
        proposals.append(
            {
                "title": title,
                "due_date": due_date,
                "due_time": item.get("due_time"),
                "priority": item.get("priority", "Medium"),
                "priority_source": item.get("priority_source", "ai_suggested"),
                "category": item.get("category"),
                "notes": item.get("notes") or (
                    f"From document (Page {item['page']}): {item['source_quote']}"
                    if item.get("page") and item.get("source_quote")
                    else item.get("source_quote")
                ),
            }
        )

    return proposals, duplicates
