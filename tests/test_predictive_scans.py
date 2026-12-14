from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from backend import predictive_scans
from backend.predictive_scans import EVERY_SIX_HOURS, ONE_DAY, ScanStore, _claim, ensure_automatic_schedule
from forecasting.data import Scope, day_range
from forecasting.tenant_scan import project_group
from forecasting.warning_review import update_warning_review


def test_automatic_scan_claims_four_slots_once_and_expires(tmp_path):
    scan_store = ScanStore(tmp_path / "scan.sqlite3")
    start = 200000
    with scan_store.state(update=True) as state:
        state["schedule"] = {"period": 7, "next_at": start, "ends_at": start + ONE_DAY}

    for slot in range(4):
        due = start + slot * EVERY_SIX_HOURS
        assert _claim(scan_store, due - 1) is None
        claimed = _claim(scan_store, due)
        assert claimed["source"] == "automatic"
        assert claimed["period"] == 7
        assert _claim(scan_store, due + 1) is None
        with scan_store.state(update=True) as state:
            state["attempt"]["status"] = "completed"

    assert _claim(scan_store, start + ONE_DAY) is None


def test_schedule_starts_and_renews_without_a_button(tmp_path):
    scan_store = ScanStore(tmp_path / "scan.sqlite3")
    now = 300000
    ensure_automatic_schedule(scan_store, now)
    claimed = _claim(scan_store, now)
    assert claimed["source"] == "automatic"
    assert claimed["period"] == 30
    with scan_store.state() as state:
        assert state["schedule"]["ends_at"] == now + ONE_DAY

    ensure_automatic_schedule(scan_store, now + 10)
    with scan_store.state(update=True) as state:
        assert state["schedule"]["ends_at"] == now + ONE_DAY
        state["attempt"]["status"] = "completed"
        state["schedule"]["period"] = 7
        state["schedule"]["ends_at"] = now

    ensure_automatic_schedule(scan_store, now + ONE_DAY)
    with scan_store.state() as state:
        assert state["schedule"]["period"] == 7
        assert state["schedule"]["next_at"] == now + ONE_DAY
        assert state["schedule"]["ends_at"] == now + ONE_DAY + ONE_DAY


def test_month_projection_bridges_billing_lag_but_period_starts_today():
    today = date(2026, 12, 10)
    dates = day_range(today - timedelta(days=90), 88)
    amounts = {day: Decimal("20") for day in dates}
    scope = Scope("test", "compute", "USD")
    row = project_group(scope, amounts, today, 7, Decimal("500"), None, source_available=True)

    assert row["cost_data_through"] == date(2026, 12, 7)
    assert row["forecast"] == 140
    assert row["month_end"] == 620
    assert row["status"] == "projected_overrun"


def test_forecast_accuracy_only_serves_the_current_modes_report(tmp_path, monkeypatch):
    path = tmp_path / "accuracy.json"
    monkeypatch.setattr(predictive_scans, "DATA_MODE", "demo")
    monkeypatch.setattr(predictive_scans, "report_path", lambda mode: path)
    assert predictive_scans.forecast_accuracy() == {"report": None}
    path.write_text('{"mode":"live","scopes":[]}', encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        predictive_scans.forecast_accuracy()
    assert error.value.status_code == 503
    path.write_text('{"mode":"demo","scopes":[]}', encoding="utf-8")
    assert predictive_scans.forecast_accuracy() == {"report": {"mode": "demo", "scopes": []}}
    latest = tmp_path / "backfill.json"
    latest.write_text('{"subscriptions":[],"months":24}', encoding="utf-8")
    monkeypatch.setattr(predictive_scans, "BACKFILL_REPORT_PATH", latest)
    assert "billing_history" not in predictive_scans.forecast_accuracy()["report"]
    monkeypatch.setattr(predictive_scans, "DATA_MODE", "live")
    path.write_text('{"mode":"live","scopes":[],"billing_history":{"months":8}}', encoding="utf-8")
    assert predictive_scans.forecast_accuracy()["report"]["billing_history"]["months"] == 24


def test_budget_warning_review_freezes_first_prediction_and_reconciles_corrections(tmp_path, monkeypatch):
    scan_store = ScanStore(tmp_path / "scan.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", scan_store)
    day = date(2026, 12, 5)
    row = {"id": "scope", "subscription": "Azure", "resource_group": "platform", "currency": "USD",
           "status": "projected_overrun", "budget": 200, "budget_source": "Azure budget",
           "month_end": 350, "budget_data_complete": True, "reported_month_to_date": 40,
           "model": "Chronos-2", "cost_data_through": day - timedelta(days=1)}
    with scan_store.state(update=True) as state:
        update_warning_review(state, {"forecast_start": day, "rows": [row]}, {}, {}, 100)
        warning_id, = state["budget_warning_review"]
    review = predictive_scans.WarningReviewRequest(decision="reviewed")
    reviewed_at = predictive_scans.review_budget_warning(warning_id, review)["reviewed_at"]
    assert reviewed_at == predictive_scans.review_budget_warning(warning_id, review)["reviewed_at"]

    billed_days = day_range(date(2026, 12, 1), 31)
    reported = {"scope": dict.fromkeys(billed_days, Decimal(5))}
    verified = {"scope": dict.fromkeys(billed_days, Decimal(20))}
    with scan_store.state(update=True) as state:
        update_warning_review(state, {"forecast_start": day + timedelta(days=1), "rows": [{**row, "month_end": 311}]},
                              {}, {}, 110)
        warning = state["budget_warning_review"][warning_id]
        assert warning["first_projection"] == 350 and warning["latest_projection"] == 311
        assert warning["reviewed_at"] == reviewed_at
        update_warning_review(state, {"forecast_start": date(2027, 1, 2), "rows": []}, reported, {}, 200)
        assert "outcome" not in warning
        update_warning_review(state, {"forecast_start": date(2027, 1, 8), "rows": []}, reported, {}, 300)
        assert warning["outcome"]["crossed_on"] is None
        update_warning_review(state, {"forecast_start": date(2027, 1, 9), "rows": []}, reported, verified, 400)
        assert warning["outcome"]["crossed_on"] == "2026-12-10"
        assert warning["outcome"]["lead_days"] == 5
        assert warning["outcome"]["source"] == "Invoice-verified Azure costs"
        update_warning_review(state, {"forecast_start": date(2027, 1, 10), "rows": []}, reported, {}, 500)
        assert warning["outcome"]["actual_spend"] == 620
    reopened = predictive_scans.review_budget_warning(warning_id, predictive_scans.WarningReviewRequest(decision="pending"))
    assert reopened["reviewed_at"] is None
