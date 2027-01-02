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
             patch.object(bot, "load_scheduled", return_value=[]), \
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

    def test_corrupt_json_is_backed_up_before_default_is_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "drafts.json")
            with open(path, "w", encoding="utf-8") as file:
                file.write('{"broken": ')
            result = bot.load_json(path, [])
            self.assertEqual(result, [])
            backups = [name for name in os.listdir(directory)
                       if name.startswith("drafts.json.corrupt-")]
            self.assertEqual(len(backups), 1)
            with open(os.path.join(directory, backups[0]), encoding="utf-8") as file:
                self.assertEqual(file.read(), '{"broken": ')

    def test_json_with_wrong_top_level_type_is_backed_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "drafts.json")
            with open(path, "w", encoding="utf-8") as file:
                file.write('{"not": "a list"}')
            self.assertEqual(bot.load_json(path, []), [])
            backups = [name for name in os.listdir(directory)
                       if name.startswith("drafts.json.corrupt-")]
            self.assertEqual(len(backups), 1)

    def test_json_save_round_trips_complete_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            expected = {"drafts": [{"headline": "Тест 🎮"}], "count": 3}
            bot.save_json(path, expected)
            self.assertEqual(bot.load_json(path, {}), expected)
            self.assertFalse(any(name.endswith(".tmp") for name in os.listdir(directory)))

    def test_short_named_event_title_variant_is_duplicate(self):
        self.assertTrue(bot.similar_story_title(
            "Авторы Draw a Lie выпустили официальную версию в Roblox",
            "Draw a Lie arrives on Roblox ahead of Steam",
        ))

    def test_same_story_is_rejected_when_title_and_url_change(self):
        first = {
            "title": "Bluespy Studios releases official Draw a Lie Roblox version",
            "summary": "Bluespy Studios unexpectedly launched the official Draw a Lie card party game on Roblox before its Steam release. Players bluff and redraw cards during rounds.",
        }
        second = {
            "title": "Draw a Lie arrives on Roblox ahead of Steam",
            "summary": "The official Draw a Lie card party game from Bluespy Studios is now available inside Roblox before Steam. Players bluff and redraw cards during rounds.",
            "link": "https://different.example/news",
            "headline": "Draw a Lie is now on Roblox",
            "body": "The card party game lets players bluff and redraw cards.",
        }
        self.assertTrue(bot.is_duplicate_entry(second, [first]))

    def test_draft_keeps_topic_emoji_and_story_text(self):
        entry = dict(self.draft, headline_emoji="🎨",
                     summary="Bluespy Studios launched Draw a Lie on Roblox before Steam.")
        state = {"links": [], "titles": [], "headlines": [], "story_texts": []}
        saved = {}
        def capture(path, data):
            saved["drafts"] = data
        with patch.object(bot, "load_json", side_effect=lambda *args: []), \
             patch.object(bot, "save_json", side_effect=capture), \
             patch.object(bot, "resolve_image", return_value=None), \
             patch.object(bot, "refresh_drafts_dashboard"):
            added = bot.queue_add_entries([entry], state, {}, notify=False)
        self.assertEqual(added, 1)
        self.assertEqual(saved["drafts"][0]["headline_emoji"], "🎨")
        self.assertIn("Draw a Lie", saved["drafts"][0]["story_text"])



    def run_draft_callback(self, action, drafts):
        callback = {
            "id": "callback-1",
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": f"{action}:draft-1",
        }
        state = {"sessions": {}}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "callback_answer") as answer,
            patch.object(bot, "load_json", return_value=list(drafts)),
            patch.object(bot, "save_json") as save,
            patch.object(bot, "refresh_drafts_dashboard") as refresh,
        ):
            bot.process_admin_callback(callback, state)
        return answer, save, refresh

    def test_move_up_at_first_position_explains_no_change(self):
        answer, save, refresh = self.run_draft_callback(
            "up", [{"id": "draft-1", "headline": "First"}]
        )
        answer.assert_called_once_with("callback-1", "Новость уже первая")
        save.assert_not_called()
        refresh.assert_not_called()

    def test_move_down_at_last_position_explains_no_change(self):
        answer, save, refresh = self.run_draft_callback(
            "down", [{"id": "draft-1", "headline": "Last"}]
        )
        answer.assert_called_once_with("callback-1", "Новость уже последняя")
        save.assert_not_called()
        refresh.assert_not_called()

    def test_successful_move_has_specific_feedback_and_saves_queue(self):
        drafts = [
            {"id": "other", "headline": "First"},
            {"id": "draft-1", "headline": "Second"},
        ]
        answer, save, refresh = self.run_draft_callback("up", drafts)
        answer.assert_called_once_with("callback-1", "Порядок очереди обновлён")
        save.assert_called_once()
        self.assertEqual(save.call_args.args[1][0]["id"], "draft-1")
        refresh.assert_called_once()


    def test_inline_button_exception_still_answers_callback(self):
        callback = {
            "id": "callback-error",
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": "scancel:scheduled-1",
        }
        with (
            patch.object(bot, "_process_admin_callback", side_effect=RuntimeError("test")),
            patch.object(bot, "callback_answer") as answer,
            patch.object(bot, "tg"),
        ):
            bot.process_admin_callback(callback, {"sessions": {}})
        answer.assert_called_once_with(
            "callback-error", "Не удалось выполнить действие. Попробуй ещё раз."
        )

    def test_render_text_replaces_smiling_face_with_thumbs_up_in_poll(self):
        post = {"headline": "Test", "body": "❓ Нравится?\n😊 Да!\n😔 Нет\n😴 Всё равно"}
        rendered = bot.render_text(post)
        self.assertIn("👍 Да!", rendered)
        self.assertNotIn("😊", rendered)
        self.assertIn("😔 Нет", rendered)
        self.assertIn("😴 Всё равно", rendered)

    def test_propose_news_menu_button_prompts_for_material(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "➕ Предложить новость",
        }
        state = {"sessions": {}}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "tg") as send,
        ):
            bot.process_admin_message(message, state)
        self.assertEqual(state["sessions"]["123"]["mode"], "proposal")
        send.assert_called_once()
        self.assertIn("Пришли текст новости", send.call_args.kwargs["text"])


