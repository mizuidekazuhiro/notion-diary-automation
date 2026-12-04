from __future__ import annotations

import json
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Mapping

DEFAULT_TODAY_ADVICE_MIN_CHARS = 220
DEFAULT_TODAY_ADVICE_MAX_CHARS = 380

GENERIC_PHRASES = (
    "バランスの良い食事",
    "適度に休憩",
    "無理せず",
    "効率的な作業を心がけ",
)
TREND_TERMS = ("直近", "7日", "過去", "傾向", "高評価", "低評価", "good", "bad")
NON_SLEEP_TERMS = ("行動", "記録", "学習", "勉強", "タスク", "食事", "支出", "notes", "場所")
MAJOR_HEALTH_FIELDS = (
    "resolved_sleep_duration_min",
    "sleep_score",
    "readiness_hrv",
    "readiness_bpm",
    "kcal",
    "protein",
    "fat",
    "carb",
)
INVALID_EXPENSE_F_STATUSES = {
    "query_failed",
    "schema_unresolved",
    "schema_unavailable",
    "expenses_data_unavailable",
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _get(summary: object, name: str, default: object = None) -> object:
    return getattr(summary, name, default)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _compact_len(value: str) -> int:
    return len(re.sub(r"\s+", "", value or ""))


def today_advice_char_limits() -> tuple[int, int]:
    return (
        1,  # Evidence sets the length. Never pad to a configured minimum.
        _env_int("DAILY_MAIL_TODAY_ADVICE_MAX_CHARS", DEFAULT_TODAY_ADVICE_MAX_CHARS),
    )


def today_advice_length_valid(value: str) -> bool:
    minimum, maximum = today_advice_char_limits()
    return minimum <= _compact_len(value) <= maximum


def _safe_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _has_any(text: str, terms: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in terms)


def _section_present(mail_text: str, *labels: str) -> bool:
    lowered = mail_text.lower()
    return any(label.lower() in lowered for label in labels)


def _has_numeric(summary: object, *names: str) -> bool:
    return any(_safe_float(_get(summary, name)) is not None for name in names)


def _has_text(summary: object, *names: str) -> bool:
    return any(bool(_text(_get(summary, name))) for name in names)


def _add_issue(issues: list[dict[str, object]], code: str, severity: str, message: str, suggestion: str = "") -> None:
    issues.append({"code": code, "severity": severity, "message": message, "suggestion": suggestion})


def build_quality_report(
    summary: object | None,
    *,
    mail_plain_text: str,
    mail_html: str,
    run_id: str = "",
    run_url: str = "",
    f_risk_state: Mapping[str, object] | None = None,
    f_risk_state_read_ok: bool | None = None,
    expense_f_status_override: str | None = None,
) -> dict[str, object]:
    min_chars, max_chars = today_advice_char_limits()
    issues: list[dict[str, object]] = []

    if summary is None:
        _add_issue(
            issues,
            "daily_log_summary_missing",
            "error",
            "Daily Log summary could not be read, so the mail output could not be evaluated.",
            "Check DAILY_LOG_UPSERT_URL, WORKERS_BEARER_TOKEN, and the target_date used by Phase D.",
        )
        return _finalize("", run_id, run_url, issues, {}, {})

    target_date = _text(_get(summary, "target_date")) or _text(_get(summary, "date"))
    today_advice = _text(_get(summary, "today_advice"))
    try:
        generation = json.loads(_text(_get(summary, "generation_metadata")) or "{}")
        advice_generation = generation.get("advice", {})
    except (ValueError, TypeError, AttributeError):
        generation, advice_generation = {}, {}
    insufficient_advice = advice_generation.get("status") == "insufficient_data"
    if insufficient_advice and _has_any(today_advice, ("回復優先", "高リスク", "リスクが高い")):
        _add_issue(issues, "strong_advice_from_missing_data", "error", "判定材料が不足しているのに強い助言が含まれています。")
    if re.search(r"analysis_json|risk_level|single_class_target|no_signal_note|parse_quality", today_advice):
        _add_issue(issues, "today_advice_internal_terms", "error", "助言本文に内部の処理項目が含まれています。")
    if re.search(r"(?:確率|リスク|可能性)[^。\n]{0,20}\d+(?:\.\d+)?[%％]", today_advice):
        _add_issue(issues, "uncalibrated_personal_probability", "error", "説明できる検証がない個人の数値確率が含まれています。")
    evidence_text = _text(_get(summary, "diary_evidence_json"))
    if evidence_text:
        try:
            from scripts.diary_generator import diary_response_errors, render_sourced_diary, validate_sentences
            evidence = json.loads(evidence_text)
            import hashlib
            actual_diary = _text(_get(summary, "diary"))
            if (evidence.get("target_date") != target_date
                    or evidence.get("input_hash") != _get(summary, "diary_input_hash")
                    or evidence.get("text_hash") != hashlib.sha256(actual_diary.strip().encode()).hexdigest()):
                _add_issue(issues, "diary_evidence_mismatch", "error", "送信する日記と保存した本文・対象日・入力版が一致しません。")
            claims = evidence.get("claims", [])
            expected_text = None
            if evidence.get("coverage_in_body") is True:
                advice = evidence.get("advice_claims", [])
                if any(not isinstance(section, list) or (section and diary_response_errors(section))
                       for section in (claims, advice)):
                    raise ValueError("invalid_saved_diary_sections")
                expected_text = render_sourced_diary(target_date, evidence.get("inputs", {}), claims, advice)
            elif claims:
                expected_text = target_date + "\n" + "\n".join(item.get("text", "") for item in claims)
            if expected_text is not None and actual_diary.strip() != expected_text.strip():
                _add_issue(issues, "diary_claim_text_mismatch", "error", "保存した各文と送信する日記が一致しません。")
            if (evidence.get("version") in (None, "sourced-sentences-v1", "sourced-sentences-v2")
                    and evidence.get("claims") and validate_sentences(evidence["claims"], evidence.get("inputs", {}))):
                _add_issue(issues, "diary_claims_not_grounded", "error", "日記の文と情報源・確度・計算済み数値の照合に失敗しました。")
        except (ValueError, TypeError, AttributeError):
            _add_issue(issues, "diary_evidence_invalid", "error", "日記の検証情報を読み取れません。")
    if advice_generation.get("fallback_used") or advice_generation.get("status") in {"failed", "degraded"}:
        _add_issue(issues, "today_advice_fallback_used", "warning", "助言は代替文です。生成方式と棄却理由を確認してください。")
    diary_generation = generation.get("diary", {})
    if generation.get("sleep", {}).get("fallback_used"):
        _add_issue(issues, "sleep_fallback_used", "warning", "睡眠の解説は記録に限定した代替文です。")
    if generation.get("sleep", {}).get("status") == "failed":
        _add_issue(issues, "sleep_generation_failed", "warning", "睡眠の解説を生成できていません。保存された数値記録とは分けて確認してください。")
    if diary_generation.get("fallback_used") or diary_generation.get("status") in {"failed", "degraded"}:
        _add_issue(issues, "diary_fallback_used", "warning", "日記の生成方式と代替文を使った理由を確認してください。")
    if advice_generation.get("target_date"):
        expected_advice_date = (date.fromisoformat(target_date) + timedelta(days=1)).isoformat()
        if advice_generation["target_date"] != expected_advice_date:
            _add_issue(issues, "advice_target_date_mismatch", "error", "日記と今日への助言の対象日が一致しません。")
    today_advice_chars = _compact_len(today_advice)

    health_available_fields = [name for name in MAJOR_HEALTH_FIELDS if _safe_float(_get(summary, name)) is not None]
    health_completeness = round(len(health_available_fields) / len(MAJOR_HEALTH_FIELDS), 3)
    health_status = "ok"
    if not health_available_fields:
        health_status = "no_data"
        _add_issue(
            issues,
            "health_no_data",
            "warning",
            "No major Health fields are available for the target date.",
            "Check the Health sender, Worker ingest response, and the target-date Health page. Do not copy an older value.",
        )
    elif health_completeness < 0.5:
        health_status = "degraded"
        _add_issue(
            issues,
            "health_low_completeness",
            "warning",
            "Fewer than half of the major Health fields are available for the target date.",
            "Inspect the redacted Health freshness result and restore the missing source fields.",
        )

    today_sleep_available = _has_numeric(summary, "resolved_sleep_duration_min", "sleep_duration_min", "sleep_score") or _has_text(
        summary,
        "sleep_start",
        "sleep_end",
    )
    today_sleep_status = "ok" if today_sleep_available else "no_data"
    if not today_sleep_available:
        _add_issue(
            issues,
            "today_sleep_no_data",
            "warning",
            "No target-date sleep candidate is available.",
            "Keep Today advice free of sleep duration/score values and verify the Health source for this date.",
        )

    expense_f_status = (
        _text(expense_f_status_override)
        or _text(_get(summary, "expense_f_data_status"))
        or "missing"
    )
    if expense_f_status == "missing":
        _add_issue(
            issues,
            "expense_f_status_missing",
            "error",
            "Expense F data status is missing, so zero events cannot be distinguished from a query failure.",
            "Verify Expense F aggregation persistence and Daily Log readback.",
        )
    elif expense_f_status in INVALID_EXPENSE_F_STATUSES:
        _add_issue(
            issues,
            "expense_f_unavailable",
            "error",
            f"Expense F is unavailable ({expense_f_status}).",
            "Inspect the sanitized Notion error metadata and rerun the supported checkbox query.",
        )

    f_risk_status = "not_evaluated"
    if f_risk_state is not None:
        if f_risk_state_read_ok is False:
            f_risk_status = "failed"
            _add_issue(
                issues,
                "f_risk_state_read_failed",
                "error",
                "F Risk state could not be read.",
                "Check the state backend credentials and branch/path availability.",
            )
        elif not f_risk_state:
            f_risk_status = "no_data"
            _add_issue(
                issues,
                "f_risk_state_missing",
                "error",
                "F Risk has no state row for the target date.",
                "Inspect Phase C generation and state persistence for this target date.",
            )
        else:
            f_risk_status = _text(f_risk_state.get("data_status")) or "missing"
            if f_risk_status != "ok":
                _add_issue(
                    issues,
                    "f_risk_not_ok",
                    "error",
                    f"F Risk data status is {f_risk_status}.",
                    "Inspect the redacted ML skip, fallback, and source-quality reason fields.",
                )
            if bool(f_risk_state.get("fallback_used")):
                _add_issue(
                    issues,
                    "f_risk_fallback_used",
                    "error",
                    "F Risk used fallback scoring.",
                    "Review the recorded fallback and training-data reason before treating the score as normal.",
                )
            missing_observability = [
                name
                for name in ("input_hash", "generated_at")
                if not _text(f_risk_state.get(name))
            ]
            if missing_observability:
                _add_issue(
                    issues,
                    "f_risk_observability_missing",
                    "error",
                    "F Risk is missing required observability metadata.",
                    "Regenerate the target date with input_hash and generated_at persistence enabled.",
                )

    if not _text(mail_plain_text):
        _add_issue(issues, "mail_plain_text_empty", "error", "Rendered mail plain text is empty.")
    if not _text(mail_html):
        _add_issue(issues, "mail_html_empty", "warning", "Rendered mail HTML is empty.")

    if not today_advice:
        _add_issue(issues, "today_advice_missing", "error", "Today advice is missing from the Daily Log summary.")
    else:
        if today_advice_chars < min_chars or today_advice_chars > max_chars:
            _add_issue(issues, "today_advice_length_out_of_range", "warning", f"Today advice length is {today_advice_chars}; expected {min_chars}-{max_chars} compact chars.")
        if not insufficient_advice and not _has_any(today_advice, TREND_TERMS):
            _add_issue(issues, "today_advice_missing_trend_evidence", "warning", "Today advice does not appear to mention recent or historical trend evidence.")
        if not insufficient_advice and not _has_any(today_advice, NON_SLEEP_TERMS):
            _add_issue(issues, "today_advice_sleep_only_risk", "warning", "Today advice may be sleep-only and may not connect to historical behavior patterns.")
        matched_generic = [phrase for phrase in GENERIC_PHRASES if phrase in today_advice]
        if matched_generic:
            _add_issue(issues, "today_advice_generic_phrase", "warning", f"Today advice contains generic phrase(s): {', '.join(matched_generic)}")

    sections = {
        "today_advice": _section_present(mail_plain_text, "Today advice"),
        "study": _section_present(mail_plain_text, "司法試験 Study", "勉強時間"),
        "sleep": _section_present(mail_plain_text, "Sleep & Condition", "睡眠時間", "Sleep Analysis JP"),
        "weather": _section_present(mail_plain_text, "Weather"),
        "diary": _section_present(mail_plain_text, "Diary"),
        "meal": _section_present(mail_plain_text, "Meal", "食事"),
    }

    if today_advice and not sections["today_advice"]:
        _add_issue(issues, "today_advice_not_rendered", "error", "Today advice exists but is not present in rendered mail text.")

    study_present = _has_numeric(summary, "study_minutes", "study_sessions") or _has_text(summary, "study_last_used_at")
    if study_present and not sections["study"]:
        _add_issue(issues, "study_not_rendered", "error", "Study data exists but the rendered mail does not show the study section.")

    sleep_present = _has_numeric(summary, "resolved_sleep_duration_min", "sleep_duration_min", "sleep_score", "readiness_stars", "sleep_heart_rate") or _has_text(summary, "sleep_start", "sleep_end", "sleep_analysis_jp", "today_condition_forecast_jp")
    if sleep_present and not sections["sleep"]:
        _add_issue(issues, "sleep_not_rendered", "error", "Sleep/condition data exists but the rendered mail does not show the sleep section.")

    weather_present = _has_text(summary, "weather_summary", "weather_location") or _has_numeric(summary, "weather_code", "weather_temp_max_c", "weather_temp_min_c")
    if weather_present and not sections["weather"]:
        _add_issue(issues, "weather_not_rendered", "error", "Weather data exists but the rendered mail does not show the weather section.")

    if not _text(_get(summary, "diary")):
        _add_issue(issues, "diary_missing", "warning", "Diary text is missing from the Daily Log summary.")
    elif not sections["diary"]:
        _add_issue(issues, "diary_not_rendered", "error", "Diary exists but is not present in rendered mail text.")

    if _text(_get(summary, "meal_summary")) and not sections["meal"]:
        _add_issue(issues, "meal_not_rendered", "warning", "Meal summary exists but the rendered mail does not appear to include the meal section.")

    location_summary = _text(_get(summary, "location_summary"))
    location_summary_source = _text(_get(summary, "location_summary_source")) or "empty"
    location_rendered = ("Location summary" in (mail_plain_text or "")) and (location_summary in (mail_plain_text or "") if location_summary else True)
    if location_summary and not location_rendered:
        _add_issue(issues, "location_summary_not_rendered", "error", "Location summary exists but is not present in rendered mail text.")
    if location_summary and location_summary_source == "location_summary_gpt" and not location_rendered:
        _add_issue(issues, "location_summary_gpt_not_rendered", "error", "Location summary (GPT) exists but is not present in rendered mail text.")

    meal_photos = _get(summary, "meal_photos") if isinstance(_get(summary, "meal_photos"), list) else []
    meal_photos_count = len(meal_photos)
    meal_photos_rendered = meal_photos_count == 0 or any(url in (mail_plain_text or "") for url in meal_photos) or ("<img " in (mail_html or "") and "Meal photo" in (mail_html or ""))
    if meal_photos_count > 0 and not meal_photos_rendered:
        _add_issue(issues, "meal_photos_not_rendered", "error", "Meal photos exist but are not rendered in HTML or text mail.")

    invalid_img_src_count = len(re.findall(r'<img[^>]+src="[^"]*(?:file://|permissionrecord=|notion\.so/image/)[^"]*"', mail_html or "", re.IGNORECASE))
    if invalid_img_src_count > 0:
        _add_issue(issues, "meal_photo_invalid_img_src", "error", "Mail HTML contains invalid meal photo image source URL(s).")

    snapshot_raw = _text(_get(summary, "mail_input_snapshot_json"))
    snapshot_has_meal_photos = False
    snapshot_has_location_summary = False
    snapshot_parse_ok = False
    if snapshot_raw:
        try:
            snapshot = json.loads(snapshot_raw)
            if isinstance(snapshot, Mapping):
                snapshot_parse_ok = True
                snapshot_has_meal_photos = "meal_photos" in snapshot
                snapshot_has_location_summary = "location_summary" in snapshot
        except json.JSONDecodeError:
            _add_issue(issues, "mail_snapshot_truncated_or_invalid", "warning", "mail_input_snapshot_json is truncated or invalid; field-level validation was skipped.")
    if snapshot_parse_ok and meal_photos_count > 0 and not snapshot_has_meal_photos:
        _add_issue(issues, "mail_snapshot_missing_meal_photos", "error", "mail_input_snapshot_json does not include meal_photos.")
    if snapshot_parse_ok and bool(location_summary) and not snapshot_has_location_summary:
        _add_issue(issues, "mail_snapshot_missing_location_summary", "error", "mail_input_snapshot_json does not include location_summary.")
    duplicate_info = _get(summary, "duplicate_info") if isinstance(_get(summary, "duplicate_info"), Mapping) else {}
    duplicate_detected = bool(duplicate_info.get("detected"))
    duplicate_count = int(duplicate_info.get("duplicate_count") or 0)
    duplicate_merge_completed = bool(duplicate_info.get("merge_completed"))
    duplicate_merged_fields = duplicate_info.get("merged_fields") if isinstance(duplicate_info.get("merged_fields"), list) else []
    payload_has_location_summary_gpt = bool(_get(summary, "payload_has_location_summary_gpt", False))
    payload_has_meal_photos_raw = bool(_get(summary, "payload_has_meal_photos_raw", False))
    if payload_has_location_summary_gpt and not location_summary:
        _add_issue(issues, "location_summary_mapping_missing", "error", "Location summary exists in payload but failed to map to summary.location_summary.")
    if payload_has_meal_photos_raw and meal_photos_count == 0:
        _add_issue(issues, "meal_photos_mapping_missing", "error", "Meal photos exist in payload but failed to map to summary.meal_photos.")
    if duplicate_detected:
        _add_issue(issues, "daily_log_duplicate_pages_detected", "warning", "Duplicate daily log pages were detected.")
    if duplicate_detected and duplicate_merge_completed:
        _add_issue(issues, "daily_log_duplicate_merge_completed", "warning", "Duplicate merge completed for canonical page.")
    duplicate_fields_present = duplicate_info.get("duplicate_fields_present") if isinstance(duplicate_info.get("duplicate_fields_present"), Mapping) else {}
    duplicate_has_location_summary = bool(duplicate_fields_present.get("location_summary"))
    duplicate_has_meal_photos = bool(duplicate_fields_present.get("meal_photos"))
    if duplicate_detected and (not duplicate_merge_completed):
        _add_issue(issues, "daily_log_duplicate_merge_failed", "error", "Duplicate merge did not complete.")
    if duplicate_detected and duplicate_has_location_summary and (not location_summary):
        _add_issue(issues, "daily_log_canonical_missing_location_summary_but_duplicate_has_it", "error", "Canonical page is missing location summary while duplicates have it.")
    if duplicate_detected and duplicate_has_meal_photos and meal_photos_count == 0:
        _add_issue(issues, "daily_log_canonical_missing_meal_photos_but_duplicate_has_it", "error", "Canonical page is missing meal photos while duplicates have them.")

    metrics = {
        "today_advice_chars_compact": today_advice_chars,
        "today_advice_min_chars": min_chars,
        "today_advice_max_chars": max_chars,
        "mail_plain_text_chars": len(mail_plain_text or ""),
        "mail_html_chars": len(mail_html or ""),
        "study_present": study_present,
        "sleep_present": sleep_present,
        "weather_present": weather_present,
        "location_summary_present": bool(location_summary),
        "location_summary_source": location_summary_source,
        "location_rendered": location_rendered,
        "meal_photos_count": meal_photos_count,
        "meal_photos_rendered": meal_photos_rendered,
        "meal_photo_invalid_img_src_count": invalid_img_src_count,
        "mail_snapshot_has_meal_photos": snapshot_has_meal_photos,
        "mail_snapshot_has_location_summary": snapshot_has_location_summary,
        "mail_snapshot_parse_ok": snapshot_parse_ok,
        "payload_has_location_summary_gpt": payload_has_location_summary_gpt,
        "payload_has_meal_photos_raw": payload_has_meal_photos_raw,
        "summary_location_summary_present": bool(location_summary),
        "summary_meal_photos_count": meal_photos_count,
        "daily_log_duplicate_detected": duplicate_detected,
        "daily_log_duplicate_count": duplicate_count,
        "daily_log_canonical_page_id": duplicate_info.get("canonical_page_id"),
        "daily_log_duplicate_page_ids_count": len(duplicate_info.get("duplicate_page_ids") or []),
        "daily_log_duplicate_merged_fields": duplicate_merged_fields,
        "daily_log_duplicate_merge_completed": duplicate_merge_completed,
        "daily_log_duplicate_has_location_summary": duplicate_has_location_summary,
        "daily_log_duplicate_has_meal_photos": duplicate_has_meal_photos,
        "health_status": health_status,
        "health_completeness": health_completeness,
        "health_available_fields": health_available_fields,
        "today_sleep_status": today_sleep_status,
        "expense_f_status": expense_f_status,
        "f_risk_status": f_risk_status,
        "f_risk_state_read_ok": f_risk_state_read_ok,
        "f_risk_fallback_used": bool(f_risk_state.get("fallback_used")) if f_risk_state else False,
    }
    return _finalize(target_date, run_id, run_url, issues, metrics, sections)


def _finalize(target_date: str, run_id: str, run_url: str, issues: list[dict[str, object]], metrics: Mapping[str, object], sections: Mapping[str, object]) -> dict[str, object]:
    error_count = sum(1 for issue in issues if issue.get("severity") == "error")
    warning_count = sum(1 for issue in issues if issue.get("severity") == "warning")
    status = "fail" if error_count else "warning" if warning_count else "pass"
    return {
        "status": status,
        "target_date": target_date,
        "run_id": run_id,
        "run_url": run_url,
        "error_count": error_count,
        "warning_count": warning_count,
        "issues": issues,
        "metrics": dict(metrics),
        "section_presence": dict(sections),
        "privacy": {"full_mail_body_saved": False, "default_body_artifacts": "disabled"},
    }


def build_markdown_report(report: Mapping[str, object]) -> str:
    lines = [
        f"# Daily mail quality report - {report.get('target_date') or 'unknown'}",
        "",
        f"- Status: `{report.get('status')}`",
        f"- Errors: `{report.get('error_count', 0)}`",
        f"- Warnings: `{report.get('warning_count', 0)}`",
        f"- Run ID: `{report.get('run_id') or ''}`",
    ]
    if report.get("run_url"):
        lines.append(f"- Run URL: {report.get('run_url')}")
    lines.extend(["", "## Metrics", ""])
    metrics = report.get("metrics") if isinstance(report.get("metrics"), Mapping) else {}
    for key, value in sorted(metrics.items()):
        lines.append(f"- `{key}`: `{value}`")
    lines.extend(["", "## Section presence", ""])
    sections = report.get("section_presence") if isinstance(report.get("section_presence"), Mapping) else {}
    for key, value in sorted(sections.items()):
        lines.append(f"- `{key}`: `{value}`")
    lines.extend(["", "## Issues", ""])
    issues = report.get("issues") if isinstance(report.get("issues"), list) else []
    if issues:
        for issue in issues:
            if not isinstance(issue, Mapping):
                continue
            lines.extend([
                f"### `{issue.get('code')}` ({issue.get('severity')})",
                "",
                str(issue.get("message") or ""),
                "",
            ])
            suggestion = str(issue.get("suggestion") or "").strip()
            if suggestion:
                lines.extend([f"Suggested fix: {suggestion}", ""])
    else:
        lines.append("No issues detected.")
    lines.extend(["", "## Privacy", "", "Full mail body is not saved by default."])
    return "\n".join(lines).rstrip() + "\n"


def write_quality_artifacts(report: Mapping[str, object], *, artifact_dir: str | Path) -> None:
    output_dir = Path(artifact_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "quality_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    (output_dir / "quality_report.md").write_text(build_markdown_report(report), encoding="utf-8")
