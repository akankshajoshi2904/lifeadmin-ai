import re
from typing import Literal

from pydantic import BaseModel, Field

from app.ai_client import (
    OpenAIRequestError,
    OpenAIUnavailableError,
    ask_ai_structured,
    has_openai_api_key,
)
from app.agents.task_date_parser import parse_date_and_time
from app.agents.task_parser import (
    extract_filter_criteria,
    extract_requested_priority,
    extract_task_title,
    infer_category,
)

VALID_INTENTS = {
    "create_task",
    "complete_task",
    "reopen_task",
    "update_task",
    "delete_task",
    "upcoming_tasks",
    "review_tasks",
    "view_all_tasks",
    "view_pending_tasks",
    "view_completed_tasks",
    "view_overdue_tasks",
    "filter_tasks",
    "prioritize_advice",
    "task_summary",
    "clarification",
}

IntentLiteral = Literal[
    "create_task",
    "complete_task",
    "reopen_task",
    "update_task",
    "delete_task",
    "upcoming_tasks",
    "review_tasks",
    "view_all_tasks",
    "view_pending_tasks",
    "view_completed_tasks",
    "view_overdue_tasks",
    "filter_tasks",
    "prioritize_advice",
    "task_summary",
    "clarification",
]


class StructuredNLUOutput(BaseModel):
    intent: IntentLiteral = "review_tasks"
    title: str | None = Field(default=None, description="Clean actionable title for create_task or rename.")
    target_task_query: str | None = Field(default=None, description="Name/keywords of the existing task to update, complete, reopen, or delete.")
    due_date_text: str | None = Field(default=None, description="Exact date phrase from the user's message, without guessing.")
    due_time: str | None = Field(default=None, description="Explicit time if mentioned, e.g. '11:00 AM'.")
    explicit_priority: Literal["Low", "Medium", "High"] | None = Field(
        default=None,
        description="Only set if the user explicitly specified priority or urgency (e.g. urgent, high priority).",
    )
    category: str | None = Field(default=None, description="Short category such as Academic, Career, Finance & Bills, Meetings, Health, Personal.")
    notes: str | None = Field(default=None, description="Relevant extra context mentioned by the user.")
    filter_status: Literal["All", "Pending", "Completed"] | None = None
    filter_priority: Literal["Low", "Medium", "High"] | None = None
    filter_due_scope: Literal["today", "tomorrow", "this_week", "next_week", "this_month", "overdue", "no_deadline"] | None = None
    filter_due_month: str | None = None
    filter_limit: int | None = None
    uses_context_reference: bool = Field(default=False, description="True if user refers to 'it', 'that', 'that one', etc.")
    is_ambiguous: bool = False
    clarification_question: str | None = None


def _is_question(request: str) -> bool:
    """Return True if the request is phrased as an information-seeking question."""
    return bool(
        re.match(
            r"^(?:what|which|who|when|where|how|show|list|tell|display|give|view|see|check|are|do|should|can|could)\b",
            request,
        )
        or request.endswith("?")
    )