class SettingsReplyKeyboardTests(unittest.TestCase):
    def test_settings_buttons_are_reply_keyboard_not_inline(self):
        keyboard = bot.settings_keyboard()
        self.assertIn("keyboard", keyboard)
        self.assertNotIn("inline_keyboard", keyboard)
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertEqual(labels, ["▶️ Включить", "⏸️ Отключить", "❌ Отмена"])

    def test_disable_button_from_bottom_keyboard_turns_off_auto_publish(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "⏸️ Отключить",
        }
        state = {"sessions": {}, "auto_publish_enabled": True}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "bot_state_save") as save,
            patch.object(bot, "tg") as send,
        ):
            bot.process_admin_message(message, state)
        self.assertFalse(state["auto_publish_enabled"])
        self.assertEqual(state["urgent_publish_at"], 0)
        save.assert_called_once_with(state)
        self.assertIn("Публикаций в канал не будет", send.call_args.kwargs["text"])
        self.assertEqual(send.call_args.kwargs["reply_markup"], __import__("json").dumps(bot.admin_menu()))

    def test_enable_button_from_bottom_keyboard_turns_on_auto_publish(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "▶️ Включить",
        }
        state = {"sessions": {}, "auto_publish_enabled": False}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "bot_state_save") as save,
            patch.object(bot, "tg") as send,
        ):
            bot.process_admin_message(message, state)
        self.assertTrue(state["auto_publish_enabled"])
        self.assertGreater(state["next_publish_at"], bot.time.time())
        save.assert_called_once_with(state)
        self.assertIn("TIMNEWS работает автоматически", send.call_args.kwargs["text"])


class NewsProposalCompletionTests(unittest.TestCase):
    def test_done_keeps_progress_message_without_sending_admin_panel(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "✅ Готово",
        }
        session = {"mode": "proposal", "texts": ["Новая новость Roblox"]}
        state = {"sessions": {"123": session}}

        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "tg") as send,
            patch.object(bot, "send_admin_menu") as admin_menu,
            patch.object(bot.threading, "Thread") as thread,
        ):
            bot.process_admin_message(message, state)

        self.assertNotIn("123", state["sessions"])
        send.assert_called_once()
        self.assertEqual(
            send.call_args.kwargs["text"],
            "⏳ Принято! Обрабатываю предложение, проверяю материал и готовлю черновик. Это может занять немного времени.",
        )
        self.assertEqual(thread.call_count, 1)
        self.assertIs(thread.call_args.kwargs["target"], bot.proposal_worker)
        thread.return_value.start.assert_called_once()
        admin_menu.assert_not_called()


