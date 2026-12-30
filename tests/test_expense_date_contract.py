from datetime import datetime

import pytest

from scripts.expense_date import resolve_expense_date
from scripts.expense_f_aggregator import aggregate_expense_f_for_dates
from scripts.reconcile_expenses import changes_for_day, daily_candidates, expected_expenses


def expense(date=None, received=None, *, created="2026-12-11T03:48:00Z", id="a", amount=21000, f=True, family=False):
    return {"id": id, "created_time": created, "properties": {
        "Date": {"date": {"start": date} if date else None},
        "Received At": {"date": {"start": received} if received else None},
        "Amount": {"type": "number", "number": amount},
        "F": {"checkbox": f}, "FamilyCard": {"checkbox": family},
    }}


@pytest.mark.parametrize(("raw_date", "received", "created", "day", "source", "date_only"), [
    ("2026-12-10T18:00:00+09:00", None, "2026-12-11T03:48:00Z", "2026-12-10", "Date", False),
    ("2026-12-11T14:00:00+09:00", None, "2026-12-11T05:05:00Z", "2026-12-11", "Date", False),
    ("2026-12-07T12:00:00+09:00", None, "2026-12-11T03:48:00Z", "2026-12-07", "Date", False),
    ("2026-12-10", "2026-12-11T08:00:00+09:00", "2026-12-11T03:48:00Z", "2026-12-10", "Date", True),
    ("2026-12-10T20:00:00Z", None, "2026-12-11T03:48:00Z", "2026-12-11", "Date", False),
    ("2026-12-11T04:59:59+09:00", None, "2026-12-11T03:48:00Z", "2026-12-10", "Date", False),
    ("2026-12-11T05:00:00+09:00", None, "2026-12-11T03:48:00Z", "2026-12-11", "Date", False),
    (None, "2026-12-10T19:59:59Z", "2026-12-11T03:48:00Z", "2026-12-10", "Received At", False),
    (None, None, "2026-12-11T03:48:00Z", "2026-12-11", "created_time", False),
    ("2026-11-30T18:00:00+09:00", None, "2026-12-02T03:48:00Z", "2026-11-30", "Date", False),
    ("2026-12-31T18:00:00+09:00", None, "2027-01-02T03:48:00Z", "2026-12-31", "Date", False),
])
def test_date_contract(raw_date, received, created, day, source, date_only):
    actual = resolve_expense_date(expense(raw_date, received, created=created), 5)
    assert (actual[0], actual[3], actual[2]) == (day, source, date_only)
    assert actual[1].tzinfo.key == "Asia/Tokyo"


def test_f_pagination_and_metadata_changes(monkeypatch):
    from scripts import expense_f_aggregator as module

    class Response:
        status_code = 200
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload

    monkeypatch.setenv("NOTION_TOKEN", "test")
    monkeypatch.setenv("EXPENSES_DB_ID", "test")
    monkeypatch.setenv("EXPENSES_DAY_START_HOUR", "5")
    schema = {k: {"type": "date"} for k in ("Date", "Received At")}
    schema.update({k: {} for k in ("F", "FamilyCard", "Merchant", "Amount")})
    monkeypatch.setattr(module, "_fetch_schema", lambda **_: (schema, {}))
    late = expense("2026-12-10T18:00:00+09:00")
    no_f = expense("2026-12-10", id="off", f=False)
    family = expense("2026-12-10", id="family", family=True)
    fallback = expense(None, "2026-12-11T01:30:00Z", id="fallback", amount=20)
    income = expense("2026-12-10", id="salary", amount=None)
    income["properties"]["Income"] = {"type": "number", "number": 9000}
    calls = []
    def post(*args, json, **kwargs):
        calls.append(json)
        if json.get("start_cursor"):
            return Response({"results": [late, no_f, family, fallback, income], "has_more": False})
        return Response({"results": [late], "has_more": True, "next_cursor": "page-2"})
    monkeypatch.setattr(module.requests, "post", post)
    rows = aggregate_expense_f_for_dates(["2026-12-10", "2026-12-11"])
    assert rows["2026-12-10"].total == 21000
    assert rows["2026-12-10"].count == 1
    assert rows["2026-12-10"].debug_summary["all_rows"] == 5
    assert datetime.fromisoformat(rows["2026-12-10"].first_time).hour == 18
    assert rows["2026-12-11"].total == 20
    assert calls[1]["start_cursor"] == "page-2"
    assert len(calls[0]["filter"]["or"]) == 3


