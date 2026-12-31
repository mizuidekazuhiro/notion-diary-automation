"""Audit and rebuild materialized Daily Log expense totals and relations.

The audit reads active Expenses and Daily Log pages without a lookback limit.
Application uses the normal expenses-only Worker endpoint for each changed day.
"""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests

from scripts.expense_date import day_start_hour, is_income, resolve_expense_date
from scripts.expense_f_aggregator import aggregate_expense_f_for_dates

API = "https://api.notion.com/v1"
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TITLE = re.compile(r"^Daily\s*Log\s*(?:｜|\||❘)?\s*(\d{4}-\d{2}-\d{2})$", re.I)


def property_day(page, name):
    raw = ((page["properties"].get(name) or {}).get("date") or {}).get("start") or ""
    return raw[:10] if DAY.fullmatch(raw[:10]) else None


def rich_text(prop, kind):
    return "".join(item.get("plain_text", "") for item in (prop or {}).get(kind, [])).strip()


def daily_candidates(pages, title_name):
    result = defaultdict(list)
    for page in pages:
        date = property_day(page, "Date")
        target = property_day(page, "Target Date")
        title_match = TITLE.fullmatch(rich_text(page["properties"].get(title_name), "title"))
        title_date = title_match[1] if title_match else None
        # Match the Worker's resolver. A stale title must not make one page own two days.
        day = target if target and target == title_date else date or target or title_date
        if day:
            result[day].append(page)
    return result


def canonical_page(pages, day):
    def score(page):
        props = page["properties"]
        text = lambda key: rich_text(props.get(key), "rich_text")
        return (
            property_day(page, "Date") == property_day(page, "Target Date") == day,
            any(text(k) for k in ("Diary", "Today advice", "Weather", "Mail ID")),
            bool(text("Location summary (GPT)") or text("Notes")
                 or (props.get("Meal Photos") or {}).get("files")
                 or (props.get("Mood") or {}).get("select")),
            page.get("last_edited_time", ""),
            -datetime.fromisoformat(page["created_time"].replace("Z", "+00:00")).timestamp(),
        )
    return max(pages, key=score)


class Notion:
    def __init__(self, token):
        self.http = requests.Session()
        self.http.headers.update({"Authorization": "Bearer " + token, "Notion-Version": "2022-06-28"})

    def read(self, method, path, **kwargs):
        for attempt in range(4):
            response = self.http.request(method, API + path, timeout=30, **kwargs)
            if response.status_code not in (429, 502, 503, 504) or attempt == 3:
                break
            time.sleep(min(float(response.headers.get("Retry-After", 2 ** attempt)), 15))
        if not response.ok:
            raise RuntimeError(f"notion_read_http_{response.status_code}")
        return response.json()

    def pages(self, method, path, *, params=()):
        seen = set()
        cursor = None
        page_count = 0
        while True:
            values = {"page_size": 100}
            if cursor:
                values["start_cursor"] = cursor
            if method == "POST":
                data = self.read(method, path, json=values, params=params)
            else:
                data = self.read(method, path, params=values)
            page_count += 1
            if page_count % 10 == 0:
                logging.info("expense_reconcile_query_progress pages=%s", page_count)
            yield from data["results"]
            if not data.get("has_more"):
                return
            cursor = data.get("next_cursor")
            if not cursor or cursor in seen:
                raise RuntimeError("notion_invalid_pagination")
            seen.add(cursor)

    def database(self, database_id, schema, names):
        fields = [("filter_properties", schema[name]["id"]) for name in names if name in schema]
        unique = {}
        for row in self.pages("POST", f"/databases/{database_id}/query", params=fields):
            if not row.get("archived") and not row.get("in_trash"):
                unique[row["id"]] = row
        return list(unique.values())

    def relation(self, page, name):
        prop = page["properties"].get(name) or {}
        if prop.get("has_more"):
            items = self.pages("GET", f"/pages/{page['id']}/properties/{prop['id']}")
            return sorted({item["relation"]["id"] for item in items})
        return sorted({item["id"] for item in prop.get("relation", [])})


def expense_number(value):
    import math
    return type(value) is int or type(value) is float and math.isfinite(value)


def held_expense_day(expected, relation, missing_ids):
    return (any(value is None for value in expected.values())
            or any(key.replace("-", "").lower() in missing_ids for key in relation))


