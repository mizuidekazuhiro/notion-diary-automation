from __future__ import annotations

import os
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

import requests

from scripts.expense_date import JST, day_start_hour, expense_date_filter, is_income, resolve_expense_date

NOTION_VERSION = "2022-06-28"


@dataclass(frozen=True)
class ExpenseFAggregate:
    available: bool
    count: int
    total: float
    merchants: list[str]
    first_time: Optional[str]
    last_time: Optional[str]
    data_status: str
    debug_summary: dict[str, Any]
    skip_reason: Optional[str] = None
    currency_totals: dict[str, float] = field(default_factory=dict)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token, "Notion-Version": NOTION_VERSION}


def _sanitize_error_text(value: object, *, limit: int = 300) -> str:
    """Public diagnostics must not echo input-dependent upstream messages."""
    return type(value).__name__ if isinstance(value, BaseException) else "upstream_error_details_redacted"


def _notion_error_summary(response: requests.Response, *, filter_strategy: str) -> dict[str, Any]:
    body: Any = {}
    notion_code: Optional[str] = None
    response_message = "Notion request failed"
    try:
        body = response.json()
        if isinstance(body, dict):
            code = str(body.get("code") or "")
            notion_code = code if code in {"validation_error", "rate_limited", "unauthorized", "restricted_resource", "object_not_found", "conflict_error", "internal_server_error", "service_unavailable"} else "upstream_error"
            response_message = _sanitize_error_text(body.get("message")) or response_message
    except (ValueError, TypeError):
        response_message = "Notion returned a non-JSON error response"
    return {
        "request_id": (str(body.get("request_id")) if isinstance(body, dict) and re.fullmatch(r"[a-fA-F0-9-]{16,64}", str(body.get("request_id") or "")) else None),
        "http_status": response.status_code,
        "status": response.status_code,  # backwards-compatible debug key
        "notion_error_code": notion_code,
        "exception_class": "HTTPError",
        "query_exception_class": "HTTPError",
        "response_message": response_message,
        "query_exception_message": response_message,
        "filter_strategy": filter_strategy,
    }


def aggregate_daily_expense_f(target_date: str) -> ExpenseFAggregate:
    return aggregate_expense_f_for_dates([target_date]).get(
        target_date,
        ExpenseFAggregate(False, 0, 0.0, [], None, None, "query_failed", {"reason": "target_date_not_found"}, "expenses_data_unavailable"),
    )


def _env_or_none(key: str) -> Optional[str]:
    value = os.getenv(key, "").strip()
    return value or None


def _resolve_prop_name(*, env_value: Optional[str], aliases: list[str], schema: dict[str, Any]) -> tuple[Optional[str], dict[str, Any]]:
    if env_value:
        return env_value, {"source": "env", "value": env_value, "resolved": True}
    lower_aliases = {x.lower() for x in aliases}
    for prop_name in schema.keys():
        if prop_name.lower() in lower_aliases:
            return prop_name, {"source": "schema_alias", "value": prop_name, "resolved": True}
    return None, {"source": "schema_alias", "value": None, "resolved": False, "aliases": aliases}


def _is_date_prop(schema: dict[str, Any], prop_name: Optional[str]) -> bool:
    if not prop_name:
        return False
    prop = schema.get(prop_name)
    return isinstance(prop, dict) and prop.get("type") == "date"


