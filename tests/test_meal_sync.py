"""Synthetic diary contract. Exercise the actual publish entry without contacting a service."""
from types import SimpleNamespace

import pytest

from publish.read_daily_log import parse_daily_log_payload
from scripts import daily_job
from scripts.mail_preflight import preflight_report


@pytest.mark.parametrize("sent", [{"mail_input_hash": "prior"}, {"mail_sent_at": "2028-04-02T03:00:00Z"}])
def test_meal_correction_does_not_publish_again(monkeypatch, sent):
    day = "2028-04-01"
    summary = parse_daily_log_payload(
        {"found": True, "target_date": day, "meal_pfc_managed": True,
         "kcal": 350, "protein": 31.5, "fat": 10.2, "carb": 32.7,
         "meal_summary": "P: 31.5g / F: 10.2g / C: 32.7g | 350 kcal", **sent},
        target_date=day,
    )
    assert summary.meal_pfc_managed and summary.kcal == 350
    monkeypatch.setattr(daily_job, "read_daily_log", lambda **kwargs: summary)
    monkeypatch.setattr(daily_job, "send_mail", lambda *args, **kwargs: pytest.fail("unexpected send"))
    daily_job.run_publish(SimpleNamespace(daily_log_read_url="unused", bearer_token=None), day, "test")


def test_meal_only_does_not_indicate_sleep():
    day = "2028-04-01"
    summary = parse_daily_log_payload(
        {"found": True, "target_date": day, "kcal": 625, "protein": 56.5, "fat": 15.2, "carb": 65.2},
        target_date=day,
    )
    assert not summary.meal_pfc_managed
    mail = SimpleNamespace(plain_text="Meal summary", html_body="", subject="Test")
    report = preflight_report(summary, mail, expense_f={}, f_risk={}, run_id="test")
    assert report["metrics"]["today_sleep_status"] == "no_data"
    assert "today_sleep_no_data" in {issue["code"] for issue in report["issues"]}
