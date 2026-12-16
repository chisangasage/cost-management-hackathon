"""Local daily refresh, management reports, and optional Teams alert delivery."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.microsoft365 import GraphError, graph_configured, notify_teams, sync_microsoft365
from backend.recurring_charges import rebuild_all
from backend.renewal_advisor import advise_due
from backend.database import SessionLocal, verify_live_database
from backend.intelligence import allocation, readiness, resource_group_budgets, spend_horizons
from backend.logic import alerts, cost_summary, forecast
from backend.models import AlertDelivery, ChargeLine, utcnow
from backend.renewals import enqueue_renewals
from backend.connectors.azure_identity import AzureIdentityError
from backend.connectors.software import refresh_software
from backend.operational import business_date, data_directory, exclusive_job, state_record
from backend.risks import refresh_risks
from backend.teams_delivery import deliver_renewals
from backend.tenant_sync import refresh_tenant


def report(db, as_of: date, currency: str = "USD") -> dict:
    def total(start: date):
        amount = db.scalar(select(func.sum(ChargeLine.amount)).where(ChargeLine.currency == currency, ChargeLine.usage_date >= start, ChargeLine.usage_date <= as_of))
        return round(float(amount or 0), 2)
    return {
        "as_of": as_of.isoformat(), "currency": currency,
        "spend": {"daily": total(as_of), "trailing_7_days": total(as_of - timedelta(days=6)), "month_to_date": total(as_of.replace(day=1))},
        "summary": cost_summary(db, as_of, currency), "forecast": forecast(db, as_of, currency),
        "horizons": spend_horizons(db, as_of, currency), "budgets": resource_group_budgets(db, as_of, currency),
        "project_allocation": allocation(db, as_of, currency, "project"), "readiness": readiness(db),
        "alerts": alerts(db, as_of, currency),
    }


def write_reports(payload: dict, root: Path | None = None) -> list[str]:
    root = root or data_directory() / "reports"
    root.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(payload["as_of"])
    names = [f"daily-{day.isoformat()}.json", f"weekly-{day.isocalendar().year}-W{day.isocalendar().week:02d}.json", f"monthly-{day:%Y-%m}.json"]
    for name in names:
        (root / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return names


def workflow_request(webhook_url: str, message: str):
    parsed = urlparse(webhook_url)
    if parsed.hostname and parsed.hostname.endswith(".api.powerplatform.com"):
        azure_cli = shutil.which("az")
        if not azure_cli:
            raise RuntimeError("Azure CLI is required for the authenticated Teams workflow")
        command = [azure_cli, "account", "get-access-token", "--resource", "https://service.flow.microsoft.com/", "-o", "json"]
        subscription = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID")
        if subscription:
            command.extend(["--subscription", subscription])
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError("Could not obtain a Power Automate token from the signed-in Azure CLI account")
        try:
            token = json.loads(result.stdout)["accessToken"]
        except (ValueError, KeyError):
            raise RuntimeError("Azure CLI returned no usable Power Automate token") from None
        query = [(key, "2024-10-01" if key == "api-version" and value == "1" else value)
                 for key, value in parse_qsl(parsed.query, keep_blank_values=True)]
        request_url = urlunparse(parsed._replace(query=urlencode(query)))
        body = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                 "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2",
                             "body": [{"type": "TextBlock", "text": message, "wrap": True}]}}]}
        return httpx.post(request_url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    return httpx.post(webhook_url, json={"text": message}, timeout=30)


def send_teams_alerts(db, items: list[dict], webhook_url: str, destination_name: str, retry_accepted: bool = False) -> dict:
    parsed = urlparse(webhook_url)
    if parsed.scheme != "https" or not parsed.hostname or not destination_name:
        raise ValueError("A Teams destination and HTTPS workflow webhook are required")
    channel_key = hashlib.sha256(f"{destination_name}:{parsed.hostname}:{parsed.path}".encode()).hexdigest()[:32]
    pending = []
    skipped = 0
    for item in items:
        if item.get("review_only"):
            continue
        existing = db.scalar(select(AlertDelivery).where(AlertDelivery.alert_id == item["id"], AlertDelivery.channel == channel_key))
        if existing and not retry_accepted:
            skipped += 1
            continue
        pending.append((item, existing))
    accepted = messages = 0
    for index in range(0, len(pending), 20):
        batch = pending[index:index + 20]
        text = "ZigOS intelligence alerts (provisional)\n" + "\n\n".join(
            f"• {item['severity'].upper()} — {item['title']}: {item['detail']}" for item, _ in batch
        ) + "\n\nVerify forecast risks against the source before changing resources."
        try:
            response = workflow_request(webhook_url, text)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"Teams workflow delivery failed with HTTP {exc.response.status_code}") from None
        except httpx.RequestError:
            raise RuntimeError("Teams workflow delivery failed due to a network error") from None
        for item, existing in batch:
            if existing:
                existing.sent_at = utcnow()
            else:
                db.add(AlertDelivery(alert_id=item["id"], channel=channel_key, sent_at=utcnow()))
        db.commit()
        accepted += len(batch)
        messages += 1
    return {"accepted_alerts": accepted, "already_accepted": skipped, "webhook_requests": messages}


def run_daily(as_of: date, *, sync: bool = True, force: bool = False) -> dict:
    with exclusive_job("daily-refresh") as acquired:
        if not acquired:
            return {"status": "already_running"}
        with state_record("daily-job", update=True) as state:
            state.update(status="running", started_at=utcnow().isoformat(), manual=False)
        azure, software, delivery = [], {}, {}
        failures = {}
        if sync:
            try:
                azure = refresh_tenant(as_of, force=force)
            except (AzureIdentityError, SQLAlchemyError, OSError, ValueError):
                failures["azure"] = "Azure refresh could not finish."
            try:
                software = refresh_software(as_of)
            except (SQLAlchemyError, OSError, ValueError):
                failures["software"] = "Software refresh could not finish."
        with SessionLocal() as db:
            if sync and graph_configured():
                try:
                    sync_microsoft365(db, as_of)
                except GraphError:
                    failures["m365"] = "Microsoft 365 plans could not be refreshed."
            rebuild_all(db, as_of)
            queued = enqueue_renewals(db, as_of)
            db.commit()
            payload = report(db, as_of)
        files = write_reports(payload)
        with state_record("management-reports", update=True) as reports:
            reports.update({period: payload for period in ("daily", "weekly", "monthly")})
        refresh_risks(as_of)
        if sync:
            try:
                with SessionLocal() as db:
                    advise_due(db, as_of)
                    db.commit()
                    notify_teams(db, as_of)
            except (SQLAlchemyError, OSError, RuntimeError, ValueError):
                failures["renewal_advice"] = "Renewal advice or channel delivery could not finish."
            try:
                delivery = deliver_renewals(as_of)
            except (SQLAlchemyError, OSError, ValueError):
                failures["teams"] = "Teams delivery could not finish."
        finished = {"status": "partial" if failures or any(row["status"] != "current" for row in azure)
                    or any(value != "current" for value in software.values()) else "completed",
                    "finished_at": utcnow().isoformat(), "as_of": as_of.isoformat(), "azure": azure, "software": software,
                    "reports": files, "renewal_reminders": queued, "teams": delivery, "issues": failures}
        with state_record("daily-job", update=True) as state:
            state.update(finished)
        return finished


def main():
    parser = argparse.ArgumentParser(description="Refresh the Zig tenant and generate intelligence reports")
    parser.add_argument("--no-sync", action="store_true", help="Generate reports from existing data only")
    parser.add_argument("--notify", action="store_true", help="Send the legacy digest to the approved workflow")
    parser.add_argument("--retry-accepted", action="store_true", help="Resubmit a previously accepted legacy digest")
    parser.add_argument("--as-of", type=date.fromisoformat, default=business_date())
    parser.add_argument("--test-teams-recipient", help="Send one workflow test to an approved recipient")
    args = parser.parse_args()
    verify_live_database()
    if args.test_teams_recipient:
        print(deliver_renewals(args.as_of, destination_override=args.test_teams_recipient))
        return
    print(run_daily(args.as_of, sync=not args.no_sync))
    if args.notify:
        webhook_url = os.getenv("TEAMS_WEBHOOK_URL")
        destination_name = os.getenv("TEAMS_DESTINATION_NAME")
        if not webhook_url or not destination_name:
            raise SystemExit("Set TEAMS_WEBHOOK_URL and TEAMS_DESTINATION_NAME before --notify")
        with SessionLocal() as db:
            payload = report(db, args.as_of)
            print(send_teams_alerts(db, payload["alerts"], webhook_url, destination_name, retry_accepted=args.retry_accepted))


if __name__ == "__main__":
    main()
