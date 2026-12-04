import re
from datetime import date, timedelta
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agents.memory import get_memory
from app.agents.router import analyze_user_request, detect_intent
from app.agents.state import AgentState
from app.agents.task_date_parser import get_current_datetime, parse_date_and_time, parse_stored_date
from app.agents.task_parser import (
    extract_requested_priority,
    extract_task_title,
    infer_category,
    suggest_priority,
)

ACTION_INTENTS = {
    "create_task",
    "complete_task",
    "reopen_task",
    "update_task",
    "delete_task",
}

READ_INTENTS = {
    "review_tasks",
    "upcoming_tasks",
    "view_all_tasks",
    "view_pending_tasks",
    "view_completed_tasks",
    "view_overdue_tasks",
    "filter_tasks",
    "prioritize_advice",
    "task_summary",
}

PRIORITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}
MAX_STEPS = 20


def detect_intent_node(state: AgentState):
    state.step_count += 1
    if state.step_count > MAX_STEPS:
        state.error_message = "Workflow step limit exceeded."
        state.current_step = "Stopped safely"
        return state

    state.intent = detect_intent(state.user_request)
    state.current_step = "Intent detected"
    return state


def get_tasks_node(state: AgentState):
    state.step_count += 1
    try:
        state.tasks = get_memory(state.session_id)
        state.current_step = "Tasks retrieved"
    except Exception as exc:
        state.tasks = []
        state.error_message = f"Could not load tasks from the database: {exc}"
        state.clarification_required = False
        state.approval_required = False
        state.response = (
            "I couldn't retrieve your tasks because the database is currently unavailable. "
            "No changes were made. Please try again shortly."
        )
        state.current_step = "Database error"
    return state


def _compute_urgency(status: str, days_left: int | None) -> str:
    if status != "Pending":
        return "Completed"
    if days_left is None:
        return "No deadline"
    if days_left < 0:
        return "Overdue"
    if days_left == 0:
        return "Due Today"
    if days_left <= 7:
        return "Due Soon"
    if days_left <= 30:
        return "Upcoming"
    return "Later"


def _urgency_rank(task: dict) -> tuple:
    status_rank = 0 if task.get("status") == "Pending" else 1
    days_left = task.get("days_left")
    overdue_rank = 0 if (days_left is not None and days_left < 0) else 1
    today_rank = 0 if days_left == 0 else 1
    prio_rank = PRIORITY_ORDER.get(task.get("priority", "Medium"), 1)
    has_deadline_rank = 0 if days_left is not None else 1
    effective_days = days_left if days_left is not None else 999999
    return (
        status_rank,
        overdue_rank,
        today_rank,
        has_deadline_rank,
        effective_days,
        prio_rank,
        task.get("id", 0),
    )


def prioritize_tasks_node(state: AgentState):
    """Annotate tasks with days_left and urgency, and sort deterministically."""
    state.step_count += 1
    if state.error_message:
        return state

    today = get_current_datetime().date()
    prioritized = []

    for original_task in state.tasks:
        task = dict(original_task)
        due_date = task.get("due_date")
        due = parse_stored_date(due_date)
        days_left = (due - today).days if due is not None else None

        task["days_left"] = days_left
        task["parsed_due_date"] = due
        task["urgency"] = _compute_urgency(task.get("status", "Pending"), days_left)
        prioritized.append(task)

    prioritized.sort(key=_urgency_rank)

    state.tasks = prioritized
    state.current_step = "Tasks prioritized"
    return state


