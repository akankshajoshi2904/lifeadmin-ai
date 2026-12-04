import re
from datetime import date, datetime

from app.agents.task_date_parser import (
    MONTH_ABBR,
    MONTH_PATTERN,
    get_current_datetime,
    parse_stored_date,
)

DATE_PATTERN = (
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+"
    rf"(?:{MONTH_PATTERN})"
    rf"(?:\s*,?\s*\d{{4}})?"
)

MDY_DATE_PATTERN = (
    rf"(?:{MONTH_PATTERN})\s+"
    rf"\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,?\s*\d{{4}})?"
)

NUMERIC_DATE_PATTERN = r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})"

ORDINAL_DAY_PATTERN = r"(?:the\s+)?\d{1,2}(?:st|nd|rd|th)"

RELATIVE_DATE_PATTERN = (
    r"(?:day after tomorrow|today|tomorrow|yesterday|tonight|"
    r"this evening|this afternoon|this morning|this weekend|"
    r"next week|next month|end of (?:the |this )?month|end of (?:the |this )?week|"
    r"in \w+ days?|in \w+ weeks?|\w+ days? ago|\w+ weeks? ago|"
    r"(?:this|next|last)\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|"
    r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)(?:\s+next\s+week)?|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
)

TIME_PATTERN = (
    r"(?:at|by|around|before)?\s*(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"\d{1,2}:\d{2}|noon|midnight)"
)

CATEGORY_KEYWORDS = {
    "Finance & Bills": (
        "bill", "electricity", "water bill", "internet bill", "rent", "invoice",
        "tax", "payment", "pay ", "bank", "insurance", "premium", "fee", "tuition",
    ),
    "Academic": (
        "assignment", "exam", "professor", "class", "lecture", "homework",
        "coursework", "thesis", "project report", "project submission", "study",
        "quiz", "lab", "college", "university", "semester",
    ),
    "Career": (
        "interview", "internship", "resume", "cv", "job", "application",
        "offer", "linkedin", "cover letter", "portfolio", "recruiter",
    ),
    "Meetings": (
        "meeting", "call with", "sync", "appointment", "doctor", "dentist",
        "session with", "standup",
    ),
    "Health": (
        "gym", "workout", "medicine", "doctor", "dentist", "health", "checkup",
    ),
}

HIGH_IMPORTANCE_KEYWORDS = (
    "exam", "interview", "deadline", "submission", "bill", "rent",
    "tax", "insurance", "application", "internship", "visa", "passport",
    "important", "critical", "essential", "must",
)

