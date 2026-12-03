from __future__ import annotations

from publish.read_daily_log import DailyLogSummary, ExpenseSummary, parse_daily_log_payload
from scripts import diary_inputs
from scripts.daily_job import _build_diary_hash_payload, _build_input_hash, build_diary_input_fields


def _summary() -> DailyLogSummary:
    return DailyLogSummary(
        target_date="2026-05-01",date="2026-05-01",target_date_value="2026-05-01",page_id="p",title="t",summary_text="",summary_html="",mail_id="m",source="automation",diary=None,meal_summary=None,meal_photos=[],place=None,activity_summary=None,done_count=0,done_tasks=[],done_tasks_detail=[],drop_count=0,drop_tasks=[],kcal=None,protein=None,fat=None,carb=None,expenses_total=0,expenses=ExpenseSummary(total=0,count=0,top=[],remaining=0),location_summary=None,mood=None,notes="x",weight=None,sleep_start=None,sleep_end=None,sleep_duration_min=None,resolved_sleep_duration_min=None,resolved_sleep_duration_hours=None,resolved_sleep_duration_text=None,sleep_duration_source="none",sleep_score=None,sleep_source=None,readiness_stars=None,readiness_hrv=None,readiness_bpm=None,baseline_hrv=None,baseline_waking_bpm=None,sleep_heart_rate=None,deep_duration_min=None,rem_duration_min=None,sleep_analysis_jp=None,today_condition_forecast_jp=None,today_advice=None
    )


def test_voice_notes_changes_diary_input_hash() -> None:
    summary = _summary()
    used1, _, _, _ = build_diary_input_fields(summary, voice_diary_notes_text="[09:10] a")
    payload1, _ = _build_diary_hash_payload(summary, used1)
    hash1, _, _ = _build_input_hash(payload1)

    used2, _, _, _ = build_diary_input_fields(summary, voice_diary_notes_text="[09:10] b")
    payload2, _ = _build_diary_hash_payload(summary, used2)
    hash2, _, _ = _build_input_hash(payload2)

    assert hash1 != hash2
    assert "Voice Diary Notes" in used1


def test_diary_reads_all_expense_details_and_uses_only_recorded_times():
    summary = parse_daily_log_payload({"found": True, "expenses": {
        "total": 1200, "count": 2, "top": [{"title": "店B", "amount": 800}], "remaining": 1,
        "items": [{"title": "店A", "amount": 400, "occurred_at": "2026-12-01T22:53:00Z"},
                  {"title": "店B", "amount": 800, "occurred_at": "2026-12-02",
                   "received_at": "2026-12-02T08:05:00+09:00"}],
    }}, target_date="2026-12-02")
    fields = diary_inputs.build_diary_input_fields(summary).fields
    assert fields["Expenses"] == "07:53 店A（400円）、08:05（通知） 店B（800円）"


def test_diary_comparisons_use_one_history_read_and_only_valid_prior_measurements(monkeypatch):
    calls = []

    def fetch(url, token):
        calls.append((url, token))
        return {"items": [
            {"target_date": "2026-12-02", "study_minutes": 999},
            {"target_date": "2026-11-30", "study_minutes": 60, "study_sessions": 3, "expenses_total": 500},
            {"target_date": "2026-11-29", "study_minutes": 0, "study_sessions": 0, "expenses_total": 1500,
             "data_status_json": '{"study":{"status":"confirmed_zero"}}'},
            {"target_date": "2026-11-28", "study_minutes": 0, "expenses_total": 0,
             "data_status_json": '{"study":{"status":"query_failed"},"expenses":{"status":"missing"}}'},
            {"target_date": "2026-11-03", "study_minutes": 30, "study_sessions": 2},
            {"target_date": "2026-10-30", "study_minutes": 999},
        ]}

    monkeypatch.setattr(diary_inputs, "fetch_json", fetch)
    result = diary_inputs.load_diary_comparisons(
        daily_log_read_url="https://worker.test/api/daily_log", bearer_token="test-token", target_date="2026-12-02",
    )
    assert calls == [("https://worker.test/api/daily_log/history?start=2026-11-02&end=2026-12-01", "test-token")]
    assert result["直前7日間"]["学習時間（分）"] == {"平均": 30, "記録日数": 2}
    assert result["直前7日間"]["1回あたりの学習時間（分）"] == {"平均": 20, "記録日数": 1}
    assert result["直前7日間"]["支出（円）"] == {"中央値": 1000, "記録日数": 2}
    assert result["直前30日間"]["学習時間（分）"] == {"平均": 30, "記録日数": 3}
