import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("TELEGRAM_TOKEN", "test-token")
os.environ.setdefault("CHANNEL_ID", "@test-channel")
os.environ.setdefault("GEMINI_API_KEY", "test-key")
os.environ["TIMNEWS_DATA_DIR"] = tempfile.mkdtemp(prefix="timnews-tests-")

import news_bot as bot


class QueueSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.draft = {
            "id": "draft-1", "headline": "Test headline", "body": "Test body",
            "title": "Test story", "link": "https://example.com/story",
            "urgent": False,
        }

    def run_queue(self, bot_state, drafts, make_entries=None):
        with patch.object(bot, "load_json", side_effect=[list(drafts), list(drafts)]), \
             patch.object(bot, "save_json"), \
             patch.object(bot, "make_entries", return_value=make_entries or []), \
             patch.object(bot, "queue_add_entries"), \
             patch.object(bot, "refresh_drafts_dashboard"), \
             patch.object(bot, "update_draft_preview"), \
             patch.object(bot, "mark_preview"), \
             patch.object(bot, "save_state"), \
             patch.object(bot, "publish", return_value=True) as publish:
            bot.queue_main({"links": [], "titles": [], "headlines": []}, bot_state)
        return publish

    def test_first_start_only_searches_and_waits_one_hour(self):
        state = {}
        publish = self.run_queue(state, [])
        self.assertEqual(state["schedule_version"], 2)
        self.assertGreater(state["next_publish_at"], bot.time.time() + 3500)
        self.assertLess(state["next_publish_at"], bot.time.time() + 3610)
        self.assertGreater(state["next_search_at"], bot.time.time() + 590)
        publish.assert_not_called()

    def test_normal_slot_publishes_only_one_draft(self):
        now = bot.time.time()
        state = {
            "schedule_version": 2, "draft_previews_migrated": True,
            "next_publish_at": now - 1, "next_search_at": now + 3600,
        }
        publish = self.run_queue(state, [self.draft, dict(self.draft, id="draft-2")])
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[0]["id"], "draft-1")
        self.assertGreater(state["next_publish_at"], now + 3500)

    def test_due_urgent_slot_selects_urgent_draft(self):
        now = bot.time.time()
        state = {
            "schedule_version": 2, "draft_previews_migrated": True,
            "next_publish_at": now + 3600, "next_search_at": now + 3600,
            "urgent_publish_at": now - 1,
        }
        urgent = dict(self.draft, id="urgent-1", urgent=True)
        publish = self.run_queue(state, [self.draft, urgent])
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[0]["id"], "urgent-1")
        self.assertEqual(state["urgent_publish_at"], 0)

    def test_urgent_followup_is_scheduled_thirty_minutes_later(self):
        now = bot.time.time()
        state = {
            "schedule_version": 2, "draft_previews_migrated": True,
            "next_publish_at": now - 1, "next_search_at": now + 3600,
        }
        urgent = dict(self.draft, id="urgent-1", urgent=True)
        publish = self.run_queue(state, [self.draft, urgent])
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[0]["id"], "draft-1")
        self.assertGreater(state["urgent_publish_at"], now + 1790)
        self.assertLess(state["urgent_publish_at"], now + 1810)

    def test_saved_hourly_schedule_is_not_reset(self):
        now = bot.time.time()
        scheduled_at = now + 1800
        state = {
            "schedule_version": 2, "draft_previews_migrated": True,
            "next_publish_at": scheduled_at, "next_search_at": now + 3600,
        }
        publish = self.run_queue(state, [])
        self.assertEqual(state["next_publish_at"], scheduled_at)
        publish.assert_not_called()

    def test_empty_due_slot_retries_in_ten_minutes(self):
        now = bot.time.time()
        state = {
            "schedule_version": 2, "draft_previews_migrated": True,
            "next_publish_at": now - 1, "next_search_at": now + 3600,
        }
        publish = self.run_queue(state, [])
        self.assertGreater(state["next_publish_at"], now + 590)
        self.assertLess(state["next_publish_at"], now + 610)
        publish.assert_not_called()

    def test_published_link_is_rejected_as_duplicate(self):
        entry = dict(self.draft)
        state = {"links": [entry["link"]], "titles": [], "headlines": []}
        with patch.object(bot, "load_json", side_effect=lambda *args: []), \
             patch.object(bot, "save_json"), \
             patch.object(bot, "resolve_image", return_value=None), \
             patch.object(bot, "refresh_drafts_dashboard"):
            added = bot.queue_add_entries([entry], state, {}, notify=False)
        self.assertEqual(added, 0)

    def test_deleted_draft_can_be_suggested_again(self):
        entry = dict(self.draft)
        state = {"links": [], "titles": [], "headlines": []}
        with patch.object(bot, "load_json", side_effect=lambda *args: []), \
             patch.object(bot, "save_json"), \
             patch.object(bot, "resolve_image", return_value=None), \
             patch.object(bot, "refresh_drafts_dashboard"):
            first = bot.queue_add_entries([entry], state, {}, notify=False)
            # Deleted drafts are absent from drafts.json and are not written
            # into published history, so a later search may suggest them again.
            second = bot.queue_add_entries([entry], state, {}, notify=False)
        self.assertEqual(first, 1)
        self.assertEqual(second, 1)


if __name__ == "__main__":
    unittest.main()
