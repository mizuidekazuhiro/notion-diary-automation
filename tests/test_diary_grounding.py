import json

import pytest

from scripts import diary_generator as diary


def test_daily_review_preserves_notion_details_and_preferred_timeline():
    fields = {"Activity Summary": "元の活動要約", "Location summary": "元の位置要約",
              "Location Stays": '[{}]', "Workout Exercises": "元の種目記録"}
    sources = diary.diary_sources(fields)
    assert sources["Activity Summary"] == {"value": "元の活動要約", "certainty": "inferred"}
    assert "Location summary" not in sources
    assert diary.build_diary_supplemental_records(fields, "2026-12-01") == {
        "活動要約（既存）": "元の活動要約", "位置要約（既存）": "元の位置要約", "運動の種目": "元の種目記録",
    }


def test_supplement_keeps_same_day_records_when_a_source_is_unavailable():
    previous = json.dumps({"target_date": "2026-12-01", "supplemental_records": {
        "音声メモ": "前回の音声メモ", "学習時間": "30分", "活動要約（既存）": "前回の活動要約",
    }})
    fields = {"Activity Summary": "更新した活動要約", "Study Minutes": "0",
              "Data Status": '{"study":{"status":"query_failed"}}'}
    assert diary.build_diary_supplemental_records(fields, "2026-12-01", previous) == {
        "音声メモ": "前回の音声メモ", "学習時間": "30分", "活動要約（既存）": "更新した活動要約",
    }
    assert diary.build_diary_supplemental_records(fields, "2026-12-02", previous) == {
        "活動要約（既存）": "更新した活動要約",
    }


def test_prompt_has_one_copy_and_study_workout_with_provenance():
    fields = {"Notes": "固有の本人メモ", "Study Minutes": "31.7", "Workout Duration Min": "42"}
    system, user = diary._build_prompts(fields, "2026-11-06")
    assert user.count("固有の本人メモ") == 1
    payload = json.loads(user)
    assert payload["sources"]["Study Minutes"]["value"] == "31.7"
    assert payload["sources"]["Workout Duration Min"]["value"] == "42"
    assert payload["sources"]["Notes"]["certainty"] == "reported"


def test_legacy_diary_rejects_state_change_as_event_and_payment_as_emotion():
    fields = {"Done Count": "1", "Done Tasks Detail": "協議する | done_date=2026-11-06 | event_date=null",
              "Expenses": "カフェ (500)", "Expenses Total": "500"}
    answer = {"sentences": [{"text": "取引先と協議し、カフェで一息ついた。", "sources": ["Done Tasks Detail", "Expenses"], "certainty": "recorded"}]}
    reasons = diary.validate_sentences(answer["sentences"], diary.diary_sources(fields))
    assert "certainty_promoted" in reasons
    assert "unsupported_interpretation" in reasons


def test_legacy_diary_rejects_inference_labeled_as_fact():
    fields = {"Location summary": "カフェにいた可能性がある"}
    answer = {"sentences": [{"text": "カフェで過ごした。", "sources": ["Location summary"], "certainty": "recorded"}]}
    assert "certainty_promoted" in diary.validate_sentences(answer["sentences"], diary.diary_sources(fields))


def test_diary_keeps_interpretation_with_one_model_call_even_when_records_are_omitted(monkeypatch):
    sentences = [
        {"text": "朝に31.7分学習した。", "sources": ["Study Minutes"], "certainty": "recorded"},
        {"text": "午前中に学習の時間を取るのが、自分のペースを着実につくる助けになるかもしれない。",
         "sources": ["Study Minutes", "Notes"], "certainty": "inferred"},
    ]
    calls = []
    def respond(**kwargs):
        calls.append(kwargs)
        return json.dumps({"sentences": sentences}, ensure_ascii=False)

    monkeypatch.setattr(diary, "chat_completion", respond)
    result = diary.generate_diary_result({"Notes": "午前中に勉強した", "Study Minutes": "31.7", "Expenses Total": "500"}, "2026-11-06")
    assert result.status == "success" and not result.fallback_used
    assert result.method == "ai_reflection"
    assert result.evidence["claims"] == sentences
    assert "2026-11-06\n" + "\n".join(item["text"] for item in sentences) == result.text
    assert len(calls) == 1
    assert "推論" in calls[0]["system_prompt"]


def test_grounded_output_keeps_claim_sources_and_program_totals(monkeypatch):
    answer = json.dumps({"sentences": [
        {"text": "コーヒーを飲んだ。", "sources": ["Notes"], "certainty": "reported"},
        {"text": "学習の記録は31.7分だった。", "sources": ["Study Minutes"], "certainty": "recorded"}]})
    monkeypatch.setattr(diary, "chat_completion", lambda **kw: answer)
    result = diary.generate_diary_result({"Notes": "コーヒーを飲んだ", "Study Minutes": "31.7"}, "2026-11-06")
    assert result.status == "success" and not result.fallback_used
    assert result.evidence["claims"][1]["sources"] == ["Study Minutes"]
    assert result.evidence["inputs"]["Study Minutes"]["value"] == "31.7"