SMALL_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def extract_requested_priority(user_request: str) -> str | None:
    """Extract an explicitly requested priority from user text."""
    request = user_request or ""

    patterns = [
        r"\bpriority\s+(?:to|as|is)\s+(low|medium|high)\b",
        r"\b(low|medium|high)\s+priority\b",
        r"\b(?:set|change|make|mark|update|lower|raise|"
        r"increase|decrease)\b.{0,100}?\bto\s+(low|medium|high)\b",
        r"\b(?:make|mark|set)\s+(?:it|this|that)\s+(?:to\s+)?(low|medium|high)\b",
        r"\b(urgent|urgently|asap|as soon as possible)\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, request, flags=re.IGNORECASE)
        if not match:
            continue

        value = next((group for group in match.groups() if group), None)
        if not value:
            continue

        value = value.lower()
        if value in {"urgent", "urgently", "asap", "as soon as possible"}:
            return "High"
        return value.title()

    return None


def suggest_priority(
    title: str,
    due_date: str | None = None,
    user_request: str = "",
    explicit_priority: str | None = None,
    reference_dt: datetime | date | None = None,
) -> tuple[str, str, str]:
    """Return (priority, source, reason), never overwriting explicit user choice."""
    if explicit_priority in {"Low", "Medium", "High"}:
        return explicit_priority, "user", f"User requested {explicit_priority} priority"

    combined = f"{title} {user_request}".lower()
    today = get_current_datetime(reference_dt).date()
    parsed_due = parse_stored_date(due_date)
    days_left = (parsed_due - today).days if parsed_due else None

    if days_left is not None:
        if days_left < 0:
            return "High", "ai_suggested", "Task deadline is already overdue"
        if days_left == 0:
            return "High", "ai_suggested", "Due today"
        if days_left == 1:
            return "High", "ai_suggested", "Due tomorrow"
        if days_left <= 3:
            return "High", "ai_suggested", f"Due in {days_left} days"
        if days_left <= 7 and any(kw in combined for kw in HIGH_IMPORTANCE_KEYWORDS):
            return "High", "ai_suggested", "Important responsibility due within 7 days"
        if days_left > 30 and not any(kw in combined for kw in HIGH_IMPORTANCE_KEYWORDS):
            return "Low", "ai_suggested", f"Deadline is {days_left} days away"

    if any(kw in combined for kw in ("important", "critical", "essential")):
        return "High", "ai_suggested", "Marked as important"

    return "Medium", "default", "Default priority (no urgency specified)"


def infer_category(text: str) -> str | None:
    """Infer a sensible task category from text, or None if not clearly matched."""
    lower = f" {(text or '').lower()} "
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            return category
    return None


def _strip_dates_times_and_priority(text: str) -> str:
    """Remove trailing/inline date, time, and priority phrases from a task title."""
    cleaned = text

    cleaned = re.sub(
        r"\s+(?:and\s+)?(?:set|change|make|mark|update|give|"
        r"assign|raise|lower|increase|decrease)\s+"
        r"(?:the\s+)?(?:priority|deadline|due date)\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    cleaned = re.sub(
        r"\s+(?:with\s+)?(?:low|medium|high)\s+priority\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    cleaned = re.sub(
        r"\s+(?:as\s+)?(?:urgent|urgently|asap|as soon as possible)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # Remove explicit numeric and named dates with optional prepositions.
    for date_pat in (NUMERIC_DATE_PATTERN, DATE_PATTERN, MDY_DATE_PATTERN):
        cleaned = re.sub(
            rf"\s+(?:by|before|on|until|till|due\s+on|due\s+by)\s+(?:the\s+)?{date_pat}\b",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            rf"\s+{date_pat}\b",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )

    # Remove ordinal day ("by the 15th").
    cleaned = re.sub(
        rf"\s+(?:by|before|on|until|till|due\s+on|due\s+by)\s+{ORDINAL_DAY_PATTERN}\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # Remove relative date phrases with optional prepositions.
    cleaned = re.sub(
        rf"\s+(?:by|before|on|for|until|till|due\s+on|due\s+by)\s+(?:the\s+)?{RELATIVE_DATE_PATTERN}\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        rf"\s+{RELATIVE_DATE_PATTERN}\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # Remove time phrases ("at 11 AM").
    cleaned = re.sub(
        rf"\s+{TIME_PATTERN}\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    return re.sub(r"\s+", " ", cleaned).strip()


def extract_task_title(user_request: str) -> str:
    """Extract the task title, excluding dates, times, and metadata instructions."""
    request = (user_request or "").strip()
    if not request:
        return ""

    # Bare command phrases with no actual task content should return empty string.
    if re.match(
        r"^(?:please\s+)?(?:create|add|make|new|schedule)\s+(?:a\s+)?(?:task|reminder|to-?do)[.!?]*$",
        request,
        flags=re.IGNORECASE,
    ):
        return ""

    # Explicit quoted titles take precedence.
    quoted = re.search(r"""["']([^"']+)["']""", request)
    if quoted:
        return quoted.group(1).strip()

    # Handle two-clause conversational patterns:
    # "My interview is next Monday, remind me to prepare."
    # "My exam is in two weeks, I should start preparing."
    two_clause = re.match(
        r"^(?:my\s+)?(.+?)\s+(?:is|are)\s+.+?[,;]\s*"
        r"(?:remind me to|please remind me to|i should|i need to|i have to|i must)\s+(.+?)[.!?]*$",
        request,
        flags=re.IGNORECASE,
    )
    if two_clause:
        subject = two_clause.group(1).strip()
        action = _strip_dates_times_and_priority(two_clause.group(2).strip())
        action_lower = action.lower()
        if action_lower in {"prepare", "start preparing", "study", "revise", "get ready"}:
            return f"prepare for {subject}".strip(" \t\r\n\"'.,;:!?-")
        if subject.lower() not in action_lower:
            return f"{action} ({subject})".strip(" \t\r\n\"'.,;:!?-")
        return action.strip(" \t\r\n\"'.,;:!?-")

    # Ignore a later sentence that only supplies metadata.
    request = re.split(
        r"(?<=[.!?])\s+(?=(?:set|change|make|mark|update|"
        r"give|assign|raise|lower|increase|decrease)\b)",
        request,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()

    prefixes = [
        r"^(?:please\s+)?remind me to\s+",
        r"^(?:please\s+)?remind me about\s+",
        r"^(?:please\s+)?create a task called\s+",
        r"^(?:please\s+)?create a task to\s+",
        r"^(?:please\s+)?create a task for\s+",
        r"^(?:please\s+)?create task called\s+",
        r"^(?:please\s+)?create task to\s+",
        r"^(?:please\s+)?add a task called\s+",
        r"^(?:please\s+)?add a task to\s+",
        r"^(?:please\s+)?add a task for\s+",
        r"^(?:please\s+)?make a task called\s+",
        r"^(?:please\s+)?make a task to\s+",
        r"^(?:please\s+)?make a reminder to\s+",
        r"^(?:please\s+)?set a reminder to\s+",
        r"^(?:please\s+)?new task to\s+",
        r"^(?:please\s+)?new task for\s+",
        r"^(?:please\s+)?don't forget to\s+",
        r"^(?:please\s+)?do not forget to\s+",
        r"^(?:please\s+)?remember to\s+",
        r"^(?:please\s+)?i forgot to\s+",
        r"^(?:please\s+)?forgot to\s+",
        r"^(?:please\s+)?i need to\s+",
        r"^(?:please\s+)?i have to\s+",
        r"^(?:please\s+)?i must\s+",
        r"^(?:please\s+)?i should\s+",
        r"^(?:please\s+)?i want to\s+",
        r"^(?:please\s+)?i have (?:a|an|my)\s+",
    ]

    for prefix in prefixes:
        updated = re.sub(prefix, "", request, count=1, flags=re.IGNORECASE)
        if updated != request:
            request = updated
            break

    request = _strip_dates_times_and_priority(request)

    request = re.sub(
        r"^(?:to|for)\s+",
        "",
        request,
        flags=re.IGNORECASE,
    )

    return request.strip(" \t\r\n\"'.,;:!?-")


def extract_filter_criteria(user_request: str) -> dict:
    """Extract structured query filters from natural-language listing requests."""
    lower = re.sub(r"\s+", " ", (user_request or "").lower().strip())
    criteria: dict = {}

    # Status filters
    if re.search(r"\bcompleted\b|\bdone\b|\bfinished\b", lower) and not re.search(r"\bpending\b|\bremaining\b", lower):
        criteria["status"] = "Completed"
    elif re.search(r"\ball\s+(?:my\s+)?tasks\b|\beverything\b", lower) and "overdue" not in lower:
        criteria["status"] = "All"
    elif re.search(r"\bpending\b|\bremaining\b|\bto-do\b|\btodo\b|\bneed to finish\b", lower):
        criteria["status"] = "Pending"

    # Priority filter
    prio_match = re.search(r"\b(high|medium|low)[- ]priority\b|\bpriority\s+(high|medium|low)\b", lower)
    if prio_match:
        criteria["priority"] = (prio_match.group(1) or prio_match.group(2)).title()

    # Due scope filters
    if re.search(r"\boverdue\b|\bpast due\b|\bmissed\b", lower):
        criteria["due_scope"] = "overdue"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bwithout\s+(?:a\s+)?deadlines?\b|\bno\s+deadlines?\b|\bno\s+due\s+date\b", lower):
        criteria["due_scope"] = "no_deadline"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bdue\s+today\b|\bfor\s+today\b", lower):
        criteria["due_scope"] = "today"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bdue\s+tomorrow\b|\bfor\s+tomorrow\b", lower):
        criteria["due_scope"] = "tomorrow"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bthis\s+week\b", lower):
        criteria["due_scope"] = "this_week"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bnext\s+week\b", lower):
        criteria["due_scope"] = "next_week"
        criteria.setdefault("status", "Pending")
    elif re.search(r"\bthis\s+month\b", lower):
        criteria["due_scope"] = "this_month"
        criteria.setdefault("status", "Pending")

    # Month filter: "due in December" / "in December"
    month_match = re.search(rf"\b(?:due\s+)?in\s+({MONTH_PATTERN})\b", user_request or "", re.IGNORECASE)
    if month_match:
        criteria["due_month"] = MONTH_ABBR[month_match.group(1).lower()]

    # Top-N limit: "three most urgent", "top 3", "2 tasks"
    top_match = re.search(
        r"\b(?:top\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+most\s+(?:urgent|important|priority)\b"
        r"|\btop\s+(\d+|one|two|three|four|five)\b",
        lower,
    )
    if top_match:
        raw_n = top_match.group(1) or top_match.group(2)
        n = int(raw_n) if raw_n.isdigit() else SMALL_NUMBER_WORDS.get(raw_n)
        if n:
            criteria["limit"] = n
            criteria["sort_by"] = "urgency"
            criteria.setdefault("status", "Pending")

    if re.search(r"\bmost\s+urgent\b|\bdo\s+first\b|\bwhat\s+first\b|\bprioritiz\w*\b|\bfocus\s+on\b", lower):
        criteria["sort_by"] = "urgency"
        criteria.setdefault("status", "Pending")

    return criteria
