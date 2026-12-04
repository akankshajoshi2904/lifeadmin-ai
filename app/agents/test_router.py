import unittest
from unittest.mock import patch

from app.agents.router import (
    StructuredNLUOutput,
    VALID_INTENTS,
    analyze_user_request,
    detect_intent,
    detect_intent_with_rules,
)


class TestRouter(unittest.TestCase):
    def test_valid_intents_include_core_and_extended(self):
        expected = {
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
        self.assertTrue(expected.issubset(VALID_INTENTS))

    def test_natural_creation_intents(self):
        cases = [
            "I have my project submission tomorrow.",
            "I need to finish my assignment before Friday.",
            "My interview is next Monday, remind me to prepare.",
            "I have to pay my electricity bill by the 15th.",
            "I need to submit my internship application urgently.",
            "I have a meeting with my professor next Wednesday at 11 AM.",
            "My exam is in two weeks, I should start preparing.",
            "I forgot to submit my report yesterday.",
            "Remind me to call the dentist.",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(detect_intent_with_rules(text), "create_task")

    def test_update_and_complete_intents(self):
        self.assertEqual(
            detect_intent_with_rules("Please move my assignment deadline to next Friday."),
            "update_task",
        )
        self.assertEqual(
            detect_intent_with_rules("Make my interview preparation task high priority."),
            "update_task",
        )
        self.assertEqual(
            detect_intent_with_rules("Actually, make it high priority."),
            "update_task",
        )
        self.assertEqual(
            detect_intent_with_rules("Change the deadline to Friday."),
            "update_task",
        )
        self.assertEqual(
            detect_intent_with_rules("I have completed my project report."),
            "complete_task",
        )
        self.assertEqual(
            detect_intent_with_rules("I completed that one."),
            "complete_task",
        )
        self.assertEqual(
            detect_intent_with_rules("Reopen my report task."),
            "reopen_task",
        )
        self.assertEqual(
            detect_intent_with_rules("Delete my gym task."),
            "delete_task",
        )

    def test_query_and_prioritization_intents(self):
        self.assertEqual(
            detect_intent_with_rules("What are the things I need to finish this week?"),
            "filter_tasks",
        )
        self.assertEqual(
            detect_intent_with_rules("Show me everything overdue."),
            "view_overdue_tasks",
        )
        self.assertEqual(
            detect_intent_with_rules("Show completed tasks."),
            "view_completed_tasks",
        )
        self.assertEqual(
            detect_intent_with_rules("Show my pending tasks."),
            "view_pending_tasks",
        )
        self.assertEqual(
            detect_intent_with_rules("Show me the remaining tasks."),
            "view_pending_tasks",
        )
        self.assertEqual(
            detect_intent_with_rules("Which tasks are most urgent?"),
            "prioritize_advice",
        )
        self.assertEqual(
            detect_intent_with_rules("I have too much work. Help me decide what to do first."),
            "prioritize_advice",
        )
        self.assertEqual(
            detect_intent_with_rules("Show my three most urgent tasks."),
            "prioritize_advice",
        )

    @patch("app.agents.router.has_openai_api_key", return_value=True)
    @patch("app.agents.router.ask_ai_structured")
    def test_llm_fallback_for_ambiguous_phrase(self, mock_structured, _mock_key):
        mock_structured.return_value = StructuredNLUOutput(
            intent="prioritize_advice",
        )
        intent = detect_intent("Feeling overwhelmed with everything right now")
        self.assertEqual(intent, "prioritize_advice")
        mock_structured.assert_called_once()

    @patch("app.agents.router.has_openai_api_key", return_value=True)
    @patch("app.agents.router.ask_ai_structured", side_effect=RuntimeError("timeout"))
    def test_detect_intent_survives_api_failure(self, _mock_structured, _mock_key):
        intent = detect_intent("Feeling overwhelmed with everything right now")
        self.assertEqual(intent, "review_tasks")

    @patch("app.agents.router.has_openai_api_key", return_value=True)
    @patch("app.agents.router.ask_ai_structured")
    def test_analyze_user_request_validates_llm_date_deterministically(self, mock_structured, _mock_key):
        mock_structured.return_value = StructuredNLUOutput(
            intent="create_task",
            title="Submit visa form",
            due_date_text="03/04/2026",
        )
        result = analyze_user_request("Handle visa form around 03/04/2026")
        self.assertTrue(result["date_is_ambiguous"])
        self.assertIsNone(result["due_date"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
