import os
import csv
from contextlib import asynccontextmanager
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from alembic.script import ScriptDirectory

from backend.auth import Principal, current_user, require_integrations, require_workspace, router as auth_router, settings as auth_settings
from backend.assistant import router as assistant_router
from backend.directory import router as directory_router
from backend.microsoft365 import router as microsoft365_router
from backend.renewal_advisor import router as advisor_router
from backend.budget_warning_report import budget_warning_report
from backend.database import DATA_MODE, get_db, verify_live_database
from backend.deployment_estimates import router as deployment_estimates_router
from backend.ingest import import_records
from backend.integrations import router as integration_router
from backend.intelligence import allocation, client_onboarding_scenario, credit_runway, readiness as intelligence_readiness, resource_group_budgets, resource_usage_forecast, spend_horizons
from backend.logic import alerts, anomalies, cost_summary, forecast, latest_date, money, recommendations
from backend.models import Budget, ChargeLine, IngestionRun, Provider, Resource
from backend.predictive_scans import router as predictive_scans_router
from backend.schemas import BudgetInput, ImportInput
from backend.renewals import router as renewal_router
from backend.operational import business_date
from backend.risks import router as risk_router
from backend.subscription_records import can_edit
from backend.subscriptions import router as subscription_router
from backend.workspace_spend import router as workspace_spend_router

@asynccontextmanager
async def lifespan(_app):
    verify_live_database()
    yield


