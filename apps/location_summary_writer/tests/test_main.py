import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from env import ConfigError
from main import (
    Config,
    MovementSegment,
    StaySession,
    TaskEvent,
    build_prompt_db_query,
    _build_valid_or_conditions,
    _validate_filter_structure,
    build_gpt_payload,
    build_summary_property,
    compute_window,
    generate_location_summary,
    generate_diary_from_gpt,
    load_config,
    match_tasks,
    merge_sessions,
    normalize_diary_output,
    parse_tasks,
    parse_expenses,
)


class MainTests(unittest.TestCase):
    def test_compute_window_uses_latest_5am(self):
        now = datetime(2026, 2, 16, 0, 0, tzinfo=timezone.utc)  # 09:00 JST
        start, end, diary_date = compute_window(now, "Asia/Tokyo", 5)
        self.assertEqual(start.isoformat(), "2026-02-15T05:00:00+09:00")
        self.assertEqual(end.isoformat(), "2026-02-16T05:00:00+09:00")
        self.assertEqual(diary_date, "2026-02-15")

    def test_merge_sessions_within_10_minutes(self):
        sessions = [
            StaySession(
                start=datetime.fromisoformat("2026-02-15T08:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T09:00:00+09:00"),
                display_name="自宅",
                category="home",
                duration_min=60,
            ),
            StaySession(
                start=datetime.fromisoformat("2026-02-15T09:08:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T10:00:00+09:00"),
                display_name="自宅",
                category="home",
                duration_min=52,
            ),
        ]

        merged = merge_sessions(sessions)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].duration_min, 120)

    def test_match_tasks_prefers_in_range_even_if_lower_category(self):
        sessions = [
            StaySession(
                start=datetime.fromisoformat("2026-02-15T17:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T18:00:00+09:00"),
                display_name="勤務先",
                category="work",
                duration_min=60,
            ),
            StaySession(
                start=datetime.fromisoformat("2026-02-15T19:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T20:00:00+09:00"),
                display_name="自宅",
                category="home",
                duration_min=60,
            ),
        ]
        tasks = [TaskEvent(title="レビュー", event_time=datetime.fromisoformat("2026-02-15T19:10:00+09:00"))]

        matched = match_tasks(tasks, sessions)
        self.assertEqual(matched[0].session.display_name, "自宅")

    @patch("main.generate_diary_from_gpt", return_value="朝に自宅で過ごし、夜に予定があった。")
    def test_generate_location_summary_returns_diary_only(self, _mock_gpt):
        window_start = datetime.fromisoformat("2026-02-15T05:00:00+09:00")
        window_end = datetime.fromisoformat("2026-02-16T05:00:00+09:00")
        sessions = [
            StaySession(
                start=datetime.fromisoformat("2026-02-15T07:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T09:00:00+09:00"),
                display_name="自宅",
                category="home",
                duration_min=120,
            )
        ]
        tasks = [TaskEvent(title="買い物", event_time=datetime.fromisoformat("2026-02-15T19:00:00+09:00"))]

        text = generate_location_summary(
            window_start,
            window_end,
            "Asia/Tokyo",
            sessions,
            tasks,
            expenses=[],
            openai_api_key="dummy-key",
            openai_model="gpt-4o-mini",
        )
        self.assertEqual(text, "朝に自宅で過ごし、夜に予定があった。")

    def test_normalize_diary_output_flattens_bullets_without_dropping_late_events(self):
        raw = """2026-02-15
- 朝は自宅にいた。
• 昼は外出した。
・ 夕方に帰宅した。
夜に予定があった。
その後に移動した。
最後に自宅に戻った。
翌日00:40〜01:20は別の場所に滞在した。"""
        normalized = normalize_diary_output(raw)
        self.assertEqual(
            normalized,
            "2026-02-15 朝は自宅にいた。昼は外出した。夕方に帰宅した。夜に予定があった。その後に移動した。最後に自宅に戻った。翌日00:40〜01:20は別の場所に滞在した。",
        )

    def test_summary_property_preserves_text_beyond_one_notion_chunk(self):
        text = "あ" * 1900 + "翌日00:40〜01:20の滞在も記録されている。"
        for kind in ("rich_text", "title"):
            with self.subTest(kind=kind):
                patch_value = build_summary_property({"properties": {"Summary": {"type": kind}}}, "Summary", text)
                items = patch_value["Summary"][kind]
                self.assertEqual("".join(item["text"]["content"] for item in items), text)
                self.assertTrue(all(len(item["text"]["content"]) <= 1900 for item in items))

    def test_generated_location_text_survives_normalization_and_storage_projection(self):
        raw = "- 10:00に滞在した。\n" + "記録された場所に滞在した。" * 6 + "翌日00:40〜01:20にも滞在した。"
        with patch("main.build_location_prompts", return_value=("system", "user")), patch("main.chat_completion", return_value=raw) as chat:
            text = generate_diary_from_gpt({}, "test-key", "test-model", object(), object())
        saved = build_summary_property({"properties": {"Summary": {"type": "rich_text"}}}, "Summary", text)
        restored = "".join(item["text"]["content"] for item in saved["Summary"]["rich_text"])
        self.assertIn("翌日00:40〜01:20", restored)
        self.assertEqual(restored, text)
        self.assertEqual(chat.call_count, 1)

    def test_build_gpt_payload_filters_very_short_movement(self):
        window_start = datetime.fromisoformat("2026-02-15T05:00:00+09:00")
        window_end = datetime.fromisoformat("2026-02-16T05:00:00+09:00")
        main_sessions = [
            StaySession(
                start=datetime.fromisoformat("2026-02-15T07:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T08:00:00+09:00"),
                display_name="自宅",
                category="home",
                duration_min=60,
            )
        ]
        movement_segments = [
            MovementSegment(
                start=datetime.fromisoformat("2026-02-15T08:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T08:05:00+09:00"),
                display_name="駅",
            ),
            MovementSegment(
                start=datetime.fromisoformat("2026-02-15T12:00:00+09:00"),
                end=datetime.fromisoformat("2026-02-15T12:03:00+09:00"),
                display_name="不明",
            )
        ]
        payload = build_gpt_payload(
            window_start,
            window_end,
            "Asia/Tokyo",
            main_sessions,
            movement_segments,
            matched_tasks=[],
            expenses=[],
        )
        self.assertEqual(len(payload["main_sessions"]), 1)
        self.assertEqual(payload["main_sessions"][0]["duration_min"], 60)
        self.assertEqual(len(payload["movement_segments"]), 1)
        self.assertEqual(payload["movement_segments"][0]["time"], "08:00-08:05")

    def test_parse_tasks_finds_dynamic_title_property(self):
        pages = [
            {
                "properties": {
                    "名前": {
                        "type": "title",
                        "title": [{"plain_text": "定例ミーティング"}],
                    },
                    "Event Date": {
                        "type": "date",
                        "date": {"start": "2026-02-15T12:00:00+09:00"},
                    },
                }
            }
        ]
        window_start = datetime.fromisoformat("2026-02-15T05:00:00+09:00")
        window_end = datetime.fromisoformat("2026-02-16T05:00:00+09:00")
        tasks = parse_tasks(pages, window_start, window_end)
        self.assertEqual(tasks[0].title, "定例ミーティング")

    def test_parse_expenses_uses_date_then_received_at(self):
        cfg = Config(
            notion_token="n",
            stay_sessions_db_id="s",
            task_db_id="t",
            daily_log_db_id="d",
            expenses_db_id="e",
        )
        pages = [
            {
                "properties": {
                    "Merchant": {"type": "rich_text", "rich_text": [{"plain_text": "ANA Pay 加盟店"}]},
                    "Amount": {"type": "number", "number": 1200},
                    "Received At": {"type": "date", "date": {"start": "2026-02-15T19:30:00+09:00"}},
                    "Date": {"type": "date", "date": {"start": "2026-02-15"}},
                }
            },
            {
                "properties": {
                    "Merchant": {"type": "rich_text", "rich_text": [{"plain_text": "定期券"}]},
                    "Amount": {"type": "number", "number": 500},
                    "Received At": {"type": "date", "date": None},
                    "Date": {"type": "date", "date": {"start": "2026-02-15"}},
                }
            },
        ]
        pages.append({"properties": {
            **pages[0]["properties"],
            "Amount": {"type": "number", "number": None},
            "Income": {"type": "number", "number": 9000},
        }})
        window_start = datetime.fromisoformat("2026-02-15T05:00:00+09:00")
        window_end = datetime.fromisoformat("2026-02-16T05:00:00+09:00")
        expenses = parse_expenses(pages, cfg, window_start, window_end)
        self.assertEqual(len(expenses), 2)
        self.assertEqual(expenses[0].display_time, "（時刻不明）")
        self.assertEqual(expenses[1].display_time, "（時刻不明）")


    def test_parse_expenses_excludes_family_card_checked(self):
        cfg = Config(
            notion_token="n",
            stay_sessions_db_id="s",
            task_db_id="t",
            daily_log_db_id="d",
            expenses_db_id="e",
        )
        pages = [
            {
                "properties": {
                    "Merchant": {"type": "rich_text", "rich_text": [{"plain_text": "通常利用"}]},
                    "Received At": {"type": "date", "date": {"start": "2026-02-15T12:00:00+09:00"}},
                    "Date": {"type": "date", "date": {"start": "2026-02-15"}},
                    "FamilyCard": {"type": "checkbox", "checkbox": False},
                }
            },
            {
                "properties": {
                    "Merchant": {"type": "rich_text", "rich_text": [{"plain_text": "家族カード利用"}]},
                    "Received At": {"type": "date", "date": {"start": "2026-02-15T13:00:00+09:00"}},
                    "Date": {"type": "date", "date": {"start": "2026-02-15"}},
                    "FamilyCard": {"type": "checkbox", "checkbox": True},
                }
            },
        ]
        window_start = datetime.fromisoformat("2026-02-15T05:00:00+09:00")
        window_end = datetime.fromisoformat("2026-02-16T05:00:00+09:00")
        expenses = parse_expenses(pages, cfg, window_start, window_end)
        self.assertEqual(len(expenses), 1)
        self.assertEqual(expenses[0].merchant, "通常利用")


    def test_validate_filter_structure_rejects_incomplete_property_condition(self):
        with self.assertRaisesRegex(ValueError, "incomplete condition"):
            _validate_filter_structure({"and": [{"property": "Date"}]}, "test_filter")

    def test_build_valid_or_conditions_rejects_empty_candidates(self):
        with self.assertRaisesRegex(ValueError, "no valid OR conditions"):
            _build_valid_or_conditions([None, {}], "expenses_query")

    def test_build_prompt_db_query_does_not_filter_variant(self):
        cfg = Config(
            notion_token="n",
            stay_sessions_db_id="s",
            task_db_id="t",
            daily_log_db_id="d",
            prompt_target="location_summary_writer",
            prompt_variant="experimental",
            prompt_language="ja",
            prompt_time_style="24h",
        )

        query = build_prompt_db_query(cfg, "system")
        filters = query["filter"]["and"]
        filter_props = {item["property"] for item in filters}

        self.assertIn("Target", filter_props)
        self.assertIn("Prompt Type", filter_props)
        self.assertIn("Approved", filter_props)
        self.assertIn("Is Active", filter_props)
        self.assertNotIn("Variant", filter_props)

    @patch.dict(
        os.environ,
        {
            "NOTION_TOKEN": "notion",
            "STAY_SESSIONS_DB_ID": "stay",
            "TASK_DB_ID": "tasks",
            "DAILY_LOG_DB_ID": "daily",
            "WINDOW_START_HOUR": "",
            "TZ": "",
            "DAILY_LOG_DATE_PROP": "",
            "DAILY_LOG_LOCATION_SUMMARY_PROP": "",
            "DAILY_LOG_GPT_LOCATION_SUMMARY_PROP": "",
            "DRY_RUN": "",
        },
        clear=True,
    )
    def test_load_config_treats_empty_env_as_unset(self):
        cfg = load_config()
        self.assertEqual(cfg.window_start_hour, 5)
        self.assertEqual(cfg.tz, "Asia/Tokyo")
        self.assertEqual(cfg.daily_log_location_summary_prop, "Location summary")
        self.assertEqual(cfg.daily_log_gpt_location_summary_prop, "Location summary (GPT)")
        self.assertFalse(cfg.dry_run)
        self.assertEqual(cfg.expense_merchant_prop, "Merchant")
        self.assertEqual(cfg.expense_family_card_prop, "FamilyCard")

    @patch.dict(
        os.environ,
        {
            "NOTION_TOKEN": "notion",
            "STAY_SESSIONS_DB_ID": "stay",
            "TASK_DB_ID": "tasks",
            "DAILY_LOG_DB_ID": "daily",
            "WINDOW_START_HOUR": "abc",
        },
        clear=True,
    )
    def test_load_config_raises_on_invalid_int(self):
        with self.assertRaisesRegex(ConfigError, "WINDOW_START_HOUR must be int"):
            load_config()

    @patch.dict(
        os.environ,
        {
            "NOTION_TOKEN": "notion",
            "STAY_SESSIONS_DB_ID": "",
            "TASK_DB_ID": "tasks",
            "DAILY_LOG_DB_ID": "daily",
        },
        clear=True,
    )
    def test_load_config_raises_when_required_is_empty(self):
        with self.assertRaisesRegex(ConfigError, "STAY_SESSIONS_DB_ID is required"):
            load_config()


if __name__ == "__main__":
    unittest.main()