def expected_expenses(pages, hour, date_prop, received_prop, amount_prop, missing_ids=None):
    days = defaultdict(dict)
    attribution = {}
    for page in pages:
        props = page["properties"]
        if page.get("archived") or page.get("in_trash") or (props.get("FamilyCard") or {}).get("checkbox"):
            continue
        if is_income(props):
            continue
        resolved = resolve_expense_date(page, hour, date_prop, received_prop)
        field = props.get(amount_prop)
        if resolved and field and not isinstance(field, dict):
            raise ValueError("invalid_expense_amount")
        amount = field.get("number") if isinstance(field, dict) else None
        if not expense_number(amount):
            if resolved and amount and not isinstance(amount, (int, float)):
                raise ValueError("invalid_expense_amount")
            amount = None
            if missing_ids is not None:
                missing_ids.add(page["id"].replace("-", "").lower())
        if not resolved:
            continue
        day, _, _, source = resolved
        created = resolve_expense_date({"created_time": page["created_time"]}, hour, None, None, log_fallback=False)
        days[day][page["id"]] = amount
        attribution[page["id"]] = {
            "date": day, "created_date": created[0] if created else None, "source": source, "amount": amount,
            "f": bool((props.get("F") or {}).get("checkbox")),
            "currency": ((props.get("Currency") or {}).get("select") or {}).get("name") or "JPY",
        }
    return days, attribution


def changes_for_day(day, expected, page, relation, total):
    ids = sorted(expected)
    amount = sum(expected.values())
    current = (page["properties"].get(total) or {}).get("number") if page else None
    if list(relation) == ids and abs((current or 0) - amount) < 1e-7:
        return None
    return {
        "date": day, "page_id": page["id"] if page else None, "before_total": current,
        "before_relation": list(relation), "after_total": amount, "after_relation": ids,
    }


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def worker_rebuild(day):
    base = urlsplit(os.environ["DAILY_LOG_UPSERT_URL"])
    if base.scheme != "https" or not base.hostname or base.username or base.password:
        raise ValueError("invalid_worker_url")
    url = urlunsplit((base.scheme, base.netloc, "/execute/api/daily_log/ingest_expenses", "", ""))
    response = requests.post(
        url, headers={"Authorization": "Bearer " + os.environ["WORKERS_BEARER_TOKEN"]},
        json={"target_date": day}, timeout=60, allow_redirects=False,
    )
    if not response.ok:
        raise RuntimeError(f"expense_worker_http_{response.status_code}")
    result = response.json()
    if not result.get("ok") or not result.get("page_id") or "expenses_page_ids" not in result:
        raise RuntimeError("expense_worker_invalid_result")
    return result


def main():
    from scripts.expense_reconcile_diagnostic import Diagnostic
    audit = Diagnostic(os.environ.get("EXPENSE_RECONCILE_DIAGNOSTIC"))
    try:
        return _main(audit)
    except BaseException as error:
        audit.failure(error)
        raise


def _main(audit):
    if os.name == "nt" and os.environ.get("GITHUB_ACTIONS") != "true":
        return _reconcile(None, audit)
    from scripts.expense_checkpoint import Batch
    batch = Batch()
    try:
        return _reconcile(batch, audit)
    except BaseException as error:
        audit.failure(error)
        raise
    finally:
        audit.step("GATE_CLOSE")
        batch.close()
        audit.step("GATE_CLOSE_RETURNED")


