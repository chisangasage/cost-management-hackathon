import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.budget_warning_report import EMPTY_REPORT, budget_warning_report
from backend.database import DATA_MODE, get_db
from backend.deployment_estimates import router as deployment_estimates_router
from backend.ingest import import_records
from backend.intelligence import allocation, client_onboarding_scenario, credit_runway, readiness as intelligence_readiness, resource_group_budgets, resource_usage_forecast, spend_horizons
from backend.logic import alerts, anomalies, cost_summary, forecast, latest_date, money, recommendations
from backend.models import Budget, ChargeLine, IngestionRun, Provider, Resource
from backend.predictive_scans import router as predictive_scans_router
from backend.schemas import BudgetInput, ImportInput
from backend.renewals import router as renewal_router
from backend.subscription_records import can_edit
from backend.subscriptions import router as subscription_router
from backend.microsoft365 import router as microsoft365_router
from backend.directory import router as directory_router
from backend.renewal_advisor import router as advisor_router
from backend.assistant import router as assistant_router
from backend import auth

app = FastAPI(title="The Zig Resource Intelligence", version="0.1.0")
app.middleware("http")(auth.middleware)  # added before CORS so CORS wraps its 401/403 replies
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)
app.include_router(auth.router)
app.include_router(subscription_router)
app.include_router(microsoft365_router)
app.include_router(directory_router)
app.include_router(advisor_router)
app.include_router(assistant_router)
app.include_router(renewal_router)
app.include_router(deployment_estimates_router)
app.include_router(predictive_scans_router)


def report_date(db: Session, requested: date | None) -> date:
    return requested or date.today()


def require_live_write_enabled():
    if DATA_MODE == "live" and os.getenv("ZIG_ALLOW_LIVE_API_WRITES") != "1":
        raise HTTPException(403, "Live API writes are disabled; use the authorized import CLI")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.get("/meta")
def meta(request: Request, db: Session = Depends(get_db)):
    latest = latest_date(db)
    user = auth.current_user(request)
    return {"data_mode": DATA_MODE, "can_edit": can_edit(user), "role": user.role, "auth_mode": auth.mode(), "latest_cost_date": latest.isoformat() if latest else None, "providers": db.scalars(select(Provider.name).order_by(Provider.name)).all(), "currencies": db.scalars(select(ChargeLine.currency).distinct().order_by(ChargeLine.currency)).all()}


@app.get("/costs/summary")
def costs_summary(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return cost_summary(db, report_date(db, as_of), currency.upper())


@app.get("/forecasts")
def forecasts(as_of: date | None = None, currency: str = "USD", provider: str | None = None, db: Session = Depends(get_db)):
    return forecast(db, report_date(db, as_of), currency.upper(), provider=provider)


@app.get("/forecasts/horizons")
def forecast_horizons(as_of: date | None = None, currency: str = "USD", provider: str | None = None, db: Session = Depends(get_db)):
    return spend_horizons(db, report_date(db, as_of), currency.upper(), provider)


@app.get("/credits/runway")
def credits_runway(as_of: date | None = None, db: Session = Depends(get_db)):
    return credit_runway(db, report_date(db, as_of))


@app.get("/intelligence/readiness")
def readiness_details(db: Session = Depends(get_db)):
    return intelligence_readiness(db)


@app.get("/costs/allocation")
def costs_allocation(dimension: str = "project", as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    try:
        return allocation(db, report_date(db, as_of), currency.upper(), dimension)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/budgets/resource-groups")
def budgets_resource_groups(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return resource_group_budgets(db, report_date(db, as_of), currency.upper())


@app.get("/intelligence/budget-warnings")
def budget_warnings():
    if DATA_MODE != "live":
        return EMPTY_REPORT
    return budget_warning_report(date.today())


@app.get("/usage/forecast")
def usage_forecast(resource_id: str, metric: str, unit: str, as_of: date | None = None, db: Session = Depends(get_db)):
    try:
        return resource_usage_forecast(db, report_date(db, as_of), resource_id, metric, unit)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/scenarios/client-onboarding")
def onboarding_scenario(daily_variable: Decimal = Decimal(0), monthly_fixed: Decimal = Decimal(0), one_time: Decimal = Decimal(0), months: int = 6, currency: str = "USD", as_of: date | None = None):
    try:
        return client_onboarding_scenario(as_of or date.today(), daily_variable, monthly_fixed, one_time, months, currency.upper())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/recommendations")
def get_recommendations(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return recommendations(db, report_date(db, as_of), currency.upper())


@app.get("/alerts")
def get_alerts(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return alerts(db, report_date(db, as_of), currency.upper())


@app.get("/anomalies")
def get_anomalies(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return anomalies(db, report_date(db, as_of), currency.upper())


@app.get("/resources")
def resources(provider: str | None = None, department: str | None = None, currency: str = "USD", as_of: date | None = None, db: Session = Depends(get_db)):
    day = report_date(db, as_of)
    stmt = select(Resource, Provider.name).join(Provider, Provider.id == Resource.provider_id)
    if provider:
        stmt = stmt.where(Provider.name == provider)
    if department:
        stmt = stmt.where(Resource.department == department)
    rows = db.execute(stmt.order_by(Provider.name, Resource.name)).all()
    start = day - timedelta(days=27)
    result = []
    for resource, provider_name in rows:
        spend = db.scalar(select(func.coalesce(func.sum(ChargeLine.amount), 0)).where(ChargeLine.resource_id == resource.id, ChargeLine.usage_date >= start, ChargeLine.usage_date <= day, ChargeLine.currency == currency.upper()))
        result.append({"id": resource.id, "external_id": resource.external_id, "name": resource.name, "provider": provider_name, "kind": resource.kind, "project": resource.project, "client": resource.client, "department": resource.department, "owner": resource.owner, "status": resource.status, "utilization_pct": money(resource.utilization_pct) if resource.utilization_pct is not None else None, "spend_28d": money(spend), "currency": currency.upper(), "synthetic": resource.synthetic})
    return result


@app.post("/budgets")
def upsert_budget(payload: BudgetInput, db: Session = Depends(get_db)):
    require_live_write_enabled()
    currency = payload.currency.upper()
    budget = db.scalar(select(Budget).where(Budget.name == payload.name, Budget.currency == currency))
    if budget is None:
        budget = Budget(name=payload.name, monthly_limit=payload.monthly_limit, currency=currency)
        db.add(budget)
    else:
        budget.monthly_limit = payload.monthly_limit
        budget.synthetic = False
    db.commit()
    return {"id": budget.id, "monthly_limit": money(budget.monthly_limit), "currency": currency}


@app.post("/imports")
def import_charges(payload: ImportInput, db: Session = Depends(get_db)):
    require_live_write_enabled()
    try:
        return import_records(db, payload)
    except Exception as exc:
        db.rollback()
        raise HTTPException(400, f"Import failed: {exc}") from exc


@app.get("/imports")
def import_runs(db: Session = Depends(get_db)):
    rows = db.scalars(select(IngestionRun).order_by(IngestionRun.id.desc()).limit(20)).all()
    return [{"id": row.id, "source": row.source, "status": row.status, "records_seen": row.records_seen, "records_inserted": row.records_inserted, "records_updated": row.records_updated, "started_at": row.started_at.isoformat(), "finished_at": row.finished_at.isoformat() if row.finished_at else None} for row in rows]


frontend_build = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if (frontend_build / "index.html").is_file():
    app.mount("/", StaticFiles(directory=frontend_build, html=True), name="dashboard")