def _extract_target_title(state: AgentState) -> str:
    """Extract the target task phrase from update/complete/reopen/delete requests."""
    parsed_target = (state.parsed_task or {}).get("target_task_query") or ""
    if parsed_target:
        return parsed_target.strip().strip("\"' ")

    request = state.user_request.strip()

    named = re.search(
        r"\b(?:task|assignment|reminder)\s+"
        r"(?:named|called)\s+(.+?)[.!]?$",
        request,
        re.IGNORECASE,
    )
    if named:
        return named.group(1).strip().strip("\"' ")

    patterns = [
        # "Make my interview preparation task high priority"
        r"^(?:please\s+)?(?:actually,?\s*)?(?:make|set|mark)\s+"
        r"(?:my\s+|the\s+)?(.+?)\s+(?:task\s+|reminder\s+|assignment\s+)?"
        r"(?:to\s+|as\s+)?(?:low|medium|high)\s+priority[.!]?$",

        # "Change the priority of X to high"
        r"^(?:please\s+)?(?:change|set|update|edit|modify)\s+"
        r"(?:the\s+)?priority\s+(?:of|for)\s+(.+?)\s+"
        r"(?:to|as|is)\s+(?:low|medium|high)"
        r"(?:\s+priority)?[.!]?$",

        # "Change X priority to high"
        r"^(?:please\s+)?(?:change|set|update|edit|modify)\s+"
        r"(.+?)\s+priority\s+(?:to|as|is)\s+"
        r"(?:low|medium|high)(?:\s+priority)?[.!]?$",

        # "Move/change my assignment deadline to next Friday"
        r"^(?:please\s+)?(?:move|push|shift|postpone|reschedule|change|set|update|edit|modify)\s+"
        r"(?:the\s+)?(?:deadline|due date)\s+(?:of|for)\s+"
        r"(.+?)\s+(?:to|as|for)\s+.+?[.!]?$",

        r"^(?:please\s+)?(?:move|push|shift|postpone|reschedule|change|set|update|edit|modify)\s+"
        r"(?:my\s+|the\s+)?(.+?)\s+(?:deadline|due date)\s+(?:to|as|for)\s+.+?[.!]?$",

        r"^(?:please\s+)?(?:reschedule|move)\s+(?:my\s+|the\s+)?(.+?)\s+(?:to|for)\s+.+?[.!]?$",

        r"^(?:please\s+)?rename\s+(.+?)\s+to\s+.+[.!]?$",
        r"^(?:please\s+)?change\s+(?:the\s+)?title\s+of\s+(.+?)\s+to\s+.+[.!]?$",

        # Completion phrases: "I have completed my project report"
        r"^(?:i have|i've|i just|i already)\s+(?:finished|completed|done)\s+(?:my\s+|the\s+)?(.+?)[.!]?$",

        r"^(?:please\s+)?(?:complete|finish|reopen|delete|remove|erase|discard)"
        r"\s+(?:my\s+|the\s+)?(.+?)[.!]?$",

        r"^(?:please\s+)?mark\s+(?:my\s+|the\s+)?(.+?)\s+as\s+"
        r"(?:completed|complete|done|finished|pending|incomplete|not done)[.!]?$",
    ]

    for pattern in patterns:
        match = re.match(pattern, request, re.IGNORECASE)
        if match:
            candidate = match.group(1).strip().strip("\"' ")
            # Clean trailing generic nouns like "task"
            candidate = re.sub(r"\s+\b(?:task|assignment|reminder)\b$", "", candidate, flags=re.IGNORECASE).strip()
            return candidate

    return extract_task_title(request)


def _extract_update_changes(state: AgentState) -> tuple[dict, str | None]:
    """Extract requested update fields and return (changes, clarification_or_error)."""
    request = state.user_request.strip()
    changes: dict[str, Any] = {}

    priority = extract_requested_priority(request)
    if priority:
        changes["priority"] = priority
        changes["priority_source"] = "user"

    date_info = parse_date_and_time(request)
    if date_info.is_ambiguous:
        return {}, date_info.ambiguity_message
    if date_info.is_invalid:
        return {}, date_info.error_message

    if date_info.due_date:
        changes["due_date"] = date_info.due_date
    if date_info.due_time:
        changes["due_time"] = date_info.due_time

    if re.search(r"\b(?:clear|remove|delete)\s+(?:the\s+)?(?:deadline|due date)\b", request, re.IGNORECASE):
        changes["clear_due_date"] = True

    rename_patterns = [
        r"^(?:please\s+)?rename\s+.+?\s+to\s+(.+?)[.!]?$",
        r"^(?:please\s+)?change\s+(?:the\s+)?title\s+of\s+.+?\s+to\s+(.+?)[.!]?$",
    ]
    for pattern in rename_patterns:
        match = re.match(pattern, request, re.IGNORECASE)
        if match:
            changes["title"] = match.group(1).strip().strip("\"' ")
            break

    return changes, None


