import calendar
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

MONTH_ABBR = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

MONTH_PATTERN = (
    r"January|February|March|April|May|June|July|August|"
    r"September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fourteen": 14,
}


@dataclass
class DateParseResult:
    due_date: str | None = None
    due_time: str | None = None
    parsed_date: date | None = None
    is_past: bool = False
    is_ambiguous: bool = False
    ambiguity_message: str | None = None
    is_invalid: bool = False
    error_message: str | None = None
    matched_text: str | None = None


def get_app_timezone() -> ZoneInfo:
    """Return the configured application timezone (defaults to Asia/Kolkata)."""
    tz_name = os.getenv("APP_TIMEZONE")
    if not tz_name:
        try:
            import streamlit as st

            tz_name = st.secrets.get("APP_TIMEZONE")
        except Exception:
            tz_name = None

    tz_name = (tz_name or "Asia/Kolkata").strip()
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def get_current_datetime(reference_dt: datetime | date | None = None) -> datetime:
    """Return current timezone-aware datetime, or normalize a supplied reference."""
    tz = get_app_timezone()
    if reference_dt is None:
        return datetime.now(tz)
    if isinstance(reference_dt, datetime):
        return reference_dt if reference_dt.tzinfo else reference_dt.replace(tzinfo=tz)
    return datetime(reference_dt.year, reference_dt.month, reference_dt.day, 12, 0, tzinfo=tz)


def format_date(value: date) -> str:
    """Format dates canonically without a leading zero on the day."""
    return f"{value.day} {value.strftime('%B %Y')}"