def test_displayed_inference_and_numeric_values_are_checked_without_ai_judgment():
    sources = diary.diary_sources({"Location summary": "カフェにいた可能性", "Study Minutes": "31.7"})
    assert "inference_not_disclosed" in diary.validate_sentences([
        {"text": "カフェで食事をした。", "sources": ["Location summary"], "certainty": "inferred"}], sources)
    assert "numeric_mismatch_or_omission" in diary.validate_sentences([
        {"text": "317分学習した。", "sources": ["Study Minutes"], "certainty": "recorded"}], sources)
    assert "numeric_mismatch_or_omission" in diary.validate_sentences([
        {"text": "記録を確認した。", "sources": ["Study Minutes"], "certainty": "recorded"}], sources)


def test_unknown_measurement_is_not_rendered_as_confirmed_zero():
    fields = {"Study Minutes": "0", "Data Status": '{"study":{"status":"query_failed"}}'}
    assert "学習時間の記録は0分" not in diary.safe_diary(fields, "2026-11-06")
    assert "Study Minutes" not in diary.diary_sources(fields)


def test_event_assertion_is_rejected_independently_of_certainty_or_emotion():
    sources = diary.diary_sources({"Done Tasks Detail": "取引先と協議する | done_date=2026-11-06 | event_date=null"})
    reasons = diary.validate_sentences([{"text": "完了タスクの取引先との協議を行った。",
                                        "sources": ["Done Tasks Detail"], "certainty": "status_change"}], sources)
    assert reasons == ["unsupported_event"]


@pytest.mark.parametrize("claim", [
    "滞在先で働きました。", "滞在先で働いていました。",
    "滞在先で仕事をしました。", "滞在先で勤務しました。",
    "滞在先で働きましたが、詳細は不明です。",
])
def test_location_alone_does_not_establish_work_in_polite_or_continuous_form(claim):
    from scripts.diary_generator import diary_sources, validate_sentences

    sources = diary_sources({"Location Stays": "職場として記録された場所に滞在"})
    reasons = validate_sentences([
        {"text": claim, "sources": ["Location Stays"], "certainty": "recorded"},
    ], sources)
    assert "unsupported_activity_from_location" in reasons


def test_location_stay_and_personally_reported_work_remain_supported():
    from scripts.diary_generator import diary_sources, validate_sentences

    fields = {"Location Stays": "職場として記録された場所に滞在", "Notes": "滞在先で働きました。"}
    sources = diary_sources(fields)
    assert validate_sentences([
        {"text": "職場として記録された場所に滞在しました。", "sources": ["Location Stays"], "certainty": "recorded"},
    ], sources) == []
    assert validate_sentences([
        {"text": "滞在先で働きました。", "sources": ["Notes"], "certainty": "reported"},
    ], sources) == []


@pytest.mark.parametrize("answer,reason", [('{"sentences": []}', "empty_generation"), ('{"sentences": [{"text": " "}]}', "invalid_sentence")])
def test_unusable_response_falls_back_to_saved_records(monkeypatch, answer, reason):
    monkeypatch.setattr(diary, "chat_completion", lambda **kw: answer)
    result = diary.generate_diary_result({"Notes": "記録済みのメモ"}, "2026-11-06")
    assert result.status == "degraded"
    assert result.fallback_used and reason in result.rejection_reasons
    assert "記録済みのメモ" in result.text


@pytest.mark.parametrize("extra,value", [
    ("Data Status", '{"study":{"status":"missing"}}'),
    ("Sleep Duration Source", "missing"),
    ("Notes", "コーヒーを飲んだ。"),
])
def test_auxiliary_references_do_not_turn_location_into_work_evidence(extra, value):
    fields = {"Location Stays": "職場として記録された場所に滞在", extra: value}
    assert "unsupported_activity_from_location" in diary.validate_sentences([
        {"text": "滞在先で働きました。", "sources": ["Location Stays", extra], "certainty": "recorded"},
    ], diary.diary_sources(fields))


@pytest.mark.parametrize("text", [
    "「働くカフェ」に滞在しました。", "働くカフェで過ごしました。", "働いていたかは記録から不明です。",
    "勤務先に滞在したが、働いていたかどうかは記録から分からない。",
])
def test_location_names_and_explicitly_unknown_work_are_not_work_assertions(text):
    fields = {"Location Stays": json.dumps([{"location": "働くカフェ", "start_iso": "2026-11-06T10:00:00+09:00", "end_iso": "2026-11-06T11:00:00+09:00"}])}
    assert diary.validate_sentences([
        {"text": text, "sources": ["Location Stays"], "certainty": "recorded"},
    ], diary.diary_sources(fields)) == []


def test_explicit_work_record_and_plan_remain_distinct_from_unrelated_notes():
    fields = {"Location Stays": "職場に滞在", "Notes": "勤務を終えた。", "Schedule": "明日は働く予定"}
    assert diary.validate_sentences([
        {"text": "働きました。", "sources": ["Location Stays", "Notes"], "certainty": "reported"},
    ], diary.diary_sources(fields)) == []
    assert diary.validate_sentences([
        {"text": "明日は働く予定です。", "sources": ["Location Stays", "Schedule"], "certainty": "planned"},
    ], diary.diary_sources(fields)) == []


def test_location_name_does_not_hide_a_separate_work_assertion():
    fields = {"Location Stays": json.dumps([{"location": "働くカフェ"}])}
    assert "unsupported_activity_from_location" in diary.validate_sentences([
        {"text": "「働くカフェ」で働きました。", "sources": ["Location Stays"], "certainty": "recorded"},
    ], diary.diary_sources(fields))