app = FastAPI(title="The Zig Resource Intelligence", version="0.2.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
business = APIRouter(dependencies=[Depends(require_workspace)])
release_revision = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations")).get_current_head()
app.include_router(auth_router)
app.include_router(subscription_router)
app.include_router(renewal_router)
app.include_router(advisor_router)
app.include_router(microsoft365_router)
app.include_router(directory_router)
app.include_router(assistant_router)
app.include_router(integration_router)
app.include_router(risk_router)
app.include_router(deployment_estimates_router, dependencies=[Depends(require_workspace)])
app.include_router(predictive_scans_router, dependencies=[Depends(require_workspace)])
app.include_router(workspace_spend_router, dependencies=[Depends(require_workspace)])


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def report_date(db: Session, requested: date | None) -> date:
    return requested or business_date()


def require_live_write_enabled():
    if os.getenv("ZIG_ALLOW_LIVE_API_WRITES") != "1":
        raise HTTPException(403, "API writes are disabled. Use the authorized import CLI.")


def budget_writes_enabled() -> bool:
    return any(os.getenv(key) == "1" for key in ("ZIG_ALLOW_LIVE_BUDGET_WRITES", "ZIG_ALLOW_LIVE_API_WRITES"))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    if os.getenv("ZIG_HOSTED") == "1":
        auth_settings()
        if not db.scalar(text("SELECT 1 FROM alembic_version WHERE version_num = :head"), {"head": release_revision}):
            raise HTTPException(503, "Apply the Cost Management database migrations.")
    return {"status": "ready"}


@app.get("/meta")
def meta(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    workspace = "workspace" in user.scopes
    latest = latest_date(db) if workspace else None
    return {"data_mode": DATA_MODE, "can_edit": can_edit() and "contracts" in user.scopes,
            "can_edit_owned": can_edit() and "owned" in user.scopes and bool(user.entra_subject),
            "can_edit_budget": budget_writes_enabled() and "contracts" in user.scopes,
            "latest_cost_date": latest.isoformat() if latest else None,
            "providers": db.scalars(select(Provider.name).order_by(Provider.name)).all() if workspace else [],
            "currencies": db.scalars(select(ChargeLine.currency).distinct().order_by(ChargeLine.currency)).all() if workspace else []}


@business.get("/costs/summary")
def costs_summary(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return cost_summary(db, report_date(db, as_of), currency.upper())


@business.get("/forecasts")
def forecasts(as_of: date | None = None, currency: str = "USD", provider: str | None = None, db: Session = Depends(get_db)):
    return forecast(db, report_date(db, as_of), currency.upper(), provider=provider)


@business.get("/forecasts/horizons")
def forecast_horizons(as_of: date | None = None, currency: str = "USD", provider: str | None = None, db: Session = Depends(get_db)):
    return spend_horizons(db, report_date(db, as_of), currency.upper(), provider)


@business.get("/credits/runway")
def credits_runway(as_of: date | None = None, db: Session = Depends(get_db)):
    return credit_runway(db, report_date(db, as_of))


@business.get("/intelligence/readiness")
def readiness_details(db: Session = Depends(get_db)):
    return intelligence_readiness(db)


@app.get("/costs/allocation")
def costs_allocation(dimension: str = "project", as_of: date | None = None, currency: str = "USD",
                     db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    departments = None
    if "workspace" not in user.scopes:
        if "departments" not in user.scopes or dimension != "department":
            raise HTTPException(403, "Department allocation is the only cost view available for this role.")
        departments = user.departments
    try:
        return allocation(db, report_date(db, as_of), currency.upper(), dimension, departments=departments)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/costs/allocation.csv")
def download_allocation(dimension: str = "project", as_of: date | None = None, currency: str = "USD",
                        db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    result = costs_allocation(dimension, as_of, currency, db, user)
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(("group", "amount", "currency", "charge_count"))
    for row in result["groups"]:
        name = row["name"]
        if name.lstrip().startswith(("=", "+", "-", "@")) or name.startswith(("\t", "\r", "\n")):
            name = "'" + name
        writer.writerow((name, row["amount"], result["currency"], row["charge_count"]))
    return Response(output.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=cost-allocation.csv"})


@business.get("/budgets/resource-groups")
def budgets_resource_groups(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return resource_group_budgets(db, report_date(db, as_of), currency.upper())


@business.get("/intelligence/budget-warnings")
def budget_warnings():
    return budget_warning_report(date.today())


@business.get("/usage/forecast")
def usage_forecast(resource_id: str, metric: str, unit: str, as_of: date | None = None, db: Session = Depends(get_db)):
    try:
        return resource_usage_forecast(db, report_date(db, as_of), resource_id, metric, unit)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@business.get("/scenarios/client-onboarding")
def onboarding_scenario(daily_variable: Decimal = Decimal(0), monthly_fixed: Decimal = Decimal(0), one_time: Decimal = Decimal(0), months: int = 6, currency: str = "USD", as_of: date | None = None):
    try:
        return client_onboarding_scenario(as_of or date.today(), daily_variable, monthly_fixed, one_time, months, currency.upper())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@business.get("/recommendations")
def get_recommendations(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return recommendations(db, report_date(db, as_of), currency.upper())


@business.get("/alerts")
def get_alerts(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return alerts(db, report_date(db, as_of), currency.upper())


@business.get("/anomalies")
def get_anomalies(as_of: date | None = None, currency: str = "USD", db: Session = Depends(get_db)):
    return anomalies(db, report_date(db, as_of), currency.upper())


@business.get("/resources")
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


@business.post("/budgets")
def upsert_budget(payload: BudgetInput, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    if not budget_writes_enabled() or "contracts" not in user.scopes:
        raise HTTPException(403, "Budget editing is disabled in this workspace.")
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


@business.post("/imports", dependencies=[Depends(require_integrations)])
def import_charges(payload: ImportInput, db: Session = Depends(get_db)):
    require_live_write_enabled()
    try:
        return import_records(db, payload)
    except (ValueError, ArithmeticError) as exc:
        db.rollback()
        raise HTTPException(400, "Import could not be validated.") from exc


@business.get("/imports")
def import_runs(db: Session = Depends(get_db)):
    rows = db.scalars(select(IngestionRun).order_by(IngestionRun.id.desc()).limit(20)).all()
    return [{"id": row.id, "source": row.source, "status": row.status, "records_seen": row.records_seen, "records_inserted": row.records_inserted, "records_updated": row.records_updated, "started_at": row.started_at.isoformat(), "finished_at": row.finished_at.isoformat() if row.finished_at else None} for row in rows]


app.include_router(business)
frontend_build = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if (frontend_build / "index.html").is_file():
    @app.get("/auth/callback", include_in_schema=False)
    def auth_callback():
        return FileResponse(frontend_build / "index.html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    app.mount("/", StaticFiles(directory=frontend_build, html=True), name="dashboard")