def _normalize_title(title: str) -> str:
    """Normalize titles for case-insensitive matching."""
    title = str(title or "").casefold()
    title = re.sub(r"[^a-z0-9\s]", " ", title)
    return re.sub(r"\s+", " ", title).strip()


def _eligible_tasks(state: AgentState) -> list:
    """Return tasks eligible for the requested action."""
    if state.intent == "complete_task":
        return [t for t in state.tasks if t.get("status") == "Pending"]

    if state.intent == "reopen_task":
        return [t for t in state.tasks if t.get("status") == "Completed"]

    if state.intent == "update_task":
        pending = [t for t in state.tasks if t.get("status") == "Pending"]
        return pending if pending else list(state.tasks)

    return list(state.tasks)


def _find_requested_task(state: AgentState):
    """Find one unambiguous match or return candidates for clarification."""
    eligible = _eligible_tasks(state)
    raw_target = _extract_target_title(state).strip()
    target = _normalize_title(raw_target)

    generic_words = {
        "my", "the", "a", "an", "task", "tasks",
        "reminder", "reminders", "todo", "todos",
        "please",
    }
    pronoun_words = {"it", "that", "this", "one", "that one", "this one"}

    # Handle conversational follow-ups referencing the previous task.
    uses_pronoun = (
        target in pronoun_words
        or (state.parsed_task or {}).get("uses_context_reference", False)
    )
    if state.last_task_id is not None and (not target or uses_pronoun):
        for task in eligible:
            if int(task.get("id", -1)) == int(state.last_task_id):
                return task, []

    if not raw_target or target in pronoun_words:
        return None, eligible[:5]

    target_words = {word for word in target.split() if word not in generic_words}
    if not target_words:
        return None, eligible[:5]

    normalized_titles = {
        id(task): _normalize_title(task.get("title", ""))
        for task in eligible
    }

    explicit_name = bool(
        re.search(
            r"\b(?:named|called)\b|[\"'][^\"']+[\"']",
            state.user_request or "",
            re.IGNORECASE,
        )
    )

    exact_matches = [
        task for task in eligible
        if normalized_titles[id(task)] == target
    ]
    word_matches = [
        task for task in eligible
        if target_words.issubset(set(normalized_titles[id(task)].split()))
    ]

    if len(exact_matches) == 1 and (explicit_name or len(word_matches) <= 1):
        return exact_matches[0], []
    if len(exact_matches) > 1:
        return None, exact_matches

    if len(word_matches) == 1:
        return word_matches[0], []
    if len(word_matches) > 1:
        return None, word_matches

    partial_matches = [
        task for task in eligible
        if (
            target in normalized_titles[id(task)]
            or normalized_titles[id(task)] in target
            or target_words.intersection(set(normalized_titles[id(task)].split()))
        )
    ]

    # Never select an arbitrary single partial match if it's only a weak single-word overlap?
    # Wait: if partial_matches has candidates, return them for clarification unless exact/word match succeeded!
    return None, partial_matches


def _select_chosen_task(state: AgentState):
    """Validate the user's numbered selection against current session tasks."""
    eligible = _eligible_tasks(state)

    for task in eligible:
        try:
            matches_id = int(task.get("id")) == int(state.chosen_task_id)
        except (TypeError, ValueError):
            matches_id = False

        if matches_id:
            return task

    return None