def detect_intent_with_rules(user_request: str) -> str:
    """Classify task-management intents deterministically from natural language."""
    request = re.sub(r"\s+", " ", (user_request or "").strip().lower())

    if not request:
        return "review_tasks"

    # 1. Explicit creation requests take top priority.
    explicit_creation_patterns = [
        r"\bcreate\b.{0,40}\btask\b",
        r"\badd\b.{0,40}\btask\b",
        r"\bnew task\b",
        r"\bmake a task\b",
        r"\bmake a reminder\b",
        r"\bset a reminder\b",
        r"\bschedule a task\b",
        r"\bremind me to\b",
        r"\bremind me about\b",
        r"\bdon't forget to\b",
        r"\bdo not forget to\b",
        r"\bremember to\b",
        r"\badd\b.+\bto my (?:to-do|todo) list\b",
        r"\bput\b.+\bto my (?:to-do|todo) list\b",
        r"^(?:please|can you|could you)\s+(?:add|create|make|schedule|remember)\b",
    ]
    if any(re.search(pattern, request) for pattern in explicit_creation_patterns):
        return "create_task"

    # 2. Delete an existing task.
    if (
        re.search(r"\b(?:delete|remove|erase|discard)\b", request)
        and re.search(r"\b(?:task|reminder|todo|to-do|assignment|report|meeting|it|that|this|one|duplicate)\b", request)
    ) or re.search(
        r"\b(?:i don't need|i do not need|no longer need)\b.+\b(?:task|reminder|it|that)\b",
        request,
    ) or re.match(r"^(?:please\s+)?(?:delete|remove|erase)\s+\S+", request):
        return "delete_task"

    # 3. Reopen a completed task.
    if re.search(r"\b(?:reopen|uncomplete|undo completion)\b", request) or re.search(
        r"\b(?:mark|set)\b.+\b(?:as\s+)?(?:pending|not done|incomplete)\b",
        request,
    ):
        return "reopen_task"

    # 4. Complete or finish an existing task (skip if phrased as future obligation like "I need to finish...").
    is_future_obligation = bool(
        re.search(r"\b(?:i need to|i have to|i must|i should|i want to)\b", request)
    )
    completion_patterns = [
        r"\b(?:mark|set)\b.+\b(?:as\s+)?(?:completed|complete|done|finished)\b",
        r"\b(?:complete|finish|check off)\b.+\b(?:task|assignment|reminder|todo|to-do|report|one)\b",
        r"\b(?:task|assignment|report)\b.+\b(?:is done|is finished|is complete)\b",
        r"\b(?:i have|i've|i just|i already)\s+(?:finished|completed|done)\b",
        r"^(?:please\s+)?(?:complete|finish)\s+\S+",
        r"\bcompleted\s+(?:that|this|it|that one|the task)\b",
    ]
    if not is_future_obligation and any(re.search(pattern, request) for pattern in completion_patterns):
        return "complete_task"

    # 5. Update an existing task (deadline, priority, title, reschedule).
    update_patterns = [
        r"\b(?:update|edit|modify|rename|reschedule)\b",
        r"\bchange\b.+\b(?:priority|deadline|due date|date|title|time)\b",
        r"\b(?:raise|lower|increase|decrease)\b.+\bpriority\b",
        r"\b(?:move|push|shift|postpone|bring forward)\b.+\b(?:deadline|due date|task|meeting|assignment|date)\b",
        r"\b(?:set|make|mark)\b.+\b(?:low|medium|high)\s+priority\b",
        r"\b(?:set|make|change)\b.+\bpriority\s+(?:to|as)\s+(?:low|medium|high)\b",
        r"\b(?:make|set|change)\s+(?:it|that|this|that one)\b.+\b(?:priority|deadline|due date|low|medium|high)\b",
        r"\b(?:actually|instead),?\s*(?:make|set|change|move)\b",
    ]
    if any(re.search(pattern, request) for pattern in update_patterns):
        return "update_task"

    # 6. Prioritization & advice queries ("Which tasks are most urgent?", "Help me decide what to do first").
    prioritize_patterns = [
        r"\bmost\s+urgent\b",
        r"\bmost\s+important\b",
        r"\bwhat\s+should\s+i\s+do\s+first\b",
        r"\bhelp\s+me\s+decide\b",
        r"\bdecide\s+what\s+to\s+do\b",
        r"\bprioritiz\w*\b",
        r"\bwhat\s+to\s+focus\s+on\b",
        r"\btoo\s+much\s+work\b",
        r"\btop\s+(?:\d+|one|two|three|four|five)\s+(?:most\s+)?(?:urgent|important|tasks)\b",
    ]
    if any(re.search(pattern, request) for pattern in prioritize_patterns):
        return "prioritize_advice"

    # 7. Overdue tasks query.
    if re.search(r"\b(?:show|list|what|view|see|everything|tasks|any)\b.*\b(?:overdue|past due|missed)\b", request) or request.strip() in {"overdue", "overdue tasks"}:
        return "view_overdue_tasks"

    # 8. Completed tasks query.
    if re.search(r"\b(?:show|list|what|view|see)\b.*\bcompleted\b", request) and not re.search(r"\bpending\b", request):
        return "view_completed_tasks"

    # 9. Pending / remaining tasks query.
    if re.search(r"\b(?:show|list|what|view|see)\b.*\b(?:pending|remaining)\b", request):
        return "view_pending_tasks"

    # 10. All tasks query.
    if re.search(r"\b(?:show|list|view|see)\s+(?:me\s+)?all\s+(?:my\s+)?tasks\b", request):
        return "view_all_tasks"

    # 11. Summary query.
    if re.search(r"\b(?:summary|summarize|overview|status report)\b", request):
        return "task_summary"

    # 12. Filtered task queries ("What is due tomorrow?", "What are the things I need to finish this week?", "Show high-priority tasks").
    filter_criteria = extract_filter_criteria(user_request)
    if _is_question(request) and (
        filter_criteria
        or re.search(r"\b(?:tasks?|things?|deadlines?|due|to-do|todo|finish|work)\b", request)
    ):
        if any(p in request for p in ("upcoming", "coming up", "due soon", "next")):
            return "upcoming_tasks"
        if filter_criteria:
            return "filter_tasks"
        return "review_tasks"

    if any(
        phrase in request
        for phrase in (
            "upcoming tasks",
            "what is due",
            "what's due",
            "what is coming up",
            "what's coming up",
            "due soon",
            "tasks due",
            "deadlines coming up",
            "what do i need to do next",
        )
    ):
        return "upcoming_tasks"

    if filter_criteria and re.search(r"\b(?:show|list|find|get|display|filter)\b", request):
        return "filter_tasks"

    if any(
        phrase in request
        for phrase in (
            "show my tasks",
            "list my tasks",
            "review my tasks",
            "review tasks",
            "what are my tasks",
            "what tasks do i have",
            "how many tasks",
            "show tasks",
            "list tasks",
            "my to-do list",
            "my todo list",
        )
    ):
        return "review_tasks"

    # 13. Natural-language task creation (statements, commitments, forgotten/overdue items).
    if not _is_question(request):
        if re.search(r"\b(?:i need to|i have to|i must|i should|i want to|i forgot to|forgot to)\b", request):
            return "create_task"

        if re.search(r"\b(?:i have|there is|there's)\s+(?:a|an|my)?\s*\S+", request) and (
            parse_date_and_time(user_request).due_date is not None
            or parse_date_and_time(user_request).due_time is not None
            or re.search(r"\b(?:submission|meeting|interview|exam|appointment|bill|report|assignment|deadline|application|project)\b", request)
        ):
            return "create_task"

        has_deadline = (
            parse_date_and_time(user_request).due_date is not None
            or parse_date_and_time(user_request).is_ambiguous
            or parse_date_and_time(user_request).is_invalid
            or re.search(
                r"\b(?:by|before|on|tomorrow|tonight|today|yesterday|"
                r"next week|next month|this weekend|this evening)\b",
                request,
            )
        )
        action_verbs = {
            "pay", "submit", "finish", "complete", "attend",
            "buy", "send", "prepare", "visit", "go", "call",
            "email", "study", "renew", "book", "upload",
            "register", "apply", "meet", "do", "file", "prepare",
        }
        words = set(re.findall(r"[a-z']+", request))
        if has_deadline and action_verbs.intersection(words):
            return "create_task"

    return "review_tasks"


