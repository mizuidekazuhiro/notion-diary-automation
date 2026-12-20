from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Mapping, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from ingest.http_client import fetch_json
from scripts.sleep_utils import format_sleep_duration_text, resolve_sleep_duration_minutes
from scripts.weather_client import build_weather_summary


def _safe_text(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _safe_float(value: object) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: object) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_bool(value: object) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    return None


def _safe_string_list(value: object) -> List[str]:
    if not isinstance(value, list):
        return []
    items: List[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        stripped = item.strip()
        if stripped:
            items.append(stripped)
    return items


def _safe_mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _normalize_property_key(name: str) -> str:
    return "".join(ch for ch in name.strip().lower() if ch not in {" ", "_", "-"})


DAILY_LOG_SLEEP_PROPERTY_ALIASES = {
    "sleep_start": ("Sleep Start",),
    "sleep_end": ("Sleep End",),
    "sleep_duration_min": ("Sleep Duration",),
    "sleep_score": ("Sleep Score",),
    "sleep_source": ("Sleep Source",),
    "sleep_heart_rate": ("Sleep Heart Rate",),
    "deep_duration_min": ("Deep Duration",),
    "rem_duration_min": ("REM Duration",),
    "readiness_stars": ("Readiness Stars",),
    "readiness_hrv": ("Readiness HRV",),
    "readiness_bpm": ("Readiness BPM",),
    "baseline_hrv": ("Baseline HRV",),
    "baseline_waking_bpm": ("Baseline Waking BPM",),
    "sleep_analysis_jp": ("Sleep Analysis JP", "Sleep Analysis"),
    "today_condition_forecast_jp": ("Today Condition Forecast JP", "Today Condition Forecast"),
}


def _get_case_insensitive_value(payload: Mapping[str, Any], *candidate_keys: str) -> object:
    normalized_payload: dict[str, list[str]] = {}
    for key in payload.keys():
        if not isinstance(key, str):
            continue
        normalized_payload.setdefault(_normalize_property_key(key), []).append(key)

    for candidate in candidate_keys:
        if candidate in payload:
            return payload[candidate]
        matches = normalized_payload.get(_normalize_property_key(candidate), [])
        if len(matches) > 1:
            return None
        if len(matches) == 1:
            return payload.get(matches[0])
    return None


def _get_sleep_value(payload: Mapping[str, Any], internal_name: str) -> object:
    aliases: Iterable[str] = DAILY_LOG_SLEEP_PROPERTY_ALIASES.get(internal_name, ())
    candidates = [internal_name, *aliases]
    return _get_case_insensitive_value(payload, *candidates)


def _get_weather_summary_value(payload: Mapping[str, Any]) -> Optional[str]:
    for key in ("Weather Summary", "weather_summary"):
        value = _safe_text(_get_case_insensitive_value(payload, key))
        if value:
            return value
    fallback_legacy = _safe_text(_get_case_insensitive_value(payload, "Weather", "weather"))
    if fallback_legacy:
        return fallback_legacy
    return build_weather_summary(
        weather_code=_safe_int(_get_case_insensitive_value(payload, "Weather Code", "weather_code")),
        temp_max_c=_safe_float(_get_case_insensitive_value(payload, "Weather Temp Max C", "weather_temp_max_c")),
        temp_min_c=_safe_float(_get_case_insensitive_value(payload, "Weather Temp Min C", "weather_temp_min_c")),
        precip_probability_max=_safe_float(
            _get_case_insensitive_value(
                payload,
                "Weather Precip Probability Max",
                "weather_precip_probability_max",
            )
        ),
    )


def _get_weather_label_value(payload: Mapping[str, Any]) -> Optional[str]:
    return _safe_text(_get_case_insensitive_value(payload, "Weather", "weather"))


def _resolve_location_summary(payload: Mapping[str, Any]) -> tuple[Optional[str], str]:
    gpt_value = _safe_text(payload.get("Location summary (GPT)")) or _safe_text(
        _get_case_insensitive_value(payload, "Location summary (GPT)")
    )
    if gpt_value:
        return gpt_value, "location_summary_gpt"
    legacy_value = _safe_text(payload.get("Location summary"))
    if legacy_value:
        return legacy_value, "location_summary_legacy"
    snake_value = _safe_text(payload.get("location_summary"))
    if snake_value:
        return snake_value, "location_summary_payload"
    return None, "empty"


def _normalize_dropbox_raw_url(url: str) -> str:
    if "dropbox.com" not in url:
        return url
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    filtered = [(k, v) for k, v in pairs if k.lower() not in {"dl", "raw"}]
    filtered.append(("raw", "1"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered, doseq=True), parts.fragment))