def plan_next_action_node(state: AgentState):
    state.step_count += 1
    if state.error_message:
        return state

    state.plan = []
    state.selected_task_id = None
    state.selected_task = {}
    state.proposed_changes = {}
    state.candidate_tasks = []
    state.clarification_required = False
    state.approval_required = False
    state.approved = False

    last_task = (
        {"id": state.last_task_id, "title": state.last_task_title}
        if state.last_task_id is not None
        else None
    )

    nlu = analyze_user_request(
        state.user_request,
        tasks=state.tasks,
        conversation_history=state.conversation_history,
        last_task=last_task,
    )
    state.parsed_task = nlu
    state.filter_criteria = nlu.get("filter_criteria") or {}
    state.nlu_source = nlu.get("nlu_source", "rules")

    # Allow enriched NLU intent when rules fell back or LLM clarified a conversational turn.
    if nlu.get("intent") and (state.intent == "review_tasks" or nlu["intent"] != "review_tasks"):
        state.intent = nlu["intent"]

    if nlu.get("is_ambiguous") and nlu.get("clarification_question"):
        state.clarification_required = True
        state.current_step = "Clarification required"
        state.response = nlu["clarification_question"]
        return state

    if state.intent == "clarification":
        state.clarification_required = True
        state.current_step = "Clarification required"
        state.response = (
            nlu.get("clarification_question")
            or "Could you clarify what you'd like me to do with your tasks?"
        )
        return state

    if state.intent == "create_task":
        if nlu.get("date_is_ambiguous"):
            state.clarification_required = True
            state.current_step = "Clarification required"
            state.response = nlu["date_ambiguity_message"]
            return state

        if nlu.get("date_is_invalid"):
            state.clarification_required = True
            state.current_step = "Clarification required"
            state.response = nlu["date_error_message"]
            return state

        title = (nlu.get("title") or extract_task_title(state.user_request)).strip()
        if not title:
            state.clarification_required = True
            state.current_step = "Clarification required"
            state.response = "What task would you like me to create?"
            return state

        due_date = nlu.get("due_date")
        due_time = nlu.get("due_time")
        explicit_priority = nlu.get("explicit_priority")
        priority, priority_source, priority_reason = suggest_priority(
            title=title,
            due_date=due_date,
            user_request=state.user_request,
            explicit_priority=explicit_priority,
        )
        category = nlu.get("category") or infer_category(f"{title} {state.user_request}")
        notes = nlu.get("notes")
        is_past_due = bool(nlu.get("is_past_due"))

        state.proposed_changes = {
            "title": title,
            "due_date": due_date,
            "due_time": due_time,
            "priority": priority,
            "priority_source": priority_source,
            "priority_reason": priority_reason,
            "category": category,
            "notes": notes,
            "is_past_due": is_past_due,
        }

        if priority_source == "user":
            prio_label = f"Priority: {priority} (User-selected)"
        elif priority_source == "ai_suggested":
            prio_label = f"Priority: {priority} (AI-suggested — {priority_reason})"
        else:
            prio_label = f"Priority: {priority} (Default)"

        state.plan = [f"Create task: {title}", prio_label]

        if due_date:
            due_label = f"Due date: {due_date}"
            if due_time:
                due_label += f" at {due_time}"
            if is_past_due:
                due_label += " (Overdue — past date)"
            state.plan.append(due_label)
        elif due_time:
            state.plan.append(f"Due time: {due_time}")

        if category:
            state.plan.append(f"Category: {category}")
        if notes:
            state.plan.append(f"Notes: {notes}")

        state.current_step = "Plan created"
        return state

    if state.intent in {
        "complete_task",
        "reopen_task",
        "update_task",
        "delete_task",
    }:
        if state.chosen_task_id is not None:
            selected = _select_chosen_task(state)
            suggestions = []
            if selected is None:
                state.clarification_required = True
                state.current_step = "Clarification required"
                state.response = (
                    "That selection is no longer available or is not "
                    "eligible for this action. Please choose from the "
                    "current task options. No changes were made."
                )
                return state
        else:
            selected, suggestions = _find_requested_task(state)

        if selected is None:
            state.clarification_required = True
            state.current_step = "Clarification required"
            state.candidate_tasks = [dict(task) for task in suggestions[:5]]

            if state.candidate_tasks:
                choices = "\n".join(
                    f"{index}. {task.get('title', 'Untitled task')} "
                    f"(ID {task.get('id')}, "
                    f"{task.get('status', 'Unknown')}, "
                    f"Due: {task.get('due_date') or 'Not set'})"
                    for index, task in enumerate(state.candidate_tasks, start=1)
                )
                state.response = (
                    "I couldn't identify one exact task. "
                    "Reply with the number of the task you mean:\n"
                    + choices
                )
            else:
                state.response = (
                    "I couldn't find a matching task. Please describe "
                    "the task using its title from My Tasks. "
                    "No changes were made."
                )
            return state

        state.selected_task_id = int(selected["id"])
        state.selected_task = dict(selected)

        if state.intent == "complete_task":
            state.plan = [f"Complete: {selected['title']}"]

        elif state.intent == "reopen_task":
            state.plan = [f"Reopen: {selected['title']}"]

        elif state.intent == "delete_task":
            state.plan = [
                f"Delete: {selected['title']}",
                "This action permanently removes the task.",
            ]

        elif state.intent == "update_task":
            changes, date_issue = _extract_update_changes(state)
            if date_issue:
                state.clarification_required = True
                state.current_step = "Clarification required"
                state.response = date_issue
                state.selected_task_id = None
                state.selected_task = {}
                return state

            if not changes:
                state.clarification_required = True
                state.current_step = "Clarification required"
                state.response = (
                    f"What would you like to change about "
                    f"'{selected['title']}'? You can change its title, "
                    "deadline, or priority."
                )
                state.selected_task_id = None
                state.selected_task = {}
                return state

            state.proposed_changes = changes
            state.plan = [f"Update: {selected['title']}"]

            for field, new_value in changes.items():
                if field == "priority_source":
                    continue
                old_value = selected.get(field)
                if old_value is None or old_value == "":
                    old_value = "Not set"
                state.plan.append(
                    f"{field.replace('_', ' ').title()}: {old_value} -> {new_value}"
                )

        state.current_step = "Plan created"
        return state

    state.current_step = "Plan created"
    return state


