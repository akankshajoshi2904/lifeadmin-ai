from datetime import datetime
from zoneinfo import ZoneInfo

from app.agents.task_date_parser import (
    extract_due_date,
    extract_due_time,
    parse_date_and_time,
)
from app.agents.task_parser import (
    extract_filter_criteria,
    extract_requested_priority,
    extract_task_title,
    infer_category,
    suggest_priority,
)

# Fixed reference: Friday, 4 December 2026, 10:00 IST
REF_DT = datetime(2026, 12, 4, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_relative_dates_from_reference_date():
    assert extract_due_date("Submit report today", reference_dt=REF_DT) == "4 December 2026"
    assert extract_due_date("I have my project submission tomorrow.", reference_dt=REF_DT) == "5 December 2026"
    assert extract_due_date("Meeting day after tomorrow", reference_dt=REF_DT) == "6 December 2026"
    assert extract_due_date("Call tonight", reference_dt=REF_DT) == "4 December 2026"
    assert extract_due_date("Review this evening", reference_dt=REF_DT) == "4 December 2026"
    assert extract_due_date("Clean desk this weekend", reference_dt=REF_DT) == "5 December 2026"
    assert extract_due_date("Plan next week", reference_dt=REF_DT) == "11 December 2026"
    assert extract_due_date("My interview is next Monday, remind me to prepare.", reference_dt=REF_DT) == "7 December 2026"
    assert extract_due_date("Submit in three days", reference_dt=REF_DT) == "7 December 2026"
    assert extract_due_date("My exam is in two weeks, I should start preparing.", reference_dt=REF_DT) == "18 December 2026"
    assert extract_due_date("Pay rent by the end of this month", reference_dt=REF_DT) == "31 December 2026"
    assert extract_due_date("I have to pay my electricity bill by the 15th.", reference_dt=REF_DT) == "15 December 2026"
    assert extract_due_date("Submit by 15 December 2026", reference_dt=REF_DT) == "15 December 2026"
    assert extract_due_date("Submit by 15/12/2026", reference_dt=REF_DT) == "15 December 2026"


def test_past_date_yesterday_marked_as_past():
    res = parse_date_and_time("I forgot to submit my report yesterday.", reference_dt=REF_DT)
    assert res.due_date == "3 December 2026"
    assert res.is_past is True
    assert not res.is_ambiguous
    assert not res.is_invalid


def test_ambiguous_slash_date_flagged():
    res = parse_date_and_time("Submit form on 03/04/2026", reference_dt=REF_DT)
    assert res.due_date is None
    assert res.is_ambiguous is True
    assert "3 April 2026" in res.ambiguity_message
    assert "4 March 2026" in res.ambiguity_message


def test_invalid_dates_flagged():
    for bad in ("Submit on 31/02/2026", "Submit on 31 February 2026", "Submit on 2026-02-30"):
        res = parse_date_and_time(bad, reference_dt=REF_DT)
        assert res.due_date is None
        assert res.is_invalid is True
        assert res.error_message


def test_time_extraction():
    assert extract_due_time("Meeting with professor next Wednesday at 11 AM") == "11:00 AM"
    assert extract_due_time("Call at 17:30") == "5:30 PM"
    assert extract_due_time("Finish this evening") == "6:00 PM"
    assert extract_due_time("Pay tonight") == "8:00 PM"


def test_natural_title_and_category_extraction():
    assert extract_task_title("I have my project submission tomorrow.") == "project submission"
    assert extract_task_title("I need to finish my assignment before Friday.") == "finish my assignment"
    assert extract_task_title("My interview is next Monday, remind me to prepare.") == "prepare for interview"
    assert extract_task_title("I have to pay my electricity bill by the 15th.") == "pay my electricity bill"
    assert extract_task_title("I need to submit my internship application urgently.") == "submit my internship application"
    assert extract_task_title("I have a meeting with my professor next Wednesday at 11 AM.") == "meeting with my professor"
    assert extract_task_title("My exam is in two weeks, I should start preparing.") == "prepare for exam"
    assert extract_task_title("I forgot to submit my report yesterday.") == "submit my report"

    assert infer_category("pay my electricity bill") == "Finance & Bills"
    assert infer_category("meeting with my professor") == "Academic"
    assert infer_category("submit my internship application") == "Career"


def test_priority_suggestion_never_overwrites_explicit_priority():
    assert extract_requested_priority("I need to submit my internship application urgently.") == "High"

    # Explicit Low priority even if due tomorrow -> user wins!
    prio, source, _ = suggest_priority(
        "Read brochure",
        due_date="5 December 2026",
        explicit_priority="Low",
        reference_dt=REF_DT,
    )
    assert prio == "Low"
    assert source == "user"

    # No explicit priority + due tomorrow -> AI-suggested High
    prio2, source2, reason2 = suggest_priority(
        "Project submission",
        due_date="5 December 2026",
        explicit_priority=None,
        reference_dt=REF_DT,
    )
    assert prio2 == "High"
    assert source2 == "ai_suggested"
    assert "tomorrow" in reason2.lower()


def test_filter_criteria_extraction():
    assert extract_filter_criteria("What is due tomorrow?")["due_scope"] == "tomorrow"
    assert extract_filter_criteria("What are the things I need to finish this week?")["due_scope"] == "this_week"
    assert extract_filter_criteria("Show high-priority tasks.")["priority"] == "High"
    assert extract_filter_criteria("Show tasks without deadlines.")["due_scope"] == "no_deadline"
    assert extract_filter_criteria("Show tasks due in December.")["due_month"] == 12
    top3 = extract_filter_criteria("Show my three most urgent tasks.")
    assert top3["limit"] == 3
    assert top3["sort_by"] == "urgency"