class DraftNumberSelectionTests(unittest.TestCase):
    def test_numeric_message_dispatches_selected_draft_worker(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "2",
        }
        state = {"sessions": {"123": {"mode": "draft_select"}}}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot.threading, "Thread") as thread,
        ):
            bot.process_admin_message(message, state)
        thread.assert_called_once()
        self.assertIs(thread.call_args.kwargs["target"], bot.draft_select_worker)
        self.assertEqual(thread.call_args.kwargs["args"], (123, 2))
        thread.return_value.start.assert_called_once()

    def test_selected_draft_worker_sends_full_preview_and_saves_preview_id(self):
        drafts = [
            {"id": "d1", "headline": "First"},
            {"id": "d2", "headline": "Second"},
        ]
        def add_preview(chat_id, draft):
            draft["preview"] = {"chat": chat_id, "msg_id": 456, "photo": False}
            return True

        with (
            patch.object(bot, "load_json", side_effect=[drafts, drafts]),
            patch.object(bot, "send_draft_preview", side_effect=add_preview) as send_preview,
            patch.object(bot, "save_json") as save,
        ):
            bot.draft_select_worker(123, 2)
        send_preview.assert_called_once_with(123, drafts[1])
        save.assert_called_once()
        self.assertEqual(save.call_args.args[1][1]["preview"]["msg_id"], 456)

    def test_selected_draft_worker_reports_out_of_range_number(self):
        with (
            patch.object(bot, "load_json", return_value=[{"id": "d1"}]),
            patch.object(bot, "tg") as send,
            patch.object(bot, "send_draft_preview") as preview,
        ):
            bot.draft_select_worker(123, 2)
        preview.assert_not_called()
        self.assertIn("Черновика №2 нет", send.call_args.kwargs["text"])


class ScheduledPublicationTests(unittest.TestCase):
    def test_custom_time_parser_accepts_future_local_datetime(self):
        future = (bot.datetime.now(bot.LOCAL_TZ) + bot.timedelta(days=2)).strftime("%d.%m.%Y %H:%M")
        timestamp = bot.parse_local_schedule(future)
        self.assertIsNotNone(timestamp)
        self.assertGreater(timestamp, bot.time.time())

    def test_custom_time_parser_rejects_past_and_invalid_values(self):
        self.assertIsNone(bot.parse_local_schedule("01.01.2000 12:00"))
        self.assertIsNone(bot.parse_local_schedule("not a date"))

    def test_scheduling_moves_draft_to_persistent_scheduled_file(self):
        with tempfile.TemporaryDirectory() as directory:
            drafts_path = os.path.join(directory, "drafts.json")
            scheduled_path = os.path.join(directory, "scheduled.json")
            bot.save_json(drafts_path, [{"id": "d1", "headline": "Queued"}])
            with patch.object(bot, "DRAFTS_FILE", drafts_path), \
                 patch.object(bot, "SCHEDULED_FILE", scheduled_path), \
                 patch.object(bot, "mark_preview"), \
                 patch.object(bot, "refresh_drafts_dashboard"), \
                 patch.object(bot, "tg"):
                result = bot.schedule_draft("d1", bot.time.time() + 600, 123, {})
            self.assertTrue(result)
            self.assertEqual(bot.load_json(drafts_path, []), [])
            scheduled = bot.load_json(scheduled_path, [])
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0]["id"], "d1")
            self.assertGreater(scheduled[0]["scheduled_at"], bot.time.time())

    def test_due_scheduled_post_is_published_and_removed(self):
        item = {"id": "s1", "headline": "Scheduled", "scheduled_at": bot.time.time() - 1}
        with patch.object(bot, "load_scheduled", return_value=[item]), \
             patch.object(bot, "publish", return_value=True), \
             patch.object(bot, "mark_preview"), \
             patch.object(bot, "record_published") as record, \
             patch.object(bot, "save_json") as save:
            bot.process_due_scheduled({})
        record.assert_called_once()
        save.assert_called_once()
        self.assertEqual(save.call_args.args[1], [])




class AdminResponsivenessTests(unittest.TestCase):
    def test_telegram_api_calls_have_a_bounded_timeout(self):
        response = type("Response", (), {"ok": True, "text": ""})()
        with patch.object(bot.requests, "post", return_value=response) as post:
            bot.tg("sendMessage", chat_id=123, text="test")
        self.assertEqual(post.call_args.kwargs["timeout"], (3.05, 8))

    def test_publish_callback_is_acknowledged_before_background_work(self):
        callback = {
            "id": "publish-callback",
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": "ok:draft-1",
        }
        with (
            patch.object(bot, "callback_answer") as answer,
            patch.object(bot.threading, "Thread") as thread,
            patch.object(bot, "_process_admin_callback") as process,
        ):
            bot.process_admin_callback(callback, {"sessions": {}})
        answer.assert_called_once_with("publish-callback", "Публикую новость…")
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()
        process.assert_not_called()

    def test_rewrite_message_is_dispatched_to_background_worker(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "Сделай короче",
        }
        state = {"sessions": {"123": {"mode": "rewrite", "draft_id": "draft-1"}}}
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot, "load_json", return_value=[{"id": "draft-1"}]),
            patch.object(bot, "tg"),
            patch.object(bot.threading, "Thread") as thread,
        ):
            bot.process_admin_message(message, state)
        self.assertNotIn("123", state["sessions"])
        thread.assert_called_once()
        self.assertIs(thread.call_args.kwargs["target"], bot.rewrite_draft_worker)
        thread.return_value.start.assert_called_once()

    def test_draft_queue_display_is_dispatched_to_background_worker(self):
        message = {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "🗂 Черновики",
        }
        with (
            patch.object(bot, "is_owner", return_value=True),
            patch.object(bot.threading, "Thread") as thread,
        ):
            bot.process_admin_message(message, {"sessions": {}})
        thread.assert_called_once()
        self.assertIs(thread.call_args.kwargs["target"], bot.drafts_queue_worker)
        thread.return_value.start.assert_called_once()