def prepare_execution_node(state: AgentState):
    """Prepare mutations for approval; never execute them here."""
    state.step_count += 1
    if state.error_message:
        state.approval_required = False
        return state

    if state.clarification_required:
        state.approval_required = False
        return state

    if state.intent in READ_INTENTS:
        state.approval_required = False
        state.current_step = "Information ready"
        return state

    if state.intent in ACTION_INTENTS:
        if state.intent != "create_task" and state.selected_task_id is None:
            state.approval_required = False
            state.current_step = "No action available"
            return state

        state.approval_required = True
        state.approved = False
        state.current_step = "Waiting for approval"

        if state.intent == "create_task":
            extra = ""
            if state.proposed_changes.get("is_past_due"):
                extra = " Note: this date is in the past, so the task will be marked Overdue."
            state.response = (
                "Please review the proposed task. Nothing will be saved until you approve it."
                + extra
            )
        else:
            state.response = (
                "Please review the selected task and proposed action. "
                "Nothing will change until you approve it."
            )
        return state

    state.approval_required = False
    state.current_step = "Information ready"
    return state


def execute_task_node(state: AgentState):
    """Preparation never executes a database mutation."""
    state.step_count += 1
    if state.error_message:
        return state

    if state.intent in ACTION_INTENTS and state.approval_required:
        state.current_step = "Waiting for approval"
    else:
        state.current_step = "Information only"
    return state


