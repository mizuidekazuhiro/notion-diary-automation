"""Notion expense-date contract shared by diary and F aggregation."""
import logging
import math
import os
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

JST = ZoneInfo("Asia/Tokyo")
LOGGER = logging.getLogger(__name__)


def is_income(properties):
    """A positive Income identifies a non-expense even if F was checked."""
    value = (properties.get("Income") or {}).get("number")
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def day_start_hour() -> int:
    raw = os.getenv("EXPENSES_DAY_START_HOUR", os.getenv("CANONICAL_DAY_BOUNDARY_HOUR", "5"))
    if not re.fullmatch(r"[0-9]{1,2}", raw) or int(raw) > 23:
        raise ValueError("expense_day_start_hour_invalid")
    return int(raw)


def resolve_expense_date(page, hour, date_prop="Date", received_prop="Received At", *, log_fallback=True):
    props = page.get("properties", {})
    selected = {}
    source = "created_time"
    for property_name in (date_prop, received_prop):
        value = (props.get(property_name) or {}).get("date") or {}
        if value.get("start"):
            selected = value
            source = property_name
            break
    raw = selected.get("start") or page.get("created_time")
    if not raw:
        return None
    try:
        date_only = len(raw) == 10
        if date_only:
            day = date.fromisoformat(raw)
            instant = datetime.combine(day, time(hour), JST)
        else:
            instant = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=ZoneInfo(selected.get("time_zone") or "Asia/Tokyo"))
            instant = instant.astimezone(JST)
            day = (instant - timedelta(hours=hour)).date()
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return None
    if log_fallback and source != date_prop:
        reason = "date_missing" if source == received_prop else "date_and_received_at_missing"
        LOGGER.info("expense_date_fallback source=%s reason=%s", source, reason)
    return day.isoformat(), instant, date_only, source


def expense_date_filter(start, end, hour, date_prop="Date", received_prop="Received At"):
    start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    clauses, missing = [], []
    for prop in (date_prop, received_prop):
        if not prop:
            continue
        clauses.append({"and": [
            *missing,
            {"property": prop, "date": {"on_or_after": (start_day - timedelta(days=1)).isoformat()}},
            {"property": prop, "date": {"before": (end_day + timedelta(days=1)).isoformat()}},
        ]})
        missing.append({"property": prop, "date": {"is_empty": True}})
    clauses.append({"and": [
        *missing,
        {"timestamp": "created_time", "created_time": {"on_or_after": datetime.combine(start_day, time(hour), JST).isoformat()}},
        {"timestamp": "created_time", "created_time": {"before": datetime.combine(end_day, time(hour), JST).isoformat()}},
    ]})
    return {"or": clauses}
