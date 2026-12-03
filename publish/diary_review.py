from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from publish.read_daily_log import DailyLogSummary


_REVIEW_FIELDS = (
    ("活動要約（既存）", "活動の記録"),
    ("完了に変更したタスク", "完了に変更したタスク"),
    ("取りやめたタスク", "取りやめたタスク"),
    ("位置要約（既存）", "移動・滞在の要約"),
    ("学習時間", "学習時間"),
    ("運動の種目", "運動の種目"),
)


def diary_review_details(summary: DailyLogSummary) -> str:
    try:
        evidence = json.loads(getattr(summary, "diary_evidence_json", None) or "{}")
    except (ValueError, TypeError):
        return ""
    if not isinstance(evidence, dict) or evidence.get("target_date") != getattr(summary, "target_date", None):
        return ""
    if evidence.get("source_page_id") and evidence["source_page_id"] != getattr(summary, "page_id", None):
        return ""
    if evidence.get("coverage_in_body") is True:
        return ""
    records = evidence.get("supplemental_records")
    if not isinstance(records, dict):
        return ""

    diary = getattr(summary, "diary", None) or ""
    details = []
    for key, label in _REVIEW_FIELDS:
        value = records.get(key)
        if isinstance(value, str) and (detail := value.strip()) and detail not in diary:
            details.append(f"・{label}　{detail}")
    return "\n".join(details)