def _reconcile(batch, audit):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--verify-page")
    args = parser.parse_args()
    if batch is not None:
        audit.step("GATE_START")
        batch.start(args.apply)
    state = args.state_dir.resolve(strict=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(state / "expense-reconcile.log", maxBytes=262144, backupCount=2, encoding="utf-8")],
    )
    logging.info("expense_reconcile_started apply=%s", args.apply)
    token = os.environ["NOTION_TOKEN"]
    expenses_db = os.environ["EXPENSES_DB_ID"]
    diary_db = os.environ["DAILY_LOG_DB_ID"]
    date_prop = os.getenv("EXPENSE_DATE_PROP", "Date")
    received_prop = os.getenv("EXPENSE_RECEIVED_AT_PROP", "Received At")
    amount_prop = os.getenv("EXPENSE_AMOUNT_PROP", "Amount")
    total_prop = os.getenv("DAILY_LOG_EXPENSES_TOTAL_PROPERTY_NAME", "Expenses total")
    relation_prop = os.getenv("DAILY_LOG_EXPENSES_RELATION_PROPERTY_NAME", "Expenses")
    notion = Notion(token)
    audit.step("READ_SCHEMAS")
    schemas = [notion.read("GET", f"/databases/{key}")["properties"] for key in (expenses_db, diary_db)]
    expense_schema, diary_schema = schemas
    for schema, required in [(expense_schema, {date_prop: "date", received_prop: "date", amount_prop: "number"}),
                             (diary_schema, {total_prop: "number", relation_prop: "relation"})]:
        if any((schema.get(k) or {}).get("type") != v for k, v in required.items()):
            raise RuntimeError("expense_reconcile_schema_mismatch")
    title = next(k for k, v in diary_schema.items() if v["type"] == "title")
    audit.step("READ_EXPENSES")
    expenses = notion.database(expenses_db, expense_schema, (
        date_prop, received_prop, amount_prop, "Income", "FamilyCard", "F", "Currency",
    ))
    logging.info("expense_reconcile_expense_scan_complete rows=%s", len(expenses))
    expense_count = sum(not is_income(page["properties"]) for page in expenses)
    audit.step("READ_DAILY_LOG")
    daily = notion.database(diary_db, diary_schema, (
        title, "Date", "Target Date", total_prop, relation_prop, "Diary", "Today advice", "Weather",
        "Mail ID", "Location summary (GPT)", "Meal Photos", "Mood", "Notes",
    ))
    audit.step("COMPARE")
    missing_ids, held_days = set(), set()
    expected, attribution = expected_expenses(expenses, day_start_hour(), date_prop, received_prop, amount_prop, missing_ids)
    candidates = daily_candidates(daily, title)
    changes, misattributed, recorded = [], set(), {}
    for day in sorted(expected.keys() | candidates.keys()):
        page = canonical_page(candidates[day], day) if day in candidates else None
        relation = notion.relation(page, relation_prop) if page else []
        recorded[day] = {"total": (page["properties"].get(total_prop) or {}).get("number") if page else None,
                         "ids": relation}
        misattributed.update(page_id for page_id in relation if page_id in attribution and attribution[page_id]["date"] != day)
        if held_expense_day(expected.get(day, {}), relation, missing_ids):
            held_days.add(day)
            continue
        change = changes_for_day(day, expected.get(day, {}), page, relation, total_prop)
        if change:
            changes.append(change)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    summary = {
        "expenses": expense_count, "daily_pages": len(daily), "days_to_rebuild": len(changes),
        "held_missing_amount_days": len(held_days),
        "date_differs_from_created": sum(row["date"] != row["created_date"] for row in attribution.values()),
        "actually_linked_to_wrong_day": len(misattributed),
        "duplicate_daily_dates": sum(len(pages) > 1 for pages in candidates.values()),
    }
    audit.step("PLAN")
    priority = set()
    if args.verify_page:
        probe = attribution[args.verify_page]
        dates = sorted({probe["date"], probe["created_date"]} - {None})
        priority.update(dates)
        aggregates = aggregate_expense_f_for_dates(dates)
        summary["verification"] = {"expense": probe, "days": [
            {"date": day, "relation_contains_expense": args.verify_page in recorded.get(day, {}).get("ids", []),
             "recorded_total": recorded.get(day, {}).get("total"), "expected_total": None if day in held_days else sum(expected.get(day, {}).values()),
             "f_count": aggregates[day].count, "f_total_jpy": aggregates[day].total,
             "f_status": aggregates[day].data_status}
            for day in dates
        ]}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    logging.info("expense_reconcile_comparison_complete changes=%s", len(changes))
    if changes:
        save(state / f"{stamp}-expense-reconcile-before.json", {"summary": summary, "changes": changes})
    if not args.apply:
        if held_days:
            raise SystemExit(1)
        return
    outcomes = []
    result_path = state / f"{stamp}-expense-reconcile-after.json"
    # Keep holds in order so skipping a write cannot extend the failure budget.
    plan = changes + [{"date": day} for day in held_days]
    ordered = sorted(plan, key=lambda change: (change["date"] not in priority, change["date"]))
    consecutive_failures = 0
    for change in ordered:
        try:
            if change["date"] in held_days:
                audit.step("INPUT_HOLD", change["date"])
                raise RuntimeError("expense_amount_unknown")
            audit.step("WRITE_INTENT", change["date"])
            result = worker_rebuild(change["date"]) if batch is None else batch.submit(change, worker_rebuild)
            audit.step("REPLY_RECEIVED" if batch is None else "ACK_VALIDATED", change["date"])
            outcomes.append({"date": change["date"], "total": result["expenses_total"],
                             "relation": result["expenses_page_ids"], "status": "rebuilt"})
            consecutive_failures = 0
        except (requests.RequestException, RuntimeError, ValueError) as error:
            audit.failure(error)
            reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            outcomes.append({"date": change["date"], "status": "failed", "reason": reason})
            consecutive_failures += 1
        if len(outcomes) % 25 == 0 or change["date"] in priority:
            save(result_path, outcomes)
            print(json.dumps({"processed": len(outcomes), "planned": len(ordered)}), flush=True)
        if consecutive_failures >= 3:
            break
    if outcomes:
        save(result_path, outcomes)
    failed = sum(item["status"] == "failed" for item in outcomes)
    print(json.dumps({"rebuilt": len(outcomes) - failed, "failed": failed, "pending": len(ordered) - len(outcomes)}), flush=True)
    logging.info("expense_reconcile_finished rebuilt=%s failed=%s pending=%s", len(outcomes) - failed, failed, len(ordered) - len(outcomes))
    audit.step("COMPLETE")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