def _is_notion_internal_photo_url(url: str) -> bool:
    lowered = url.lower()
    return "notion" in lowered and ("permissionrecord" in lowered or "signed" in lowered)


def _extract_photo_url(entry: object) -> Optional[str]:
    def _decode_file_payload(file_url: str) -> Optional[str]:
        encoded_payload = file_url[len("file://"):].strip()
        if not encoded_payload:
            return None
        decoded = unquote(encoded_payload)
        try:
            payload = json.loads(decoded)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, Mapping):
            return None
        nested_external = payload.get("external")
        if isinstance(nested_external, Mapping):
            external_url = nested_external.get("url")
            if isinstance(external_url, str):
                return external_url
        for key in ("source", "url", "external_url", "source_url"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
        return None

    if isinstance(entry, str):
        raw = entry.strip()
        if not raw:
            return None
        if raw.startswith("file://"):
            decoded_candidate = _decode_file_payload(raw)
            if not decoded_candidate:
                return None
            raw = decoded_candidate.strip()
        if _is_notion_internal_photo_url(raw):
            return None
        if raw.startswith("http://") or raw.startswith("https://"):
            return _normalize_dropbox_raw_url(raw)
        return None
    if not isinstance(entry, Mapping):
        return None
    nested_external = entry.get("external")
    nested_file = entry.get("file")
    candidates = [
        nested_external.get("url") if isinstance(nested_external, Mapping) else None,
        nested_file.get("url") if isinstance(nested_file, Mapping) else None,
        entry.get("external_url"),
        entry.get("url"),
        entry.get("external"),
        entry.get("source_url"),
        entry.get("name"),
    ]
    for item in candidates:
        if not isinstance(item, str):
            continue
        resolved = _extract_photo_url(item)
        if resolved:
            return resolved
    return None


def _resolve_meal_photos(payload: Mapping[str, Any]) -> tuple[List[str], int]:
    raw_value = _get_case_insensitive_value(payload, "meal_photos", "Meal Photos")
    if not isinstance(raw_value, list):
        return [], 0
    resolved: List[str] = []
    failed_count = 0
    for item in raw_value:
        url = _extract_photo_url(item)
        if url:
            resolved.append(url)
        else:
            failed_count += 1
    return resolved, failed_count


@dataclass(frozen=True)
class ExpenseItem:
    title: str
    amount: float
    url: str
    occurred_at: Optional[str] = None
    received_at: Optional[str] = None


@dataclass(frozen=True)
class ExpenseSummary:
    total: float
    count: int
    top: List[ExpenseItem]
    remaining: int
    items: List[ExpenseItem] = field(default_factory=list)


@dataclass(frozen=True)
class DoneTaskDetail:
    title: str
    done_date: Optional[str]
    event_date: Optional[str]


@dataclass(frozen=True)
class DailyLogSummary:
    target_date: str
    date: Optional[str]
    target_date_value: Optional[str]
    page_id: str
    title: str
    summary_text: str
    summary_html: str
    mail_id: str
    source: Optional[str]
    diary: Optional[str]
    meal_summary: Optional[str]
    meal_photos: List[str]
    place: Optional[str]
    activity_summary: Optional[str]
    done_count: Optional[int]
    done_tasks: List[str]
    done_tasks_detail: List[DoneTaskDetail]
    drop_count: Optional[int]
    drop_tasks: List[str]
    kcal: Optional[float]
    protein: Optional[float]
    fat: Optional[float]
    carb: Optional[float]
    expenses_total: Optional[float]
    expenses: ExpenseSummary
    location_summary: Optional[str]
    mood: Optional[str]
    notes: Optional[str]
    weight: Optional[float]
    sleep_start: Optional[str]
    sleep_end: Optional[str]
    sleep_duration_min: Optional[float]
    resolved_sleep_duration_min: Optional[float]
    resolved_sleep_duration_hours: Optional[float]
    resolved_sleep_duration_text: Optional[str]
    sleep_duration_source: str
    sleep_score: Optional[float]
    sleep_source: Optional[str]
    readiness_stars: Optional[float]
    readiness_hrv: Optional[float]
    readiness_bpm: Optional[float]
    baseline_hrv: Optional[float]
    baseline_waking_bpm: Optional[float]
    sleep_heart_rate: Optional[float]
    deep_duration_min: Optional[float]
    rem_duration_min: Optional[float]
    sleep_analysis_jp: Optional[str]
    today_condition_forecast_jp: Optional[str]
    today_advice: Optional[str]
    meal_photo_source_extraction_failed_count: Optional[int] = None
    location_summary_source: Optional[str] = None
    study_minutes: Optional[float] = None
    study_sessions: Optional[int] = None
    study_last_used_at: Optional[str] = None
    workout_done: Optional[bool] = None
    workout_sessions: Optional[int] = None
    workout_gym: Optional[str] = None
    workout_duration_min: Optional[float] = None
    workout_sets: Optional[int] = None
    workout_volume_kg: Optional[float] = None
    workout_calories: Optional[float] = None
    workout_exercises: Optional[str] = None
    workout_summary: Optional[str] = None
    diary_input_hash: Optional[str] = None
    today_advice_input_hash: Optional[str] = None
    diary_generated_at: Optional[str] = None
    today_advice_generated_at: Optional[str] = None
    page_url: Optional[str] = None
    diary_notification_sent: Optional[bool] = None
    diary_notification_hash: Optional[str] = None
    diary_notification_sent_at: Optional[str] = None
    diary_notification_version: Optional[int] = None
    weather_location: Optional[str] = None
    weather_summary: Optional[str] = None
    weather_label: Optional[str] = None
    weather_temp_max_c: Optional[float] = None
    weather_temp_min_c: Optional[float] = None
    weather_precip_probability_max: Optional[float] = None
    weather_code: Optional[int] = None
    weather_retrieved_at: Optional[str] = None
    weather_input_hash: Optional[str] = None
    weather_generated_at: Optional[str] = None
    expense_f_count: Optional[int] = None
    expense_f_total: Optional[float] = None
    expense_f_merchants: Optional[str] = None
    expense_f_categories: Optional[str] = None
    expense_f_first_time: Optional[str] = None
    expense_f_last_time: Optional[str] = None
    expense_f_data_status: Optional[str] = None
    f_risk_alert: Optional[str] = None
    f_risk_score: Optional[float] = None
    f_risk_reason: Optional[str] = None
    f_risk_matched_patterns: Optional[str] = None
    f_risk_input_hash: Optional[str] = None
    f_risk_generated_at: Optional[str] = None
    notes_label_input_hash: Optional[str] = None
    notes_label_generated_at: Optional[str] = None
    notes_label_model: Optional[str] = None
    notes_sentiment_label: Optional[str] = None
    notes_sentiment_score: Optional[float] = None
    notes_stress_flag: Optional[bool] = None
    notes_fatigue_flag: Optional[bool] = None
    notes_social_load_flag: Optional[bool] = None
    notes_sleep_issue_flag: Optional[bool] = None
    notes_flags_json: Optional[str] = None
    notes_tags_json: Optional[str] = None
    mail_input_hash: Optional[str] = None
    mail_input_snapshot_json: Optional[str] = None
    mail_sent_at: Optional[str] = None
    mail_version: Optional[int] = None
    raw_payload_keys: List[str] = field(default_factory=list)
    payload_has_location_summary_gpt: bool = False
    payload_has_meal_photos_raw: bool = False
    duplicate_info: Mapping[str, Any] = field(default_factory=dict)
    generation_metadata: Optional[str] = None
    data_status_json: Optional[str] = None
    location_evidence_json: Optional[str] = None
    diary_evidence_json: Optional[str] = None
    meal_pfc_managed: bool = False


def read_daily_log(
    *, daily_log_read_url: str, target_date: str, bearer_token: Optional[str]
) -> Optional[DailyLogSummary]:
    url = f"{daily_log_read_url}?{urlencode({'date': target_date})}"
    payload = fetch_json(url, bearer_token)
    return parse_daily_log_payload(payload, target_date=target_date)


def _parse_expense_items(raw_items: object) -> list[ExpenseItem]:
    if not isinstance(raw_items, list):
        return []
    return [
        ExpenseItem(
            title=str(item.get("title") or ""),
            amount=float(item.get("amount") or 0),
            url=str(item.get("url") or ""),
            occurred_at=_safe_text(item.get("occurred_at")),
            received_at=_safe_text(item.get("received_at")),
        )
        for item in raw_items if isinstance(item, dict)
    ]


def parse_daily_log_payload(payload: Mapping[str, Any], *, target_date: str) -> Optional[DailyLogSummary]:
    if not payload.get("found"):
        return None

    expenses_payload = _safe_mapping(payload.get("expenses") if isinstance(payload, Mapping) else None)

    done_tasks_detail_payload = payload.get("done_tasks_detail", []) or []
    done_tasks_detail: List[DoneTaskDetail] = []
    if isinstance(done_tasks_detail_payload, list):
        for item in done_tasks_detail_payload:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            done_tasks_detail.append(
                DoneTaskDetail(
                    title=title,
                    done_date=item.get("done_date"),
                    event_date=item.get("event_date"),
                )
            )

    expenses_summary = ExpenseSummary(
        total=float(expenses_payload.get("total") or 0),
        count=int(expenses_payload.get("count") or 0),
        top=_parse_expense_items(expenses_payload.get("top")),
        remaining=int(expenses_payload.get("remaining") or 0),
        items=_parse_expense_items(expenses_payload.get("items")),
    )

    location_summary, location_summary_source = _resolve_location_summary(payload)
    meal_photos, meal_photo_source_extraction_failed_count = _resolve_meal_photos(payload)
    strict_optional_sections = (os.getenv("DAILY_MAIL_STRICT_OPTIONAL_SECTIONS", "false").strip().lower() == "true")
    payload_keys = sorted([str(key) for key in payload.keys() if isinstance(key, str)])
    payload_has_location_summary_gpt = bool(_safe_text(_get_case_insensitive_value(payload, "Location summary (GPT)")))
    raw_meal_photos = _get_case_insensitive_value(payload, "Meal Photos", "meal_photos")
    payload_has_meal_photos_raw = isinstance(raw_meal_photos, list) and bool(raw_meal_photos)
    if payload_has_location_summary_gpt and not location_summary:
        print("WARNING read_daily_log location_summary_mapping_missing")
    if payload_has_meal_photos_raw and not meal_photos:
        print("WARNING read_daily_log meal_photos_mapping_missing")
    strict_violations: list[str] = []
    if payload_has_location_summary_gpt and not location_summary:
        strict_violations.append("location_summary_mapping_missing")
    if payload_has_meal_photos_raw and not meal_photos:
        strict_violations.append("meal_photos_mapping_missing")
    if strict_optional_sections and strict_violations:
        raise RuntimeError(
            "Daily mail strict optional sections violation: "
            + ", ".join(strict_violations)
        )
    sleep_start = _safe_text(_get_sleep_value(payload, "sleep_start"))
    sleep_end = _safe_text(_get_sleep_value(payload, "sleep_end"))
    raw_sleep_duration_min = _safe_float(_get_sleep_value(payload, "sleep_duration_min"))
    resolved_sleep = resolve_sleep_duration_minutes(sleep_start, sleep_end, raw_sleep_duration_min)
    resolved_sleep_duration_min = resolved_sleep.resolved_sleep_duration_min
    resolved_sleep_duration_hours = (round(resolved_sleep_duration_min / 60.0, 2) if resolved_sleep_duration_min is not None else None)
    resolved_sleep_duration_text = format_sleep_duration_text(resolved_sleep_duration_min)

    from scripts.data_status import mask_unavailable_summary
    return mask_unavailable_summary(DailyLogSummary(
        target_date=_safe_text(payload.get("target_date")) or target_date,
        date=_safe_text(payload.get("date")),
        target_date_value=_safe_text(payload.get("target_date_value")),
        page_id=_safe_text(payload.get("page_id")) or "",
        title=_safe_text(payload.get("title")) or "",
        summary_text=_safe_text(payload.get("summary_text")) or "",
        summary_html=_safe_text(payload.get("summary_html")) or "",
        mail_id=_safe_text(payload.get("mail_id")) or "",
        source=_safe_text(payload.get("source")),
        diary=_safe_text(payload.get("diary")),
        meal_summary=_safe_text(payload.get("meal_summary")),
        meal_pfc_managed=payload.get("meal_pfc_managed") is True,
        meal_photos=meal_photos,
        meal_photo_source_extraction_failed_count=meal_photo_source_extraction_failed_count,
        place=_safe_text(payload.get("place")),
        activity_summary=_safe_text(payload.get("activity_summary")),
        done_count=_safe_int(payload.get("done_count")),
        done_tasks=_safe_string_list(payload.get("done_tasks")),
        done_tasks_detail=done_tasks_detail,
        drop_count=_safe_int(payload.get("drop_count")),
        drop_tasks=_safe_string_list(payload.get("drop_tasks")),
        kcal=_safe_float(payload.get("kcal")),
        protein=_safe_float(payload.get("protein")),
        fat=_safe_float(payload.get("fat")),
        carb=_safe_float(payload.get("carb")),
        expenses_total=_safe_float(payload.get("expenses_total")),
        expenses=expenses_summary,
        location_summary=location_summary,
        location_summary_source=location_summary_source,
        mood=_safe_text(payload.get("mood")),
        notes=_safe_text(payload.get("notes")),
        weight=_safe_float(payload.get("weight")),
        sleep_start=sleep_start,
        sleep_end=sleep_end,
        sleep_duration_min=raw_sleep_duration_min,
        resolved_sleep_duration_min=resolved_sleep_duration_min,
        resolved_sleep_duration_hours=resolved_sleep_duration_hours,
        resolved_sleep_duration_text=resolved_sleep_duration_text,
        sleep_duration_source=resolved_sleep.duration_source,
        sleep_score=_safe_float(_get_sleep_value(payload, "sleep_score")),
        sleep_source=_safe_text(_get_sleep_value(payload, "sleep_source")),
        readiness_stars=_safe_float(_get_sleep_value(payload, "readiness_stars")),
        readiness_hrv=_safe_float(_get_sleep_value(payload, "readiness_hrv")),
        readiness_bpm=_safe_float(_get_sleep_value(payload, "readiness_bpm")),
        baseline_hrv=_safe_float(_get_sleep_value(payload, "baseline_hrv")),
        baseline_waking_bpm=_safe_float(_get_sleep_value(payload, "baseline_waking_bpm")),
        sleep_heart_rate=_safe_float(_get_sleep_value(payload, "sleep_heart_rate")),
        deep_duration_min=_safe_float(_get_sleep_value(payload, "deep_duration_min")),
        rem_duration_min=_safe_float(_get_sleep_value(payload, "rem_duration_min")),
        sleep_analysis_jp=_safe_text(_get_sleep_value(payload, "sleep_analysis_jp")),
        today_condition_forecast_jp=_safe_text(_get_sleep_value(payload, "today_condition_forecast_jp")),
        today_advice=_safe_text(_get_case_insensitive_value(payload, "Today advice", "today_advice")),
        study_minutes=_safe_float(_get_case_insensitive_value(payload, "Study Minutes", "study_minutes")),
        study_sessions=_safe_int(_get_case_insensitive_value(payload, "Study Sessions", "study_sessions")),
        study_last_used_at=_safe_text(_get_case_insensitive_value(payload, "Study Last Used At", "study_last_used_at")),
        workout_done=_safe_bool(_get_case_insensitive_value(payload, "Workout Done", "workout_done")),
        workout_sessions=_safe_int(_get_case_insensitive_value(payload, "Workout Sessions", "workout_sessions")),
        workout_gym=_safe_text(_get_case_insensitive_value(payload, "Workout Gym", "workout_gym")),
        workout_duration_min=_safe_float(_get_case_insensitive_value(payload, "Workout Duration Min", "workout_duration_min")),
        workout_sets=_safe_int(_get_case_insensitive_value(payload, "Workout Sets", "workout_sets")),
        workout_volume_kg=_safe_float(_get_case_insensitive_value(payload, "Workout Volume Kg", "workout_volume_kg")),
        workout_calories=_safe_float(_get_case_insensitive_value(payload, "Workout Calories", "workout_calories")),
        workout_exercises=_safe_text(_get_case_insensitive_value(payload, "Workout Exercises", "workout_exercises")),
        workout_summary=_safe_text(_get_case_insensitive_value(payload, "Workout Summary", "workout_summary")),
        diary_input_hash=_safe_text(_get_case_insensitive_value(payload, "Diary Input Hash", "diary_input_hash")),
        today_advice_input_hash=_safe_text(_get_case_insensitive_value(payload, "Today Advice Input Hash", "today_advice_input_hash")),
        diary_generated_at=_safe_text(_get_case_insensitive_value(payload, "Diary Generated At", "diary_generated_at")),
        today_advice_generated_at=_safe_text(_get_case_insensitive_value(payload, "Today Advice Generated At", "today_advice_generated_at")),
        page_url=_safe_text(payload.get("page_url")),
        diary_notification_sent=_safe_bool(payload.get("diary_notification_sent")),
        diary_notification_hash=_safe_text(_get_case_insensitive_value(payload, "Diary Notification Hash", "diary_notification_hash")),
        diary_notification_sent_at=_safe_text(_get_case_insensitive_value(payload, "Diary Notification Sent At", "diary_notification_sent_at")),
        diary_notification_version=_safe_int(_get_case_insensitive_value(payload, "Diary Notification Version", "diary_notification_version")),
        weather_location=_safe_text(_get_case_insensitive_value(payload, "Weather Location", "weather_location")),
        weather_summary=_get_weather_summary_value(payload),
        weather_label=_get_weather_label_value(payload),
        weather_temp_max_c=_safe_float(_get_case_insensitive_value(payload, "Weather Temp Max C", "weather_temp_max_c")),
        weather_temp_min_c=_safe_float(_get_case_insensitive_value(payload, "Weather Temp Min C", "weather_temp_min_c")),
        weather_precip_probability_max=_safe_float(_get_case_insensitive_value(payload, "Weather Precip Probability Max", "weather_precip_probability_max")),
        weather_code=_safe_int(_get_case_insensitive_value(payload, "Weather Code", "weather_code")),
        weather_retrieved_at=_safe_text(_get_case_insensitive_value(payload, "Weather Retrieved At", "weather_retrieved_at")),
        weather_input_hash=_safe_text(_get_case_insensitive_value(payload, "Weather Input Hash", "weather_input_hash")),
        weather_generated_at=_safe_text(_get_case_insensitive_value(payload, "Weather Generated At", "weather_generated_at")),
        expense_f_count=_safe_int(_get_case_insensitive_value(payload, "Expense F Count", "expense_f_count")),
        expense_f_total=_safe_float(_get_case_insensitive_value(payload, "Expense F Total", "expense_f_total")),
        expense_f_merchants=_safe_text(_get_case_insensitive_value(payload, "Expense F Merchants", "expense_f_merchants")),
        expense_f_categories=_safe_text(_get_case_insensitive_value(payload, "Expense F Categories", "expense_f_categories")),
        expense_f_first_time=_safe_text(_get_case_insensitive_value(payload, "Expense F First Time", "expense_f_first_time")),
        expense_f_last_time=_safe_text(_get_case_insensitive_value(payload, "Expense F Last Time", "expense_f_last_time")),
        expense_f_data_status=_safe_text(_get_case_insensitive_value(payload, "Expense F Data Status", "expense_f_data_status")),
        f_risk_alert=_safe_text(_get_case_insensitive_value(payload, "F Risk Alert", "f_risk_alert")),
        f_risk_score=_safe_float(_get_case_insensitive_value(payload, "F Risk Score", "f_risk_score")),
        f_risk_reason=_safe_text(_get_case_insensitive_value(payload, "F Risk Reason", "f_risk_reason")),
        f_risk_matched_patterns=_safe_text(_get_case_insensitive_value(payload, "F Risk Matched Patterns", "f_risk_matched_patterns")),
        f_risk_input_hash=_safe_text(_get_case_insensitive_value(payload, "F Risk Input Hash", "f_risk_input_hash")),
        f_risk_generated_at=_safe_text(_get_case_insensitive_value(payload, "F Risk Generated At", "f_risk_generated_at")),
        notes_label_input_hash=_safe_text(_get_case_insensitive_value(payload, "Notes Label Input Hash", "notes_label_input_hash")),
        notes_label_generated_at=_safe_text(_get_case_insensitive_value(payload, "Notes Label Generated At", "notes_label_generated_at")),
        notes_label_model=_safe_text(_get_case_insensitive_value(payload, "Notes Label Model", "notes_label_model")),
        notes_sentiment_label=_safe_text(_get_case_insensitive_value(payload, "Notes Sentiment Label", "notes_sentiment_label")),
        notes_sentiment_score=_safe_float(_get_case_insensitive_value(payload, "Notes Sentiment Score", "notes_sentiment_score")),
        notes_stress_flag=_safe_bool(_get_case_insensitive_value(payload, "Notes Stress Flag", "notes_stress_flag")),
        notes_fatigue_flag=_safe_bool(_get_case_insensitive_value(payload, "Notes Fatigue Flag", "notes_fatigue_flag")),
        notes_social_load_flag=_safe_bool(_get_case_insensitive_value(payload, "Notes Social Load Flag", "notes_social_load_flag")),
        notes_sleep_issue_flag=_safe_bool(_get_case_insensitive_value(payload, "Notes Sleep Issue Flag", "notes_sleep_issue_flag")),
        notes_flags_json=_safe_text(_get_case_insensitive_value(payload, "Notes Flags JSON", "notes_flags_json")),
        notes_tags_json=_safe_text(_get_case_insensitive_value(payload, "Notes Tags JSON", "notes_tags_json")),
        generation_metadata=_safe_text(_get_case_insensitive_value(payload, "Generation Metadata", "generation_metadata")),
        diary_evidence_json=_safe_text(_get_case_insensitive_value(payload, "Diary Evidence JSON", "diary_evidence_json")),
        data_status_json=_safe_text(_get_case_insensitive_value(payload, "Data Status JSON", "data_status_json")),
        location_evidence_json=_safe_text(_get_case_insensitive_value(payload, "Location Evidence JSON", "location_evidence_json")),
        mail_input_hash=_safe_text(_get_case_insensitive_value(payload, "Mail Input Hash", "mail_input_hash")),
        mail_input_snapshot_json=_safe_text(_get_case_insensitive_value(payload, "Mail Input Snapshot", "mail_input_snapshot_json", "mail_input_snapshot")),
        mail_sent_at=_safe_text(_get_case_insensitive_value(payload, "Mail Sent At", "mail_sent_at")),
        mail_version=_safe_int(_get_case_insensitive_value(payload, "Mail Version", "mail_version")),
        raw_payload_keys=payload_keys,
        payload_has_location_summary_gpt=payload_has_location_summary_gpt,
        payload_has_meal_photos_raw=payload_has_meal_photos_raw,
        duplicate_info=_safe_mapping(payload.get("duplicate_info")),
    ))