def _apply_filters(tasks: list[dict], intent: str, criteria: dict, today: date) -> list[dict]:
    """Filter tasks deterministically from database fields."""
    filtered = list(tasks)

    if intent == "view_completed_tasks" or criteria.get("status") == "Completed":
        filtered = [t for t in filtered if t.get("status") == "Completed"]
    elif intent == "view_all_tasks" or criteria.get("status") == "All":
        pass
    elif intent == "view_overdue_tasks":
        filtered = [t for t in filtered if t.get("status") == "Pending" and t.get("urgency") == "Overdue"]
    elif intent == "upcoming_tasks":
        filtered = [
            t for t in filtered
            if t.get("status") == "Pending"
            and t.get("urgency") in {"Overdue", "Due Today", "Due Soon", "Upcoming"}
        ]
    else:
        filtered = [t for t in filtered if t.get("status") == "Pending"]

    if criteria.get("priority"):
        filtered = [t for t in filtered if t.get("priority") == criteria["priority"]]

    due_scope = criteria.get("due_scope")
    if due_scope == "overdue":
        filtered = [t for t in filtered if t.get("urgency") == "Overdue"]
    elif due_scope == "no_deadline":
        filtered = [t for t in filtered if not t.get("due_date")]
    elif due_scope == "today":
        filtered = [t for t in filtered if t.get("days_left") == 0]
    elif due_scope == "tomorrow":
        filtered = [t for t in filtered if t.get("days_left") == 1]
    elif due_scope == "this_week":
        days_to_sunday = (6 - today.weekday()) % 7
        end_of_week = today + timedelta(days=days_to_sunday)
        filtered = [
            t for t in filtered
            if t.get("parsed_due_date") is not None and t["parsed_due_date"] <= end_of_week
        ]
    elif due_scope == "next_week":
        days_to_next_monday = 7 - today.weekday()
        start_next = today + timedelta(days=days_to_next_monday)
        end_next = start_next + timedelta(days=6)
        filtered = [
            t for t in filtered
            if t.get("parsed_due_date") is not None and start_next <= t["parsed_due_date"] <= end_next
        ]
    elif due_scope == "this_month":
        filtered = [
            t for t in filtered
            if t.get("parsed_due_date") is not None
            and t["parsed_due_date"].year == today.year
            and t["parsed_due_date"].month == today.month
        ]

    due_month = criteria.get("due_month")
    if due_month:
        filtered = [
            t for t in filtered
            if t.get("parsed_due_date") is not None and t["parsed_due_date"].month == due_month
        ]

    limit = criteria.get("limit")
    if isinstance(limit, int) and limit > 0:
        filtered = filtered[:limit]

    return filtered


def _format_task_line(task: dict) -> str:
    due_str = task.get("due_date") or "Not set"
    if task.get("due_time"):
        due_str = f"{due_str} at {task['due_time']}"
    urgency = task.get("urgency", "Unknown")
    prio = task.get("priority") or "Medium"
    status = task.get("status") or "Pending"
    cat = f" | Category: {task['category']}" if task.get("category") else ""
    return f"- {task['title']} | Due: {due_str} ({urgency}) | Priority: {prio} | Status: {status}{cat}"