class PublicationModeTests(unittest.TestCase):
    def make_callback(self, action):
        return {
            "id": "mode-callback-" + action,
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": action,
        }

    def test_settings_keyboard_has_enable_disable_and_cancel(self):
        keyboard = bot.settings_keyboard()
        self.assertIn("keyboard", keyboard)
        self.assertNotIn("inline_keyboard", keyboard)
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertEqual(labels, ["▶️ Включить", "⏸️ Отключить", "❌ Отмена"])

    def test_disable_turns_off_only_auto_publication(self):
        state = {"sessions": {}, "auto_publish_enabled": True}
        with patch.object(bot, "is_owner", return_value=True), \
             patch.object(bot, "callback_answer"), \
             patch.object(bot, "tg") as send:
            bot._process_admin_callback(self.make_callback("mode_off"), state)
        self.assertFalse(state["auto_publish_enabled"])
        self.assertEqual(state["urgent_publish_at"], 0)
        self.assertIn("продолжает искать новости", send.call_args.kwargs["text"])

    def test_enable_restores_hourly_schedule(self):
        state = {
            "sessions": {}, "auto_publish_enabled": False,
            "next_publish_at": 50, "urgent_publish_at": 900,
        }
        with patch.object(bot, "is_owner", return_value=True), \
             patch.object(bot, "callback_answer"), \
             patch.object(bot, "tg"), \
             patch.object(bot.time, "time", return_value=1000):
            bot._process_admin_callback(self.make_callback("mode_on"), state)
        self.assertTrue(state["auto_publish_enabled"])
        self.assertEqual(state["next_publish_at"], 1000 + bot.AUTO_INTERVAL_SECONDS)
        self.assertEqual(state["urgent_publish_at"], 0)

    def test_cancel_does_not_change_mode(self):
        state = {"sessions": {}, "auto_publish_enabled": False}
        with patch.object(bot, "is_owner", return_value=True), \
             patch.object(bot, "callback_answer"), \
             patch.object(bot, "tg"):
            bot._process_admin_callback(self.make_callback("mode_cancel"), state)
        self.assertFalse(state["auto_publish_enabled"])

    def test_paused_mode_keeps_searching_with_existing_drafts_but_never_publishes(self):
        now = bot.time.time()
        draft = {"id": "draft-1", "headline": "Existing draft"}
        bot_state = {
            "auto_publish_enabled": False,
            "schedule_version": 2,
            "draft_previews_migrated": True,
            "next_publish_at": now - 60,
            "next_search_at": 0,
            "urgent_publish_at": now - 60,
        }
        with (
            patch.object(bot, "load_json", side_effect=[[draft], [draft]]),
            patch.object(bot, "process_due_scheduled") as scheduled,
            patch.object(bot, "make_entries", return_value=[{"headline": "New"}]) as search,
            patch.object(bot, "queue_add_entries") as add,
            patch.object(bot, "publish") as publish,
            patch.object(bot, "refresh_drafts_dashboard"),
            patch.object(bot, "save_json"),
        ):
            bot.queue_main(
                {"links": [], "titles": [], "headlines": [], "story_texts": []},
                bot_state,
            )
        scheduled.assert_not_called()
        search.assert_called_once()
        add.assert_called_once()
        publish.assert_not_called()
        self.assertGreater(bot_state["next_search_at"], now)

    def test_due_scheduled_publications_can_be_paused(self):
        with patch.object(bot, "load_scheduled") as load:
            bot.process_due_scheduled(allow_publish=False)
        load.assert_not_called()

    def test_fresh_dress_to_impress_codes_are_not_filtered_as_guides(self):
        title = "Dress to Impress new codes for free items"
        summary = "New active codes reward players with free outfits and accessories."
        self.assertTrue(bot.is_game_code_news(title, summary, "Dress to Impress"))
        self.assertFalse(bot.is_unwanted(title, "Dress to Impress", summary))
        self.assertTrue(bot.has_real_news(title, summary, "Dress to Impress"))


if __name__ == "__main__":
    unittest.main()