def _fetch_schema(*, token: str, db_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        resp = requests.get(
            f"https://api.notion.com/v1/databases/{db_id}",
            headers=_auth_header(token),
            timeout=20,
        )
        if resp.status_code >= 400:
            return {}, {"ok": False, "status_code": resp.status_code, "reason": "schema_fetch_failed"}
        payload = resp.json()
        props = payload.get("properties") if isinstance(payload, dict) else {}
        return props if isinstance(props, dict) else {}, {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {}, {"ok": False, "reason": "schema_fetch_exception", "error": str(exc)}


def aggregate_expense_f_for_dates(target_dates: list[str]) -> dict[str, ExpenseFAggregate]:
    if not target_dates:
        return {}
    token = os.getenv("NOTION_TOKEN", "").strip()
    db_id = os.getenv("EXPENSES_DB_ID", "").strip()
    if not token or not db_id:
        unavailable = ExpenseFAggregate(False, 0, 0.0, [], None, None, "query_failed", {"reason": "missing_env", "missing": [k for k, v in {"NOTION_TOKEN": token, "EXPENSES_DB_ID": db_id}.items() if not v]}, "expenses_data_unavailable")
        return {d: unavailable for d in target_dates}

    schema, schema_debug = _fetch_schema(token=token, db_id=db_id)
    resolved_props = {
        "f": _resolve_prop_name(env_value=_env_or_none("EXPENSE_F_PROP"), aliases=["F", "f", "F判定"], schema=schema),
        "merchant": _resolve_prop_name(env_value=_env_or_none("EXPENSE_MERCHANT_PROP"), aliases=["Merchant", "店名", "支出先"], schema=schema),
        "amount": _resolve_prop_name(env_value=_env_or_none("EXPENSE_AMOUNT_PROP"), aliases=["Amount", "金額"], schema=schema),
        "currency": _resolve_prop_name(env_value=_env_or_none("EXPENSE_CURRENCY_PROP"), aliases=["Currency", "通貨"], schema=schema),
        "category": _resolve_prop_name(env_value=_env_or_none("EXPENSE_CATEGORY_PROP"), aliases=["Category", "カテゴリ", "費目"], schema=schema),
        "date": _resolve_prop_name(env_value=_env_or_none("EXPENSE_DATE_PROP"), aliases=["Date", "日付"], schema=schema),
        "received_at": _resolve_prop_name(env_value=_env_or_none("EXPENSE_RECEIVED_AT_PROP"), aliases=["Received At", "受領日時", "Timestamp"], schema=schema),
    }
    names = {k: v[0] for k, v in resolved_props.items()}
    unresolved = [k for k in ["f", "merchant", "amount"] if not names.get(k)]
    if unresolved:
        unavailable = ExpenseFAggregate(False, 0, 0.0, [], None, None, "schema_unresolved", {"schema_fetch": schema_debug, "resolved_props": {k: {"resolved_name": v[0], **v[1]} for k, v in resolved_props.items()}, "unresolved_required": unresolved}, "expenses_data_unavailable")
        return {d: unavailable for d in target_dates}

    target_set = set(target_dates)
    hour = day_start_hour()
    start = date.fromisoformat(min(target_set))
    end = date.fromisoformat(max(target_set)) + timedelta(days=1)
    start_day = datetime.combine(start, time(hour), JST)
    end_day = datetime.combine(end, time(hour), JST)
    date_prop = names["date"] if _is_date_prop(schema, names["date"]) else None
    received_prop = names["received_at"] if _is_date_prop(schema, names["received_at"]) else None
    filter_strategy = "date_precedence"
    date_filter = expense_date_filter(start.isoformat(), end.isoformat(), hour, date_prop, received_prop)
    family_prop = _resolve_prop_name(env_value=_env_or_none("EXPENSE_FAMILY_CARD_PROP"), aliases=["FamilyCard"], schema=schema)[0]
    checks = [{"property": names["f"], "checkbox": {"equals": True}}]
    if family_prop:
        checks.append({"property": family_prop, "checkbox": {"equals": False}})
    filter_payload = {"or": [{"and": [*checks, *clause["and"]]} for clause in date_filter["or"]]}
    payload = {"filter": filter_payload, "page_size": 100}

    try:
        pages: list[dict[str, Any]] = []
        cursor = None
        cursors = set()
        while True:
            body = dict(payload)
            if cursor:
                body["start_cursor"] = cursor
            post_headers = _auth_header(token)
            post_headers["Content-Type"] = "application/json"
            resp = requests.post(
                f"https://api.notion.com/v1/databases/{db_id}/query",
                headers=post_headers,
                json=body,
                timeout=20,
            )
            if resp.status_code >= 400:
                error_summary = _notion_error_summary(resp, filter_strategy=filter_strategy)
                logging.warning(
                    "expense_f_query_failed http_status=%s notion_error_code=%s exception_class=%s response_message=%s filter_strategy=%s",
                    error_summary["http_status"],
                    error_summary["notion_error_code"],
                    error_summary["exception_class"],
                    error_summary["response_message"],
                    error_summary["filter_strategy"],
                )
                unavailable = ExpenseFAggregate(False, 0, 0.0, [], None, None, "query_failed", {**error_summary, "resolved_props": {k: {"resolved_name": v[0], **v[1]} for k, v in resolved_props.items()}}, "expenses_data_unavailable")
                return {d: unavailable for d in target_dates}
            data = resp.json()
            pages.extend(data.get("results", []))
            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")
            if not cursor or cursor in cursors:
                raise ValueError("invalid_pagination")
            cursors.add(cursor)

        pages = [page for page in pages if not is_income(page.get("properties", {}))]
        grouped = {d: {"currency_totals": {}, "merchants": [], "times": [], "count": 0} for d in target_set}
        seen = set()
        for page in pages:
            page_id = page.get("id")
            if page_id in seen or page.get("archived") or page.get("in_trash"):
                continue
            if page_id:
                seen.add(page_id)
            props = page.get("properties", {})
            if not (props.get(names["f"]) or {}).get("checkbox", False):
                continue
            if (props.get(family_prop) or {}).get("checkbox", False):
                continue
            attribution = resolve_expense_date(page, hour, date_prop, received_prop)
            if attribution is None:
                continue
            day_key, instant, date_only, _ = attribution
            if day_key not in grouped:
                continue
            amount = _parse_number(props.get(names["amount"])) or 0.0
            currency = _parse_rich_text(props.get(names["currency"])) if names.get("currency") else None
            currency = (currency or "JPY").strip().upper() or "JPY"
            grouped[day_key]["count"] += 1
            currency_totals = grouped[day_key]["currency_totals"]
            currency_totals[currency] = float(currency_totals.get(currency, 0.0)) + amount
            grouped[day_key]["merchants"].append(_parse_rich_text(props.get(names["merchant"])) or "Unknown")
            if not date_only:
                grouped[day_key]["times"].append(instant.isoformat())

        result: dict[str, ExpenseFAggregate] = {}
        for target_date in target_dates:
            row = grouped.get(target_date, {"count": 0, "currency_totals": {}, "merchants": [], "times": []})
            times = sorted([t for t in row["times"] if t])
            count_value = int(row["count"])
            status = "ok" if count_value > 0 else "no_results"
            currency_totals = {
                str(currency): round(float(amount), 2)
                for currency, amount in sorted(row["currency_totals"].items())
            }
            # Backward compatibility: `total` has historically been consumed as JPY
            # and rendered with a hard-coded yen suffix. Never mix foreign currencies
            # into that number. Foreign amounts remain available in currency_totals.
            jpy_total = round(float(currency_totals.get("JPY", 0.0)), 2)
            result[target_date] = ExpenseFAggregate(
                available=True,
                count=count_value,
                total=jpy_total,
                merchants=sorted({m for m in row["merchants"] if m}),
                first_time=times[0] if times else None,
                last_time=times[-1] if times else None,
                data_status=status,
                debug_summary={
                    "resolved_props": {k: {"resolved_name": v[0], **v[1]} for k, v in resolved_props.items()},
                    "date_source_precedence": ["Date", "Received At", "created_time"],
                    "date_window_start": start_day.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "date_window_end": end_day.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "filter_strategy": filter_strategy,
                    "query_exception_class": None,
                    "query_exception_message": None,
                    "matched_count": count_value,
                    "total_amount": jpy_total,
                    "currency_totals": currency_totals,
                    "currency_prop_present": bool(names.get("currency")),
                    "mixed_currency": len(currency_totals) > 1,
                    "all_rows": len(pages),
                    "schema_fetch": schema_debug,
                },
                currency_totals=currency_totals,
            )
        return result
    except Exception as exc:  # noqa: BLE001
        message = _sanitize_error_text(exc)
        logging.warning(
            "expense_f_query_failed http_status=%s notion_error_code=%s exception_class=%s response_message=%s filter_strategy=%s",
            None,
            None,
            exc.__class__.__name__,
            message,
            filter_strategy,
        )
        unavailable = ExpenseFAggregate(False, 0, 0.0, [], None, None, "query_failed", {"http_status": None, "notion_error_code": None, "exception_class": exc.__class__.__name__, "response_message": message, "query_exception_class": exc.__class__.__name__, "query_exception_message": message, "filter_strategy": filter_strategy, "resolved_props": {k: {"resolved_name": v[0], **v[1]} for k, v in resolved_props.items()}}, "expenses_data_unavailable")
        return {d: unavailable for d in target_dates}


def _parse_rich_text(prop: dict[str, Any] | None) -> Optional[str]:
    if not prop:
        return None
    ptype = prop.get("type")
    if ptype == "title":
        text = "".join(x.get("plain_text", "") for x in prop.get("title", []))
        return text.strip() or None
    if ptype == "rich_text":
        text = "".join(x.get("plain_text", "") for x in prop.get("rich_text", []))
        return text.strip() or None
    if ptype == "select":
        sel = prop.get("select")
        return (sel or {}).get("name")
    return None


def _parse_number(prop: dict[str, Any] | None) -> Optional[float]:
    if prop and prop.get("type") == "number":
        n = prop.get("number")
        return float(n) if n is not None else None
    return None
