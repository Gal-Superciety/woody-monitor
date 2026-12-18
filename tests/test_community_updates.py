"""Focused offline tests for opt-in community messages."""
import os
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.community_updates import build_brief, enabled, is_target, register, welcome_text


class FakeChat:
    id = -100123
    type = "supergroup"


class CommunityTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(enabled("ENABLE_COMMUNITY_WELCOME"))
            self.assertFalse(enabled("ENABLE_MORNING_BRIEF"))

    def test_chat_restriction(self):
        with patch.dict(os.environ, {"TELEGRAM_GROUP_CHAT_ID": "-100123"}):
            self.assertTrue(is_target(FakeChat()))
            FakeChat.type = "private"
            try:
                self.assertFalse(is_target(FakeChat()))
            finally:
                FakeChat.type = "supergroup"

    def test_escape_new_member(self):
        text = welcome_text("<script>John</script>")
        self.assertIn("&lt;script&gt;", text)
        self.assertNotIn("<script>", text)
        self.assertIn("WOODY-5f9d9c", text)

    def test_missing_market_data(self):
        text = build_brief(0, 0, None, None)
        self.assertIn("Unavailable", text)
        self.assertNotIn("nan", text.lower())

    def test_valid_market_data(self):
        text = build_brief(4.04, 0.00003669, 342, 1157.0)
        self.assertIn("342", text)
        self.assertIn("1,157.00", text)
        self.assertIn("4.0400", text)

    def test_only_the_full_brief_is_scheduled_when_enabled(self):
        from core import multiversx as m

        app = Mock()
        with patch.dict(os.environ, {"ENABLE_MORNING_BRIEF": "true", "TELEGRAM_GROUP_CHAT_ID": "-100123"}), \
             patch.object(m, "ENABLE_MORNING_BRIEF", True), \
             patch.object(m, "MORNING_BRIEF_CHAT_ID", "-100123"):
            register(app)
            app.job_queue.run_daily.assert_not_called()
            self.assertTrue(m.register_morning_market_brief(app.job_queue))

        app.job_queue.run_daily.assert_called_once()
        job = app.job_queue.run_daily.call_args
        self.assertIs(job.args[0], m.morning_market_brief_job)
        self.assertEqual(job.kwargs["name"], "morning_market_brief")
        commands = {command for call in app.add_handler.call_args_list
                    for command in getattr(call.args[0], "commands", ())}
        self.assertEqual(commands, {"welcome", "morning"})

    def test_dst_berlin(self):
        berlin = ZoneInfo("Europe/Berlin")
        self.assertNotEqual(
            datetime(2026, 1, 15, tzinfo=berlin).utcoffset(),
            datetime(2026, 7, 15, tzinfo=berlin).utcoffset(),
        )


if __name__ == "__main__":
    unittest.main()
