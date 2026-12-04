from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from app.agents.controller import (
    approve_request,
    execute_approved_request,
    prepare_request,
    reject_request,
)

REF_DT = datetime(2026, 12, 4, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


class FakeTaskStore:
    """Session-isolated in-memory store for safe end-to-end workflow + HITL tests."""

    def __init__(self, initial=None):
        self.rows = list(initial or [])
        self.next_id = max((r["id"] for r in self.rows), default=0) + 1

    def get_memory(self, session_id):
        return [dict(r) for r in self.rows if r["session_id"] == session_id]

    def create(self, title, due_date=None, priority="Medium", session_id=None, due_time=None, category=None, notes=None, priority_source="user"):
        for r in self.rows:
            if (
                r["session_id"] == session_id
                and r["status"] == "Pending"
                and r["title"].strip().lower() == title.strip().lower()
                and r["due_date"] == due_date
            ):
                return False
        self.rows.append(
            {
                "id": self.next_id,
                "title": title,
                "due_date": due_date,
                "due_time": due_time,
                "priority": priority,
                "priority_source": priority_source,
                "category": category,
                "notes": notes,
                "status": "Pending",
                "session_id": session_id,
            }
        )
        self.next_id += 1
        return True

    def complete(self, task_id, session_id):
        for r in self.rows:
            if r["id"] == task_id and r["session_id"] == session_id:
                r["status"] = "Completed"
                return True
        return False

    def reopen(self, task_id, session_id):
        for r in self.rows:
            if r["id"] == task_id and r["session_id"] == session_id:
                r["status"] = "Pending"
                return True
        return False

    def update(self, task_id, session_id, **kwargs):
        for r in self.rows:
            if r["id"] == task_id and r["session_id"] == session_id:
                for k, v in kwargs.items():
                    if v is not None:
                        r[k] = v
                return True
        return False

    def delete(self, task_id, session_id):
        for idx, r in enumerate(self.rows):
            if r["id"] == task_id and r["session_id"] == session_id:
                self.rows.pop(idx)
                return True
        return False


@pytest.fixture
def fake_store():
    store = FakeTaskStore(
        [
            {
                "id": 1,
                "title": "assignment",
                "due_date": "4 December 2026",
                "priority": "Medium",
                "status": "Pending",
                "session_id": "user-1",
            },
            {
                "id": 2,
                "title": "interview preparation",
                "due_date": "10 December 2026",
                "priority": "Low",
                "status": "Pending",
                "session_id": "user-1",
            },
            {
                "id": 3,
                "title": "project report",
                "due_date": "2 December 2026",
                "priority": "High",
                "status": "Pending",
                "session_id": "user-1",
            },
            {
                "id": 4,
                "title": "buy groceries",
                "due_date": None,
                "priority": "Low",
                "status": "Pending",
                "session_id": "user-1",
            },
            {
                "id": 5,
                "title": "old completed task",
                "due_date": "1 December 2026",
                "priority": "Medium",
                "status": "Completed",
                "session_id": "user-1",
            },
            {
                "id": 6,
                "title": "secret other user task",
                "due_date": "5 December 2026",
                "priority": "High",
                "status": "Pending",
                "session_id": "user-2",
            },
        ]
    )
    with (
        patch("app.agents.workflow.get_memory", side_effect=store.get_memory),
        patch("app.agents.workflow.get_current_datetime", return_value=REF_DT),
        patch("app.agents.task_date_parser.get_current_datetime", return_value=REF_DT),
        patch("app.agents.router.has_openai_api_key", return_value=False),
        patch("app.agents.controller.create_task_tool", side_effect=store.create),
        patch("app.agents.controller.complete_task_tool", side_effect=store.complete),
        patch("app.agents.controller.reopen_task_tool", side_effect=store.reopen),
        patch("app.agents.controller.update_task_tool", side_effect=store.update),
        patch("app.agents.controller.delete_task_tool", side_effect=store.delete),
    ):
        yield store


def test_create_task_due_tomorrow_and_hitl_approval(fake_store):
    state = prepare_request("I have my project submission tomorrow.", session_id="user-1")
    assert state["intent"] == "create_task"
    assert state["approval_required"] is True
    assert state["approved"] is False
    assert state["proposed_changes"]["title"] == "project submission"
    assert state["proposed_changes"]["due_date"] == "5 December 2026"
    assert state["proposed_changes"]["priority"] == "High"
    assert state["proposed_changes"]["priority_source"] == "ai_suggested"

    # Unapproved action must never execute!
    with pytest.raises(ValueError, match="not been approved"):
        execute_approved_request(state)
    assert len(fake_store.get_memory("user-1")) == 5

    # Approve and execute once
    approved = approve_request(state)
    executed = execute_approved_request(approved)
    assert executed.current_step == "Task executed"
    assert any(t["title"] == "project submission" for t in fake_store.get_memory("user-1"))

    # Executing a second time must fail (no duplicate execution!)
    with pytest.raises(ValueError, match="not been approved"):
        execute_approved_request(executed)


def test_create_task_due_next_monday(fake_store):
    state = prepare_request("My interview is next Monday, remind me to prepare.", session_id="user-1")
    assert state["intent"] == "create_task"
    assert state["proposed_changes"]["due_date"] == "7 December 2026"
    assert state["proposed_changes"]["title"] == "prepare for interview"


def test_create_urgent_task(fake_store):
    state = prepare_request("I need to submit my internship application urgently.", session_id="user-1")
    assert state["intent"] == "create_task"
    assert state["proposed_changes"]["priority"] == "High"
    assert state["proposed_changes"]["priority_source"] == "user"


def test_create_task_without_deadline(fake_store):
    state = prepare_request("Remind me to call the dentist.", session_id="user-1")
    assert state["intent"] == "create_task"
    assert state["proposed_changes"]["due_date"] is None
    assert state["proposed_changes"]["priority"] == "Medium"


def test_create_task_with_past_date_marks_overdue(fake_store):
    state = prepare_request("I forgot to submit my report yesterday.", session_id="user-1")
    assert state["intent"] == "create_task"
    assert state["proposed_changes"]["due_date"] == "3 December 2026"
    assert state["proposed_changes"]["is_past_due"] is True
    assert "Overdue" in state["response"]


def test_reject_approval_leaves_database_unchanged(fake_store):
    before = len(fake_store.get_memory("user-1"))
    state = prepare_request("Remind me to renew passport tomorrow.", session_id="user-1")
    rejected = reject_request(state)
    assert rejected.approved is False
    assert rejected.approval_required is False
    assert rejected.current_step == "Action rejected"
    with pytest.raises(ValueError):
        execute_approved_request(rejected)
    assert len(fake_store.get_memory("user-1")) == before


def test_change_existing_task_priority(fake_store):
    state = prepare_request("Make my interview preparation task high priority.", session_id="user-1")
    assert state["intent"] == "update_task"
    assert state["selected_task_id"] == 2
    assert state["proposed_changes"]["priority"] == "High"

    executed = execute_approved_request(approve_request(state))
    assert "updated" in executed.response.lower()
    updated = next(t for t in fake_store.get_memory("user-1") if t["id"] == 2)
    assert updated["priority"] == "High"


def test_move_deadline_to_next_friday(fake_store):
    state = prepare_request("Please move my assignment deadline to next Friday.", session_id="user-1")
    assert state["intent"] == "update_task"
    assert state["selected_task_id"] == 1
    assert state["proposed_changes"]["due_date"] == "11 December 2026"


def test_complete_specifically_named_task(fake_store):
    state = prepare_request("I have completed my project report.", session_id="user-1")
    assert state["intent"] == "complete_task"
    assert state["selected_task_id"] == 3
    executed = execute_approved_request(approve_request(state))
    assert "completed" in executed.response.lower()
    done = next(t for t in fake_store.get_memory("user-1") if t["id"] == 3)
    assert done["status"] == "Completed"


def test_complete_ambiguous_task_asks_clarification(fake_store):
    fake_store.create("project report draft", due_date="6 December 2026", session_id="user-1")
    state = prepare_request("Complete my project report task.", session_id="user-1")
    assert state["clarification_required"] is True
    assert state["approval_required"] is False
    assert state["selected_task_id"] is None
    assert len(state["candidate_tasks"]) >= 2


def test_filtering_overdue_pending_this_week_and_prioritization(fake_store):
    overdue = prepare_request("Show me everything overdue.", session_id="user-1")
    assert overdue["intent"] == "view_overdue_tasks"
    assert "project report" in overdue["response"]
    assert "assignment" not in overdue["response"]

    pending = prepare_request("Show my pending tasks.", session_id="user-1")
    assert "old completed task" not in pending["response"]
    assert "secret other user task" not in pending["response"]

    this_week = prepare_request("What are the things I need to finish this week?", session_id="user-1")
    assert this_week["intent"] == "filter_tasks"
    assert "assignment" in this_week["response"]
    assert "interview preparation" not in this_week["response"]

    no_deadline = prepare_request("Show tasks without deadlines.", session_id="user-1")
    assert "buy groceries" in no_deadline["response"]
    assert "assignment" not in no_deadline["response"]

    advice = prepare_request("I have too much work. Help me decide what to do first.", session_id="user-1")
    assert advice["intent"] == "prioritize_advice"
    assert "project report" in advice["response"]


def test_invalid_ambiguous_dates_and_missing_title(fake_store):
    bad_date = prepare_request("Create a task to submit form by 31/02/2026", session_id="user-1")
    assert bad_date["clarification_required"] is True
    assert bad_date["approval_required"] is False

    amb_date = prepare_request("Create a task to submit form by 03/04/2026", session_id="user-1")
    assert amb_date["clarification_required"] is True
    assert amb_date["approval_required"] is False

    missing = prepare_request("Create a task", session_id="user-1")
    assert missing["clarification_required"] is True
    assert missing["approval_required"] is False


def test_conversational_followup_updates_and_completes_last_task(fake_store):
    state = prepare_request(
        "Actually, make it high priority.",
        session_id="user-1",
        last_task_id=4,
        last_task_title="buy groceries",
    )
    assert state["intent"] == "update_task"
    assert state["selected_task_id"] == 4
    assert state["proposed_changes"]["priority"] == "High"

    done_state = prepare_request(
        "I completed that one.",
        session_id="user-1",
        last_task_id=4,
        last_task_title="buy groceries",
    )
    assert done_state["intent"] == "complete_task"
    assert done_state["selected_task_id"] == 4


def test_session_isolation_prevents_accessing_other_users_tasks(fake_store):
    state = prepare_request("Complete secret other user task", session_id="user-1")
    assert state["selected_task_id"] is None
    assert state["approval_required"] is False
    assert state["clarification_required"] is True