def detect_intent(user_request: str) -> str:
    """Classify a user request using rules, with structured AI fallback for ambiguous inputs."""
    if not user_request or not user_request.strip():
        return "review_tasks"

    rule_intent = detect_intent_with_rules(user_request)
    if rule_intent != "review_tasks":
        return rule_intent

    if not has_openai_api_key():
        return rule_intent

    try:
        parsed = ask_ai_structured(
            prompt=f"User request: {user_request}",
            text_format=StructuredNLUOutput,
            instructions=(
                "Classify the user's personal task-management request into one intent. "
                "Never classify information-seeking questions as create_task. "
                "Use view_overdue_tasks, view_pending_tasks, view_completed_tasks, view_all_tasks, "
                "filter_tasks, prioritize_advice, task_summary, upcoming_tasks, or review_tasks for read queries. "
                "Use clarification if the request is genuinely unclear."
            ),
        )
        if parsed.intent in VALID_INTENTS:
            return parsed.intent
    except Exception:
        pass

    return rule_intent


def analyze_user_request(
    user_request: str,
    *,
    tasks: list[dict] | None = None,
    conversation_history: list[dict] | None = None,
    last_task: dict | None = None,
    reference_dt=None,
    allow_llm: bool = True,
) -> dict:
    """
    Hybrid NLU analyzer returning normalized intent, extracted fields,
    filter criteria, and deterministic date/time validation results.
    """
    text = (user_request or "").strip()
    rule_intent = detect_intent_with_rules(text)
    date_info = parse_date_and_time(text, reference_dt=reference_dt)
    explicit_priority = extract_requested_priority(text)
    filter_criteria = extract_filter_criteria(text)
    title = extract_task_title(text) if rule_intent == "create_task" else ""
    category = infer_category(text)

    result = {
        "intent": rule_intent,
        "title": title,
        "target_task_query": "",
        "due_date": date_info.due_date,
        "due_time": date_info.due_time,
        "is_past_due": date_info.is_past,
        "date_is_ambiguous": date_info.is_ambiguous,
        "date_ambiguity_message": date_info.ambiguity_message,
        "date_is_invalid": date_info.is_invalid,
        "date_error_message": date_info.error_message,
        "explicit_priority": explicit_priority,
        "category": category,
        "notes": None,
        "filter_criteria": filter_criteria,
        "uses_context_reference": bool(
            re.search(r"\b(?:it|that|that one|this one|the task)\b", text.lower())
        ),
        "is_ambiguous": False,
        "clarification_question": None,
        "nlu_source": "rules",
        "llm_error": None,
    }

    # Decide if OpenAI structured NLU can enrich/resolve conversational nuance.
    needs_llm = (
        allow_llm
        and has_openai_api_key()
        and (
            rule_intent == "review_tasks"
            or (rule_intent == "create_task" and (not title or len(title.split()) > 8))
            or (result["uses_context_reference"] and last_task is not None)
        )
    )

    if needs_llm:
        task_summary_lines = [
            f"- ID {t.get('id')}: {t.get('title')} (status={t.get('status')}, priority={t.get('priority')}, due={t.get('due_date')})"
            for t in (tasks or [])[:20]
        ]
        history_lines = [
            f"{m.get('role', 'user')}: {m.get('content', '')}"
            for m in (conversation_history or [])[-6:]
        ]
        context_block = (
            f"Last referenced task: {last_task}\n" if last_task else ""
        )
        prompt = (
            f"Current tasks:\n{chr(10).join(task_summary_lines) or 'None'}\n\n"
            f"Recent conversation:\n{chr(10).join(history_lines) or 'None'}\n"
            f"{context_block}\n"
            f"User message: {text}"
        )

        try:
            parsed = ask_ai_structured(
                prompt=prompt,
                text_format=StructuredNLUOutput,
                instructions=(
                    "You are the NLU engine for LifeAdmin AI, a personal task assistant. "
                    "Understand natural conversational English accurately. "
                    "Never invent deadlines or task details not implied by the user. "
                    "Only set explicit_priority if the user explicitly stated urgency/priority. "
                    "If the user asks a question about tasks, choose a view/filter/prioritize/summary intent, NOT create_task. "
                    "Return structured fields cleanly."
                ),
            )
            result["nlu_source"] = "llm"

            # Keep strong deterministic action intents if LLM returned generic review_tasks.
            if rule_intent == "review_tasks" or parsed.intent != "review_tasks":
                if parsed.intent in VALID_INTENTS:
                    result["intent"] = parsed.intent

            if parsed.title and result["intent"] in {"create_task", "update_task"}:
                result["title"] = parsed.title.strip()
            if parsed.target_task_query:
                result["target_task_query"] = parsed.target_task_query.strip()
            if parsed.explicit_priority and not result["explicit_priority"]:
                result["explicit_priority"] = parsed.explicit_priority
            if parsed.category and not result["category"]:
                result["category"] = parsed.category
            if parsed.notes:
                result["notes"] = parsed.notes.strip()
            if parsed.uses_context_reference:
                result["uses_context_reference"] = True
            if parsed.is_ambiguous and parsed.clarification_question:
                result["is_ambiguous"] = True
                result["clarification_question"] = parsed.clarification_question

            # Deterministically validate any date_text extracted by the LLM.
            if parsed.due_date_text and not result["due_date"] and not result["date_is_ambiguous"] and not result["date_is_invalid"]:
                llm_date_info = parse_date_and_time(parsed.due_date_text, reference_dt=reference_dt)
                if llm_date_info.due_date:
                    result["due_date"] = llm_date_info.due_date
                    result["is_past_due"] = llm_date_info.is_past
                if llm_date_info.is_ambiguous:
                    result["date_is_ambiguous"] = True
                    result["date_ambiguity_message"] = llm_date_info.ambiguity_message
                if llm_date_info.is_invalid:
                    result["date_is_invalid"] = True
                    result["date_error_message"] = llm_date_info.error_message

            if parsed.due_time and not result["due_time"]:
                result["due_time"] = parsed.due_time

            # Merge LLM filter hints when deterministic filter didn't set them.
            fc = dict(result["filter_criteria"])
            if parsed.filter_status and "status" not in fc:
                fc["status"] = parsed.filter_status
            if parsed.filter_priority and "priority" not in fc:
                fc["priority"] = parsed.filter_priority
            if parsed.filter_due_scope and "due_scope" not in fc:
                fc["due_scope"] = parsed.filter_due_scope
            if parsed.filter_due_month and "due_month" not in fc:
                from app.agents.task_date_parser import MONTH_ABBR

                m_num = MONTH_ABBR.get(parsed.filter_due_month.lower())
                if m_num:
                    fc["due_month"] = m_num
            if parsed.filter_limit and "limit" not in fc:
                fc["limit"] = parsed.filter_limit
            result["filter_criteria"] = fc

        except (OpenAIUnavailableError, OpenAIRequestError) as exc:
            result["llm_error"] = str(exc)

    return result
