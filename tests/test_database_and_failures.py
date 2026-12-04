from unittest.mock import MagicMock, patch

import psycopg2
import pytest

from app import ai_client
from app.agents.controller import approve_request, execute_approved_request, prepare_request
from app.task_manager import (
    DatabaseConnectionError,
    add_task,
    get_tasks,
    update_task_details,
)


def _make_mock_conn(fetchall_value=None, fetchone_value=None, rowcount=1):
    conn = MagicMock()
    cursor = MagicMock()
    cursor.fetchall.return_value = fetchall_value if fetchall_value is not None else []
    cursor.fetchone.return_value = fetchone_value
    cursor.rowcount = rowcount
    conn.cursor.return_value.__enter__.return_value = cursor
    return conn, cursor


def test_get_tasks_sorts_dates_chronologically():
    rows = [
        (1, "Later Dec", "10 December 2026", "High", "Pending", None, None, None, "user"),
        (2, "Early Dec", "2 December 2026", "High", "Pending", None, None, None, "user"),
        (3, "No date", None, "High", "Pending", None, None, None, "user"),
        (4, "Done task", "1 December 2026", "High", "Completed", None, None, None, "user"),
    ]
    conn, _ = _make_mock_conn(fetchall_value=rows)
    with patch("app.task_manager.database_connection") as mock_db:
        mock_db.return_value.__enter__.return_value = conn
        result = get_tasks("user-1")

    assert [r[1] for r in result] == ["Early Dec", "Later Dec", "No date", "Done task"]


def test_add_task_validates_inputs_and_prevents_duplicates():
    with pytest.raises(ValueError):
        add_task("", session_id="user-1")
    with pytest.raises(ValueError):
        add_task("Task", priority="Critical", session_id="user-1")
    with pytest.raises(ValueError):
        add_task("Task", due_date="31/02/2026", session_id="user-1")
    with pytest.raises(ValueError):
        add_task("Task", session_id="  ")

    conn, _ = _make_mock_conn(fetchone_value=(99,))
    with patch("app.task_manager.database_connection") as mock_db:
        mock_db.return_value.__enter__.return_value = conn
        assert add_task("Existing", due_date="5 December 2026", session_id="user-1") is False


def test_database_connection_failure_handled_safely_in_workflow():
    with patch(
        "app.agents.workflow.get_memory",
        side_effect=DatabaseConnectionError("DB unreachable"),
    ):
        state = prepare_request("Show my tasks", session_id="user-1")
        assert state["approval_required"] is False
        assert "unavailable" in state["response"].lower()
        assert state["error_message"]


def test_database_failure_during_execution_does_not_mark_executed():
    with patch("app.agents.workflow.get_memory", return_value=[]):
        state = prepare_request("Remind me to submit report tomorrow", session_id="user-1")
    approved = approve_request(state)
    with patch(
        "app.agents.controller.create_task_tool",
        side_effect=DatabaseConnectionError("DB write failed"),
    ):
        with pytest.raises(DatabaseConnectionError):
            execute_approved_request(approved)


def test_update_task_details_rejects_empty_update():
    with pytest.raises(ValueError, match="No changes"):
        update_task_details(1, "user-1")


def test_psycopg2_error_wrapped_cleanly():
    with patch("app.task_manager.get_database_url", return_value="postgresql://test"), patch(
        "app.task_manager.psycopg2.connect",
        side_effect=psycopg2.OperationalError("connection refused"),
    ):
        with pytest.raises(DatabaseConnectionError):
            get_tasks("user-1")


def test_openai_api_failures_handled_cleanly(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(ai_client, "client", None)
    with patch("app.ai_client.get_openai_api_key", return_value=None):
        with pytest.raises(ai_client.OpenAIUnavailableError):
            ai_client.ask_ai("hello")

    mock_client = MagicMock()
    mock_client.responses.create.side_effect = TimeoutError("timed out")
    monkeypatch.setattr(ai_client, "client", mock_client)
    with pytest.raises(ai_client.OpenAIRequestError):
        ai_client.ask_ai("hello")