def summarize_tasks_node(state: AgentState):
    state.step_count += 1
    if state.error_message or state.clarification_required or state.intent in ACTION_INTENTS:
        return state

    today = get_current_datetime().date()
    criteria = state.filter_criteria or {}
    pending = [t for t in state.tasks if t.get("status") == "Pending"]
    completed = [t for t in state.tasks if t.get("status") == "Completed"]
    matching = _apply_filters(state.tasks, state.intent, criteria, today)

    if state.intent == "prioritize_advice":
        if not matching:
            state.response = "You have no pending tasks to prioritize right now."
        else:
            top = matching[0]
            reasons = []
            if top.get("urgency") == "Overdue":
                reasons.append("it is already overdue")
            elif top.get("urgency") == "Due Today":
                reasons.append("it is due today")
            elif top.get("days_left") is not None and top["days_left"] <= 3:
                reasons.append(f"its deadline is in {top['days_left']} day(s)")
            if top.get("priority") == "High":
                reasons.append("it is High priority")
            reason_text = " and ".join(reasons) if reasons else "it ranks highest by deadline and priority"

            lines = [_format_task_line(t) for t in matching]
            state.response = (
                f"Start with **{top['title']}** because {reason_text}.\n\n"
                "Recommended priority order:\n" + "\n".join(lines)
            )

    elif state.intent == "view_overdue_tasks":
        if not matching:
            state.response = "You have no overdue tasks."
        else:
            lines = [_format_task_line(t) for t in matching]
            state.response = f"You have {len(matching)} overdue task(s):\n\n" + "\n".join(lines)

    elif state.intent == "view_completed_tasks":
        if not matching:
            state.response = "You have no completed tasks yet."
        else:
            lines = [_format_task_line(t) for t in matching]
            state.response = f"You have {len(matching)} completed task(s):\n\n" + "\n".join(lines)

    elif state.intent == "view_all_tasks":
        if not matching:
            state.response = "You have no tasks saved yet."
        else:
            lines = [_format_task_line(t) for t in matching]
            state.response = (
                f"You have {len(matching)} total task(s) "
                f"({len(pending)} pending, {len(completed)} completed):\n\n"
                + "\n".join(lines)
            )

    elif state.intent == "upcoming_tasks":
        if not matching:
            state.response = "You have no upcoming tasks."
        else:
            lines = [
                f"- {t['title']} — Due: {t.get('due_date') or 'Not set'} ({t.get('urgency', 'Unknown')})"
                for t in matching
            ]
            state.response = "Here are your upcoming tasks:\n" + "\n".join(lines)

    elif state.intent == "filter_tasks":
        if not matching:
            state.response = "No tasks match that filter."
        else:
            lines = [_format_task_line(t) for t in matching]
            state.response = f"Found {len(matching)} matching task(s):\n\n" + "\n".join(lines)

    else:
        # review_tasks / task_summary / view_pending_tasks
        if not pending:
            if completed and state.intent == "task_summary":
                state.response = f"All caught up! You have 0 pending tasks and {len(completed)} completed task(s)."
            else:
                state.response = "You have no pending tasks."
        else:
            high_priority = sum(t.get("priority") == "High" for t in pending)
            overdue_count = sum(t.get("urgency") == "Overdue" for t in pending)
            due_soon = sum(t.get("urgency") in {"Overdue", "Due Today", "Due Soon"} for t in pending)
            lines = [_format_task_line(t) for t in matching]
            state.response = (
                f"You have {len(pending)} pending task(s) "
                f"({high_priority} high-priority, {overdue_count} overdue, {due_soon} due soon or overdue).\n\n"
                + "\n".join(lines)
            )

    state.current_step = "Tasks summarized"
    return state


def route_by_intent(state: AgentState):
    if state.error_message:
        return "summarize_tasks"
    return "get_tasks"


graph = StateGraph(AgentState)

graph.add_node("detect_intent", detect_intent_node)
graph.add_node("get_tasks", get_tasks_node)
graph.add_node("prioritize_tasks", prioritize_tasks_node)
graph.add_node("plan_next_action", plan_next_action_node)
graph.add_node("prepare_execution", prepare_execution_node)
graph.add_node("execute_task", execute_task_node)
graph.add_node("summarize_tasks", summarize_tasks_node)

graph.add_edge(START, "detect_intent")
graph.add_conditional_edges(
    "detect_intent",
    route_by_intent,
    {"get_tasks": "get_tasks", "summarize_tasks": "summarize_tasks"},
)
graph.add_edge("get_tasks", "prioritize_tasks")
graph.add_edge("prioritize_tasks", "plan_next_action")
graph.add_edge("plan_next_action", "prepare_execution")
graph.add_edge("prepare_execution", "execute_task")
graph.add_edge("execute_task", "summarize_tasks")
graph.add_edge("summarize_tasks", END)

lifeadmin_agent = graph.compile()
