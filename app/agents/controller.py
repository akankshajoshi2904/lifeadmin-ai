from dataclasses import fields
import uuid

from app.agents.approval import approve_action, reject_action
from app.agents.state import AgentState
from app.tools.task_tools import (
    clear_task_due_date_tool,
    complete_task_tool,
    create_task_tool,
    delete_task_tool,
    reopen_task_tool,
    update_task_tool,
)

_STATE_FIELD_NAMES = {f.name for f in fields(AgentState)}


def _coerce_state(state) -> AgentState:
    if isinstance(state, AgentState):
        return state
    if isinstance(state, dict):
        filtered = {k: v for k, v in state.items() if k in _STATE_FIELD_NAMES}
        return AgentState(**filtered)
    raise TypeError("Invalid agent state object.")


def prepare_request(
    user_request: str,
    session_id: str | None = None,
    chosen_task_id: int | None = None,
    conversation_history: list | None = None,
    last_task_id: int | None = None,
    last_task_title: str | None = None,
):
    """Prepare a request with a valid session, optional chosen task, and context."""
    if session_id is None:
        session_id = f"test-{uuid.uuid4()}"

    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("A valid session ID is required.")

    state = AgentState(
        user_request=user_request,
        session_id=session_id,
        chosen_task_id=chosen_task_id,
        conversation_history=list(conversation_history or []),
        last_task_id=last_task_id,
        last_task_title=last_task_title,
        approved=False,
    )

    from app.agents.workflow import lifeadmin_agent

    return lifeadmin_agent.invoke(state)


def approve_request(state):
    """Approve only an action prepared for approval."""
    agent_state = _coerce_state(state)

    if not agent_state.approval_required:
        raise ValueError("There is no pending action to approve.")

    if agent_state.clarification_required:
        raise ValueError("Please clarify the request before approving it.")

    if agent_state.intent in {
        "complete_task",
        "reopen_task",
        "update_task",
        "delete_task",
    } and agent_state.selected_task_id is None:
        raise ValueError("No specific task was selected for this action.")

    return approve_action(agent_state)


def reject_request(state):
    """Reject the prepared action without modifying a task."""
    agent_state = _coerce_state(state)
    return reject_action(agent_state)


def execute_approved_request(state):
    """Execute exactly the action and task that received approval."""
    agent_state = _coerce_state(state)

    if not agent_state.approved or not agent_state.approval_required:
        raise ValueError("The action has not been approved.")

    if agent_state.clarification_required:
        raise ValueError("The request still requires clarification.")

    session_id = agent_state.session_id
    task_id = agent_state.selected_task_id
    changes = agent_state.proposed_changes or {}
    intent = agent_state.intent

    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("The session ID is missing.")

    if intent == "create_task":
        title = changes.get("title")
        if not title:
            raise ValueError("The task title is missing.")

        created = create_task_tool(
            title=title,
            due_date=changes.get("due_date"),
            priority=changes.get("priority", "Medium"),
            session_id=session_id,
            due_time=changes.get("due_time"),
            category=changes.get("category"),
            notes=changes.get("notes"),
            priority_source=changes.get("priority_source", "user"),
        )

        agent_state.last_task_title = title
        agent_state.response = (
            f"Task created successfully: {title}."
            if created
            else f"This task already exists: {title}."
        )

    elif intent == "complete_task":
        if task_id is None:
            raise ValueError("The task ID is missing.")

        if not complete_task_tool(task_id, session_id):
            raise ValueError("The task could not be completed.")

        agent_state.last_task_id = task_id
        agent_state.last_task_title = agent_state.selected_task.get("title")
        agent_state.response = "Task completed successfully."

    elif intent == "reopen_task":
        if task_id is None:
            raise ValueError("The task ID is missing.")

        if not reopen_task_tool(task_id, session_id):
            raise ValueError("The task could not be reopened.")

        agent_state.last_task_id = task_id
        agent_state.last_task_title = agent_state.selected_task.get("title")
        agent_state.response = "Task reopened successfully."

    elif intent == "update_task":
        if task_id is None:
            raise ValueError("The task ID is missing.")

        if not changes:
            raise ValueError("No task changes were provided.")

        if changes.get("clear_due_date"):
            other_fields = any(
                changes.get(k) is not None
                for k in ("title", "priority", "status", "due_time", "category", "notes")
            )
            updated = True
            if other_fields:
                updated = update_task_tool(
                    task_id=task_id,
                    session_id=session_id,
                    title=changes.get("title"),
                    priority=changes.get("priority"),
                    status=changes.get("status"),
                    due_time=changes.get("due_time"),
                    category=changes.get("category"),
                    notes=changes.get("notes"),
                    priority_source=changes.get("priority_source"),
                )
            if updated:
                updated = clear_task_due_date_tool(task_id, session_id)
        else:
            updated = update_task_tool(
                task_id=task_id,
                session_id=session_id,
                title=changes.get("title"),
                due_date=changes.get("due_date"),
                priority=changes.get("priority"),
                status=changes.get("status"),
                due_time=changes.get("due_time"),
                category=changes.get("category"),
                notes=changes.get("notes"),
                priority_source=changes.get("priority_source"),
            )

        if not updated:
            raise ValueError(
                "The task could not be updated. It may no longer exist."
            )

        agent_state.last_task_id = task_id
        agent_state.last_task_title = changes.get("title") or agent_state.selected_task.get("title")
        agent_state.response = "Task updated successfully."

    elif intent == "delete_task":
        if task_id is None:
            raise ValueError("The task ID is missing.")

        if not delete_task_tool(task_id, session_id):
            raise ValueError("The task could not be deleted.")

        if agent_state.last_task_id == task_id:
            agent_state.last_task_id = None
            agent_state.last_task_title = None
        agent_state.response = "Task deleted successfully."

    else:
        raise ValueError(f"Unsupported approved action: {intent}")

    # Clear approval flags immediately after execution so the same state cannot execute twice.
    agent_state.approval_required = False
    agent_state.approved = False
    agent_state.current_step = "Task executed"

    return agent_state