def test_rebuild_move_edit_delete_and_idempotence():
    moved = expense("2026-12-09", amount=100)
    edited = expense("2026-12-10", id="b", amount=250)
    excluded = expense("2026-12-10", id="c", amount=500, family=True)
    expected, _ = expected_expenses([moved, edited, excluded], 5, "Date", "Received At", "Amount")
    stale = {"id": "daily", "properties": {"total": {"number": 700}}}
    new_day = changes_for_day("2026-12-09", expected["2026-12-09"], None, [], "total")
    assert (new_day["after_total"], new_day["after_relation"]) == (100, ["a"])
    old_day = changes_for_day("2026-12-10", expected["2026-12-10"], stale, ["a", "b", "deleted"], "total")
    assert (old_day["after_total"], old_day["after_relation"]) == (250, ["b"])
    stale["properties"]["total"]["number"] = 250
    assert changes_for_day("2026-12-10", expected["2026-12-10"], stale, ["b"], "total") is None
    assert changes_for_day("2026-12-10", {}, stale, ["b"], "total")["after_total"] == 0


def test_reconciliation_does_not_assign_one_page_to_two_days():
    page = {"properties": {
        "Date": {"date": {"start": "2026-02-22"}},
        "Target Date": {"date": {"start": "2026-02-22"}},
        "Name": {"title": [{"plain_text": "Daily Log｜2022-02-22"}]},
    }}
    assert daily_candidates([page], "Name") == {"2026-02-22": [page]}


def test_missing_amount_holds_both_sides_of_move():
    from scripts.reconcile_expenses import held_expense_day

    missing = set()
    moved = expense("2032-03-01", id="ab-cd", amount=None)
    zero = expense("2032-03-02", id="other", amount=0)
    expected, _ = expected_expenses([moved, zero], 5, "Date", "Received At", "Amount", missing)
    assert expected["2032-03-01"]["ab-cd"] is None
    assert held_expense_day(expected["2032-03-01"], [], missing)
    assert held_expense_day({}, ["ABCD"], missing)
    assert not held_expense_day(expected["2032-03-02"], [], missing)
    assert not held_expense_day({}, [], missing)


def test_reconcile_ignores_income_even_with_stale_relation():
    salary = expense("2026-12-31", id="salary", amount=None)
    salary["properties"]["Income"] = {"type": "number", "number": 9000}
    debit = expense("2026-12-31", id="direct", amount=200)
    missing = set()
    expected, attribution = expected_expenses([salary, debit], 5, "Date", "Received At", "Amount", missing)
    assert not missing
    assert expected == {"2026-12-31": {"direct": 200}}
    assert set(attribution) == {"direct"}
    result = changes_for_day("2026-12-31", expected["2026-12-31"], None, ["salary"], "total")
    assert result["after_relation"] == ["direct"]
    assert result["after_total"] == 200


def test_reconcile_reads_income_property_before_comparing_daily_log(monkeypatch, tmp_path, capsys):
    import json
    import sys
    from scripts import reconcile_expenses as module

    for name, value in {"NOTION_TOKEN": "test", "EXPENSES_DB_ID": "expenses", "DAILY_LOG_DB_ID": "daily"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["reconcile", "--state-dir", str(tmp_path)])
    debit = expense("2026-12-31", id="bank", amount=400)
    salary = expense("2026-12-31", id="salary", amount=None)
    salary["properties"]["Income"] = {"type": "number", "number": 9000}
    daily = expense("2026-12-31", id="daily")
    daily["properties"].update({
        "Expenses": {"relation": [{"id": "bank"}]}, "Expenses total": {"number": 400},
    })

    def read(self, method, path, **kwargs):
        if method == "GET":
            types = {"Date": "date", "Received At": "date", "Amount": "number", "Income": "number"}
            if path.endswith("/daily"):
                types = {"Name": "title", "Date": "date", "Expenses": "relation", "Expenses total": "number"}
            return {"properties": {name: {"id": name, "type": typ} for name, typ in types.items()}}
        if path.endswith("/expenses/query"):
            assert ("filter_properties", "Income") in kwargs["params"]
            if not kwargs["json"].get("start_cursor"):
                return {"results": [debit], "has_more": True, "next_cursor": "next"}
            return {"results": [salary], "has_more": False}
        assert path.endswith("/daily/query")
        return {"results": [daily], "has_more": False}

    monkeypatch.setattr(module.Notion, "read", read)
    monkeypatch.setattr(module, "worker_rebuild", lambda day: pytest.fail("unexpected write"))
    module.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["expenses"] == 1
    assert summary["days_to_rebuild"] == 0
    assert summary.get("held_missing_amount_days", 0) == 0