def parse_stored_date(value: str | None) -> date | None:
    """Parse canonical or common stored date strings into a date object."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in ("%d %B %Y", "%Y-%m-%d", "%d %b %Y", "%B %d, %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _word_or_int(token: str) -> int | None:
    token = token.strip().lower()
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


def _format_time(hour: int, minute: int) -> str:
    dt = datetime(2000, 1, 1, hour, minute)
    return dt.strftime("%I:%M %p").lstrip("0")


def extract_due_time(user_request: str) -> str | None:
    """Extract an explicit or conversational time of day."""
    if not user_request or not user_request.strip():
        return None

    text = user_request.strip()
    lower = text.lower()

    # Explicit 12-hour time: "11 AM", "11:30 pm", "at 5pm"
    m12 = re.search(
        r"\b(?:at|by|around|before)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
        lower,
    )
    if m12:
        hour = int(m12.group(1))
        minute = int(m12.group(2) or 0)
        meridiem = m12.group(3)
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            if meridiem == "pm" and hour != 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            return _format_time(hour, minute)

    # Explicit 24-hour time preceded by time preposition: "at 14:30", "by 17:00"
    m24 = re.search(
        r"\b(?:at|by|around|before)\s+(\d{1,2}):(\d{2})\b",
        lower,
    )
    if m24:
        hour = int(m24.group(1))
        minute = int(m24.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return _format_time(hour, minute)

    if re.search(r"\bnoon\b", lower):
        return "12:00 PM"
    if re.search(r"\bmidnight\b", lower):
        return "11:59 PM"
    if re.search(r"\bthis evening\b", lower):
        return "6:00 PM"
    if re.search(r"\btonight\b", lower):
        return "8:00 PM"
    if re.search(r"\bthis afternoon\b", lower):
        return "2:00 PM"
    if re.search(r"\bthis morning\b", lower):
        return "9:00 AM"

    return None


def _build_date_result(
    parsed: date,
    today: date,
    due_time: str | None = None,
    matched_text: str | None = None,
) -> DateParseResult:
    return DateParseResult(
        due_date=format_date(parsed),
        due_time=due_time,
        parsed_date=parsed,
        is_past=parsed < today,
        matched_text=matched_text,
    )


def parse_date_and_time(
    user_request: str,
    reference_dt: datetime | date | None = None,
) -> DateParseResult:
    """Extract and validate explicit, relative, ambiguous, or invalid dates and times."""
    if not user_request or not user_request.strip():
        return DateParseResult()

    request = user_request.strip()
    lower = request.lower()
    now = get_current_datetime(reference_dt)
    today = now.date()
    due_time = extract_due_time(request)

    # 1. Explicit ISO date: YYYY-MM-DD
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", request)
    if iso_match:
        y, m, d = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
        try:
            parsed = date(y, m, d)
            return _build_date_result(parsed, today, due_time, iso_match.group(0))
        except ValueError:
            return DateParseResult(
                due_time=due_time,
                is_invalid=True,
                error_message=f"'{iso_match.group(0)}' is not a valid calendar date.",
                matched_text=iso_match.group(0),
            )

    # 2. Numeric slash/dash dates: DD/MM/YYYY or MM/DD/YYYY
    slash_match = re.search(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b", request)
    if slash_match:
        first = int(slash_match.group(1))
        second = int(slash_match.group(2))
        year = int(slash_match.group(3))
        if year < 100:
            year += 2000

        if first > 12 and 1 <= second <= 12:
            try:
                parsed = date(year, second, first)
                return _build_date_result(parsed, today, due_time, slash_match.group(0))
            except ValueError:
                return DateParseResult(
                    due_time=due_time,
                    is_invalid=True,
                    error_message=f"'{slash_match.group(0)}' is not a valid calendar date.",
                    matched_text=slash_match.group(0),
                )
        elif second > 12 and 1 <= first <= 12:
            try:
                parsed = date(year, first, second)
                return _build_date_result(parsed, today, due_time, slash_match.group(0))
            except ValueError:
                return DateParseResult(
                    due_time=due_time,
                    is_invalid=True,
                    error_message=f"'{slash_match.group(0)}' is not a valid calendar date.",
                    matched_text=slash_match.group(0),
                )
        elif 1 <= first <= 12 and 1 <= second <= 12:
            if first == second:
                parsed = date(year, first, second)
                return _build_date_result(parsed, today, due_time, slash_match.group(0))
            opt_dmy = format_date(date(year, second, first))
            opt_mdy = format_date(date(year, first, second))
            return DateParseResult(
                due_time=due_time,
                is_ambiguous=True,
                ambiguity_message=(
                    f"The date '{slash_match.group(0)}' is ambiguous — did you mean "
                    f"{opt_dmy} (DD/MM/YYYY) or {opt_mdy} (MM/DD/YYYY)?"
                ),
                matched_text=slash_match.group(0),
            )
        else:
            return DateParseResult(
                due_time=due_time,
                is_invalid=True,
                error_message=f"'{slash_match.group(0)}' is not a valid calendar date.",
                matched_text=slash_match.group(0),
            )

    # 3. Day Month [Year], e.g. "15 December 2026", "5 October2026", "15 Dec 2026"
    dmy_match = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH_PATTERN})\s*,?\s*(\d{{4}})?\b",
        request,
        re.IGNORECASE,
    )
    if dmy_match:
        day = int(dmy_match.group(1))
        month = MONTH_ABBR[dmy_match.group(2).lower()]
        year_str = dmy_match.group(3)
        year = int(year_str) if year_str else today.year
        try:
            parsed = date(year, month, day)
        except ValueError:
            return DateParseResult(
                due_time=due_time,
                is_invalid=True,
                error_message=f"'{dmy_match.group(0)}' is not a valid calendar date.",
                matched_text=dmy_match.group(0),
            )
        if not year_str and parsed < today - timedelta(days=30):
            try:
                parsed = date(year + 1, month, day)
            except ValueError:
                pass
        return _build_date_result(parsed, today, due_time, dmy_match.group(0))

    # 4. Month Day [Year], e.g. "December 15, 2026", "Dec 15"
    mdy_match = re.search(
        rf"\b({MONTH_PATTERN})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{{4}}))?\b",
        request,
        re.IGNORECASE,
    )
    if mdy_match:
        month = MONTH_ABBR[mdy_match.group(1).lower()]
        day = int(mdy_match.group(2))
        year_str = mdy_match.group(3)
        year = int(year_str) if year_str else today.year
        try:
            parsed = date(year, month, day)
        except ValueError:
            return DateParseResult(
                due_time=due_time,
                is_invalid=True,
                error_message=f"'{mdy_match.group(0)}' is not a valid calendar date.",
                matched_text=mdy_match.group(0),
            )
        if not year_str and parsed < today - timedelta(days=30):
            try:
                parsed = date(year + 1, month, day)
            except ValueError:
                pass
        return _build_date_result(parsed, today, due_time, mdy_match.group(0))

    # 5. Relative past phrases
    if re.search(r"\byesterday\b", lower):
        return _build_date_result(today - timedelta(days=1), today, due_time, "yesterday")

    ago_match = re.search(
        r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+days?\s+ago\b",
        lower,
    )
    if ago_match:
        n = _word_or_int(ago_match.group(1))
        if n is not None:
            return _build_date_result(today - timedelta(days=n), today, due_time, ago_match.group(0))

    weeks_ago_match = re.search(
        r"\b(\d+|a|an|one|two|three|four|five|six)\s+weeks?\s+ago\b",
        lower,
    )
    if weeks_ago_match:
        n = _word_or_int(weeks_ago_match.group(1))
        if n is not None:
            return _build_date_result(today - timedelta(weeks=n), today, due_time, weeks_ago_match.group(0))

    for name, weekday in WEEKDAYS.items():
        if re.search(rf"\blast\s+{name}\b", lower):
            days_back = (today.weekday() - weekday) % 7
            days_back = days_back or 7
            return _build_date_result(
                today - timedelta(days=days_back),
                today,
                due_time,
                f"last {name}",
            )

    # 6. Relative future phrases
    if re.search(r"\bday after tomorrow\b", lower):
        return _build_date_result(today + timedelta(days=2), today, due_time, "day after tomorrow")

    if re.search(r"\btomorrow\b", lower):
        return _build_date_result(today + timedelta(days=1), today, due_time, "tomorrow")

    if re.search(r"\b(?:today|tonight|this evening|this afternoon|this morning)\b", lower):
        return _build_date_result(today, today, due_time, "today")

    if re.search(r"\bthis weekend\b", lower):
        # Saturday of this weekend (or today if already Saturday/Sunday)
        if today.weekday() in (5, 6):
            target = today
        else:
            target = today + timedelta(days=(5 - today.weekday()))
        return _build_date_result(target, today, due_time, "this weekend")

    if re.search(r"\b(?:by\s+the\s+)?end\s+of\s+(?:the\s+|this\s+)?month\b", lower):
        last_day = calendar.monthrange(today.year, today.month)[1]
        return _build_date_result(date(today.year, today.month, last_day), today, due_time, "end of this month")

    if re.search(r"\b(?:by\s+the\s+)?end\s+of\s+(?:the\s+|this\s+)?week\b", lower):
        days_to_sunday = (6 - today.weekday()) % 7
        return _build_date_result(today + timedelta(days=days_to_sunday), today, due_time, "end of this week")

    in_days_match = re.search(
        r"\bin\s+(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fourteen)\s+days?\b",
        lower,
    )
    if in_days_match:
        n = _word_or_int(in_days_match.group(1))
        if n is not None:
            return _build_date_result(today + timedelta(days=n), today, due_time, in_days_match.group(0))

    in_weeks_match = re.search(
        r"\bin\s+(\d+|a|an|one|two|three|four|five|six|seven|eight)\s+weeks?\b",
        lower,
    )
    if in_weeks_match:
        n = _word_or_int(in_weeks_match.group(1))
        if n is not None:
            return _build_date_result(today + timedelta(weeks=n), today, due_time, in_weeks_match.group(0))

    # Weekdays: "<weekday> next week" / "next week <weekday>" / "next <weekday>" / "<weekday>"
    for name, weekday in WEEKDAYS.items():
        if re.search(rf"\b(?:{name}\s+next\s+week|next\s+week\s+{name})\b", lower):
            days_to_next_monday = 7 - today.weekday()
            target = today + timedelta(days=days_to_next_monday + weekday)
            return _build_date_result(target, today, due_time, f"{name} next week")

        if re.search(rf"\bnext\s+{name}\b", lower):
            days_ahead = (weekday - today.weekday()) % 7
            days_ahead = days_ahead or 7
            return _build_date_result(today + timedelta(days=days_ahead), today, due_time, f"next {name}")

        if re.search(rf"\bthis\s+{name}\b", lower):
            days_ahead = (weekday - today.weekday()) % 7
            return _build_date_result(today + timedelta(days=days_ahead), today, due_time, f"this {name}")

        if re.search(rf"\b{name}\b", lower):
            days_ahead = (weekday - today.weekday()) % 7
            days_ahead = days_ahead or 7
            return _build_date_result(today + timedelta(days=days_ahead), today, due_time, name)

    if re.search(r"\bnext\s+week\b", lower):
        return _build_date_result(today + timedelta(days=7), today, due_time, "next week")

    if re.search(r"\bnext\s+month\b", lower):
        next_month = today.month + 1
        year = today.year + (1 if next_month > 12 else 0)
        next_month = 1 if next_month > 12 else next_month
        day = min(today.day, calendar.monthrange(year, next_month)[1])
        return _build_date_result(date(year, next_month, day), today, due_time, "next month")

    # 7. Ordinal day of month without explicit month: "by the 15th", "on the 20th"
    ordinal_match = re.search(
        r"\b(?:by|on|before|until|till|due\s+on|due\s+by)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b"
        r"|\bthe\s+(\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:task|item|one|thing|priority|option|choice))",
        lower,
    )
    if ordinal_match:
        raw_day = ordinal_match.group(1) or ordinal_match.group(2)
        day = int(raw_day)
        if not 1 <= day <= 31:
            return DateParseResult(
                due_time=due_time,
                is_invalid=True,
                error_message=f"Day '{raw_day}' is not a valid day of the month.",
                matched_text=ordinal_match.group(0),
            )
        year, month = today.year, today.month
        max_day = calendar.monthrange(year, month)[1]
        if day <= max_day and day >= today.day:
            target = date(year, month, day)
        else:
            # Move to the next month that has this day
            for _ in range(12):
                month += 1
                if month > 12:
                    month = 1
                    year += 1
                if day <= calendar.monthrange(year, month)[1]:
                    target = date(year, month, day)
                    break
            else:
                return DateParseResult(due_time=due_time, is_invalid=True, error_message="Invalid day of month.")
        return _build_date_result(target, today, due_time, ordinal_match.group(0))

    return DateParseResult(due_time=due_time)


def extract_due_date(
    user_request: str,
    reference_dt: datetime | date | None = None,
) -> str | None:
    """Extract a canonical due date string (e.g. '5 October 2026') or None."""
    result = parse_date_and_time(user_request, reference_dt=reference_dt)
    if result.is_ambiguous or result.is_invalid:
        return None
    return result.due_date
