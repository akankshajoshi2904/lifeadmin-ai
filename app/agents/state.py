from dataclasses import dataclass, field


@dataclass
class AgentState:
    user_request: str = ""
    session_id: str = ""
    intent: str = ""
    tasks: list = field(default_factory=list)
    current_step: str = ""
    plan: list = field(default_factory=list)

    # Exact task selected for the requested action.
    selected_task_id: int | None = None
    selected_task: dict = field(default_factory=dict)

    # Tasks offered to the user when clarification is required.
    candidate_tasks: list = field(default_factory=list)

    # The user's numbered selection, linked to the original request.
    chosen_task_id: int | None = None

    # Only the fields the user wants to change or create.
    proposed_changes: dict = field(default_factory=dict)

    # Rich NLU extraction & filtering metadata.
    parsed_task: dict = field(default_factory=dict)
    filter_criteria: dict = field(default_factory=dict)
    nlu_source: str = "rules"

    # Conversational context for follow-ups.
    conversation_history: list = field(default_factory=list)
    last_task_id: int | None = None
    last_task_title: str | None = None

    # Approval workflow.
    approval_required: bool = False
    approved: bool = False

    # Used when clarification is needed.
    clarification_required: bool = False

    # Guardrails & error reporting.
    step_count: int = 0
    error_message: str | None = None

    response: str = ""
