"""Read-only Cost Management tools backed by the dashboard's own queries."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend import deployment_estimates, directory, integrations, intelligence, logic, microsoft365, predictive_scans, renewals, risks, workspace_spend
from backend.auth import Principal
from backend.budget_warning_report import budget_warning_report
from backend.models import ChargeLine, IngestionRun, Provider, Resource, RiskRecord

Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Search = Annotated[str, Field(max_length=160)]
FORECASTS = "#predictive-analytics"
AZURE_FORECASTS = "#predictive-analytics/azure"
BUDGET_FLAGS = {"projected_overrun", "projected_near_budget"}


def source(label: str, href: str) -> dict:
    return {"label": label, "href": href}


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Page(ToolInput):
    search: Search | None
    offset: Annotated[int, Field(ge=0)] | None


def page(rows: list, offset: int | None, size: int = 15) -> dict:
    start = offset or 0
    return {"count": len(rows), "items": rows[start:start + size],
            "next_offset": start + size if start + size < len(rows) else None}


def fields(row: dict, keys: str) -> dict:
    return {key: row[key] for key in keys.split() if key in row}


def matches(search: str | None, *values) -> bool:
    return not search or any(search.casefold() in str(value or "").casefold() for value in values)


def scan_date(scan: dict) -> date | None:
    started = scan.get("forecast_start")
    return date.fromisoformat(started) if started else None


class AzureForecastInput(Page):
    view: Literal["risk", "all", "coverage", "warning_history"]
    currency: Currency | None


def azure_forecast(db: Session, user: Principal, today: date, query: AzureForecastInput) -> dict:
    with predictive_scans.store.state() as state:
        scan = state.get("last_scan") or {}
        attempt_status = (state.get("attempt") or {}).get("status")
    report = budget_warning_report(today)
    started = scan_date(scan)
    ends = date.fromisoformat(scan["forecast_end"]) if scan.get("forecast_end") else None
    current = bool(started and ends and started <= today <= ends and
                   started.replace(day=1) == today.replace(day=1) and (today - started).days <= 2)
    matching = [row for row in scan.get("rows", []) if
                matches(query.search, row.get("resource_group"), row.get("subscription"), row.get("subscription_id"))
                and (not query.currency or query.currency == row.get("currency"))]
    flags = [row for row in matching if row.get("status") in BUDGET_FLAGS]
    flags.sort(key=lambda row: (row["status"] == "projected_overrun",
                                (row.get("month_end") or 0) / (row.get("budget") or 1)), reverse=True)
    result = {
        "status": "current" if current else "stale" if scan else "not_run",
        "latest_attempt": attempt_status,
        **fields(scan, "forecast_start forecast_end period chronos_available groups"),
        "scan_finished_at": datetime.fromtimestamp(scan["finished_at"], UTC) if scan.get("finished_at") else None,
        "matching_group_statuses": dict(Counter(row.get("status", "unknown") for row in matching)),
        "current_budget_flags": len(flags) if current else None,
        "warning_report_status": report["status"],
        "source": source("Azure forecasts", AZURE_FORECASTS),
    }
    if query.view == "coverage":
        coverage = [fields(row, "subscription subscription_id status from_date through_date queried_days last_reported_date rows totals")
                    for row in scan.get("billing_coverage") or [] if matches(query.search, row.get("subscription"), row.get("subscription_id"))]
        subscriptions = [fields(row, "name id groups issues") for row in scan.get("subscriptions") or []
                         if matches(query.search, row.get("name"), row.get("id"))]
        return {**result, "source": source("Azure billing coverage", AZURE_FORECASTS + "/coverage"),
                "subscriptions": page(subscriptions, query.offset), "billing": page(coverage, query.offset)}
    if query.view == "warning_history":
        warnings = predictive_scans.scan_snapshot()["budget_warnings"]
        return {**page([row for row in warnings if matches(query.search, row.get("resource_group"), row.get("subscription"))
                        and (not query.currency or query.currency == row.get("currency"))], query.offset),
                "source": source("Budget warning history", AZURE_FORECASTS + "/warnings")}
    selected = flags if query.view == "risk" else matching
    result["groups"] = page([fields(row, "id resource_group subscription subscription_id currency status forecast month_end "
                                          "budget budget_source model wape_pct cost_source cost_data_through crossing_date "
                                          "reported_month_to_date top_services") for row in selected], query.offset)
    if query.view == "risk":
        result["published_warnings"] = page([row for row in report["rows"] if
            matches(query.search, row.get("resource_group"), row.get("subscription_name"), row.get("subscription_id"))
            and (not query.currency or query.currency == row.get("currency"))], query.offset)
    return result


class SpendInput(Page):
    currency: Currency | None
    dimension: Literal["vendor", "service", "location", "resource", "group", "subscription"]
    from_date: date | None
    through_date: date | None
    provider: Search | None
    subscription: Search | None
    include_daily: bool


def reported_spend(db: Session, user: Principal, today: date, query: SpendInput) -> dict:
    through = query.through_date or min(today, datetime.now(UTC).date()) - timedelta(days=1)
    start = query.from_date or (query.through_date or today).replace(day=1)
    if query.from_date is None and query.through_date is None and through < start:
        return {"status": "billing_pending", "from_date": start, "currency": query.currency or "USD",
                "source": source("Spend analysis", "#overview")}
    if not start <= through <= today or (through - start).days >= 366:
        raise ValueError("Choose a billing window of up to 366 days ending today or earlier.")
    accounts = workspace_spend.azure_accounts()
    subscription = query.subscription or ""
    if subscription and subscription.lower() not in accounts:
        matching = [key for key, name in accounts.items() if matches(subscription, name, key)]
        if len(matching) != 1:
            return {"error": "Choose a matching Azure subscription.", "matches": [accounts[key] for key in matching[:15]],
                    "source": source("Spend analysis", "#overview")}
        subscription = matching[0]
    provider = query.provider or ""
    if provider:
        provider = db.scalar(select(Provider.name).where(func.lower(Provider.name) == provider.lower()).limit(1)) or provider
    if subscription and provider and provider != "Azure":
        raise ValueError("An Azure subscription can only be used with Azure spend.")
    data = workspace_spend.summarize_spend_chart(db, start, through + timedelta(days=1), currency=query.currency or "USD",
                                                dimension=query.dimension, provider=provider,
                                                subscription=subscription.lower(), accounts=accounts)
    series = [row for row in data.pop("series") if matches(query.search, row["name"], row["id"], row["detail"])]
    billing_days = {day for row in series for day in row["daily"]}
    result = {**data, "status": "reported" if series else "no_matching_charges", "dimension": query.dimension,
              "last_matching_charge_date": max(billing_days, default=None),
              "total": logic.money(sum(Decimal(str(row["total"])) for row in series)) if series else None,
              "provider": provider or None, "subscription": accounts.get(subscription.lower(), subscription) or None,
              "breakdown": page([fields(row, "id name detail total") for row in series], query.offset),
              "basis": "Provider-reported billing and imports, with Azure overlap deduplicated. Credits are included in net spend.",
              "source": source("Spend analysis", "#overview")}
    if query.include_daily:
        daily = defaultdict(Decimal)
        for row in series:
            for day, amount in row["daily"].items():
                daily[day] += Decimal(str(amount))
        result["daily"] = {day: logic.money(amount) for day, amount in sorted(daily.items())}
    return result


class RiskInput(Page):
    kind: Literal["azure_budget", "workspace_budget", "runway", "renewal", "usage_anomaly", "spend_anomaly"] | None
    risk_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None
    include_archived: bool


def risk_queue(db: Session, user: Principal, today: date, query: RiskInput) -> dict:
    items = select(RiskRecord).order_by(RiskRecord.current.desc(), RiskRecord.updated_at.desc(), RiskRecord.id)
    if query.risk_id:
        row = db.scalar(items.where(RiskRecord.id == query.risk_id))
        if not row:
            raise HTTPException(404, "The risk was not found.")
        costs = risks.risk_costs(db, row.kind, row.evidence, user)
        if costs:
            costs["resources"] = page(costs["resources"], query.offset)
        return {"id": row.id, "kind": row.kind, "decision": row.decision, "current": row.current,
                "updated_at": row.updated_at, "evidence": row.evidence, "reported_resource_costs": costs,
                "source": source("Risk details", f"{FORECASTS}/{row.id}")}
    if not query.include_archived:
        items = items.where(RiskRecord.current.is_(True))
    if query.kind:
        items = items.where(RiskRecord.kind == query.kind)
    rows = [{"id": row.id, "kind": row.kind, "current": row.current, "decision": row.decision, "updated_at": row.updated_at,
             "evidence": fields(row.evidence, "scope title status currency budget month_end estimate crossing_date cost_data_through "
                                             "amount date remaining unit exhaustion_date renewal_date")}
            for row in db.scalars(items) if matches(query.search, row.kind, row.evidence.get("scope"), row.evidence.get("title"))]
    return {**page(rows, query.offset), "source": source("Risk queue", FORECASTS)}


class ForecastInput(ToolInput):
    view: Literal["month_end", "horizons", "resource_usage", "accuracy", "credits", "group_budgets"]
    currency: Currency | None
    provider: Search | None
    resource_id: Annotated[str, Field(max_length=2048)] | None
    metric: Search | None
    unit: Search | None
    search: Search | None
    offset: Annotated[int, Field(ge=0)] | None


def cost_forecast(db: Session, user: Principal, today: date, query: ForecastInput) -> dict:
    currency = query.currency or "USD"
    if query.view == "month_end":
        return {**logic.forecast(db, today, currency, query.provider), "source": source("Cloud spend forecasts", "#cloud/budgets")}
    if query.view == "horizons":
        return {**intelligence.spend_horizons(db, today, currency, query.provider),
                "source": source("Spend planning", FORECASTS + "/planning")}
    if query.view == "credits":
        rows = [row for row in intelligence.credit_runway(db, today) if matches(query.search, row.get("provider"), row.get("name"))]
        return {**page(rows, query.offset), "source": source("Credit and quota runway", FORECASTS + "/runway")}
    if query.view == "group_budgets":
        result = intelligence.resource_group_budgets(db, today, currency)
        rows = [row for row in result.get("groups", []) if matches(query.search, row.get("resource_group"), row.get("subscription"))]
        budgets = [row for row in result["subscription_budgets"] if matches(query.search, row.get("subscription"))]
        return {**fields(result, "as_of currency"), "groups": page(rows, query.offset), "subscriptions": page(budgets, query.offset),
                "source": source("Resource group budgets", "#cloud/budgets")}
    if query.view == "resource_usage":
        if not (query.resource_id and query.metric and query.unit):
            raise ValueError("A resource ID, metric, and unit are required to forecast usage.")
        return {**intelligence.resource_usage_forecast(db, today, query.resource_id, query.metric, query.unit),
                "source": source("Spend planning", FORECASTS + "/planning")}
    report = predictive_scans.forecast_accuracy()["report"]
    link = source("Forecast Accuracy", FORECASTS + "/accuracy")
    if not report:
        return {"status": "not_run", "source": link}
    summary = fields(report, "through generated_at window_count min_history target_wape sources segments budget_replay")
    if query.search:
        summary["matching_scopes"] = page([row for row in report.get("scopes", []) if
                                          matches(query.search, row.get("subscription"), row.get("resource_group"))], query.offset)
    return {**summary, "status": "published", "source": link}


class DeploymentInput(Page):
    view: Literal["watchlist", "verification", "catalog", "meter_search", "vm_estimate"]
    change_id: Annotated[str, Field(max_length=180)] | None
    region: Annotated[str, Field(pattern=r"^[a-z][a-z0-9]{1,39}$")] | None
    sku: Search | None
    quantity: Annotated[int, Field(ge=1, le=10000)] | None
    hours_per_day: Annotated[float, Field(gt=0, le=24)] | None


def deployment_data(db: Session, user: Principal, today: date, query: DeploymentInput) -> dict:
    link = source("Deployment estimates", AZURE_FORECASTS + "/deployments")
    if query.view == "watchlist":
        snapshot = predictive_scans.scan_snapshot()
        rows = [fields(row, "id resource_id name resource_name type resource_type region sku subscription resource_group changed_at change_type estimate")
                for row in snapshot["deployments"] if matches(query.search, row.get("name"), row.get("resource_id"),
                                                            row.get("subscription"), row.get("resource_group"))]
        for row in rows:
            quote = row.pop("estimate")["quote"]
            row["estimate"] = fields(quote, "first_30_days currency period_start period_end billing_basis budget_comparison")
        return {**page(rows, query.offset), "coverage": snapshot["deployment_estimation"], "source": link}
    if query.view == "verification":
        if not query.change_id:
            raise ValueError("Find the saved deployment and pass its change ID.")
        return {**predictive_scans.deployment_verification(query.change_id), "source": link}
    if query.view == "catalog":
        return {**page(deployment_estimates.deployment_catalog(query.region), query.offset), "source": link}
    if query.view == "meter_search":
        if not query.region or not query.search or len(query.search) < 2:
            raise ValueError("An Azure region and a pricing search term are required.")
        result = deployment_estimates.deployment_meters(query.region, query.search)
        return {**page(result["meters"], query.offset), "catalog_truncated": result["truncated"], "source": link}
    if not (query.region and query.sku and query.quantity and query.hours_per_day):
        raise ValueError("Provide the VM region, SKU, instance count, and billable hours per day.")
    inputs = deployment_estimates.EstimateInput(region=query.region, sku=query.sku, quantity=query.quantity,
                                                billable_hours_per_day=query.hours_per_day)
    return {**deployment_estimates.vm_deployment_estimate(inputs), "source": link}


class QuotedMeter(ToolInput):
    id: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,64}$")]
    region: Annotated[str, Field(pattern=r"^[a-z][a-z0-9]{1,39}$")]
    search: Annotated[str, Field(min_length=2, max_length=100)]
    units_30_days: Annotated[float, Field(gt=0, le=1e15)]
    units_through_month_end: Annotated[float, Field(ge=0, le=1e15)] | None


class MeterQuoteInput(ToolInput):
    meters: Annotated[list[QuotedMeter], Field(min_length=1, max_length=10)]
    budget_id: Annotated[str, Field(max_length=250)] | None
    additional_to_forecast: bool


def deployment_quote(db: Session, user: Principal, today: date, query: MeterQuoteInput) -> dict:
    inputs = deployment_estimates.MeterEstimateInput.model_validate(query.model_dump())
    return {**deployment_estimates.deployment_meter_estimate(inputs),
            "source": source("Deployment estimates", AZURE_FORECASTS + "/deployments")}


class EvidenceInput(Page):
    view: Literal["allocation", "recommendations", "alerts", "anomalies", "resources", "sources", "readiness",
                  "import_history", "management_report", "license_plans", "license_sources", "microsoft_365_sync",
                  "renewal_delivery", "renewal_inbox", "subscription_history", "subscription_evidence", "owner_directory"]
    currency: Currency | None
    dimension: Literal["project", "department", "client", "owner"] | None
    period: Literal["daily", "weekly", "monthly"] | None
    subscription_id: Annotated[int, Field(ge=1)] | None
    provider: Search | None


def workspace_evidence(db: Session, user: Principal, today: date, query: EvidenceInput) -> dict:
    currency, view, offset = query.currency or "USD", query.view, query.offset
    link = source("Integrations", "#integrations")
    if view == "sources":
        data = integrations.integrations(db)
        return {"sources": [fields(row, "id name status checked_at succeeded_at") for row in data["sources"]],
                "azure_subscriptions": page(data["azure"], offset), "azure_billing": page(data["azure_billing"], offset),
                "last_refresh": fields(data["job"], "status as_of started_at finished_at issues"),
                "teams": data["teams"], "source": link}
    if view == "readiness":
        return {**intelligence.readiness(db), "source": link}
    if view == "import_history":
        rows = [fields(row.__dict__, "source status started_at finished_at records_seen records_inserted records_updated")
                for row in db.scalars(select(IngestionRun).order_by(IngestionRun.id.desc()).limit(20))]
        return {**page(rows, offset), "source": link}
    if view == "management_report":
        period = query.period or "daily"
        report = integrations.latest_report(period)
        return {"period": period, "report": fields(report, "as_of currency spend forecast horizons readiness"), "source": link}
    if view == "allocation":
        result = intelligence.allocation(db, today, currency, query.dimension or "project")
        groups = [row for row in result.pop("groups") if matches(query.search, row["name"])]
        return {**result, "groups": page(groups, offset), "source": source("Spend allocation", "#cloud/allocation")}
    if view == "resources":
        costs = (select(ChargeLine.resource_id, func.sum(ChargeLine.amount).label("amount"))
                 .where(ChargeLine.currency == currency, ChargeLine.usage_date.between(today - timedelta(days=27), today),
                        ChargeLine.synthetic.is_(False)).group_by(ChargeLine.resource_id).subquery())
        resources = (select(Resource, Provider.name, costs.c.amount).join(Provider, Provider.id == Resource.provider_id)
                     .outerjoin(costs, costs.c.resource_id == Resource.id).where(Resource.synthetic.is_(False))
                     .order_by(func.coalesce(costs.c.amount, 0).desc(), Resource.id))
        if query.provider:
            resources = resources.where(func.lower(Provider.name) == query.provider.lower())
        rows = [{**fields(row.__dict__, "name external_id kind location department client project status utilization_pct"),
                 "provider": provider, "recorded_spend_28d": logic.money(amount) if amount is not None else None}
                for row, provider, amount in db.execute(resources) if matches(query.search, row.name, row.external_id, row.kind)]
        return {**page(rows, offset), "currency": currency, "as_of": today, "source": source("Spend analysis", "#overview")}
    if view in {"subscription_history", "subscription_evidence"}:
        if query.subscription_id is None:
            raise ValueError("Find the subscription and pass its numeric record ID.")
        link = source("Subscription details", f"#subscriptions/{query.subscription_id}")
        if view == "subscription_history":
            rows = renewals.history(query.subscription_id, db, user)
            return {**page([fields(row, "kind actor created_at") for row in rows], offset), "source": link}
        evidence = integrations.contract_evidence(query.subscription_id, db, user)
        return {**evidence, "invoices": page([fields(row, "date currency amount") for row in evidence["invoices"]], offset), "source": link}
    if view == "license_plans":
        result = workspace_spend.microsoft_licenses(db)
        return {**fields(result, "status as_of"), "plans": page([row for row in result["rows"]
                 if matches(query.search, row.get("name"), row.get("sku"))], offset), "source": source("License evidence", "#subscriptions/licenses")}
    if view == "microsoft_365_sync":
        return {"sync": microsoft365.status(db), "source": source("Microsoft 365", "#cloud/microsoft-365")}
    if view == "license_sources":
        return {**page([fields(row, "id name status checked_at succeeded_at") for row in integrations.license_snapshots(db)], offset),
                "source": source("License evidence", "#subscriptions/licenses")}
    if view == "renewal_inbox":
        return {**page(renewals.inbox(db, user), offset), "source": source("Renewals", "#renewals")}
    if view == "renewal_delivery":
        rows = [fields(row, "subscription_id stage status updated_at") for row in integrations.delivery_history(db, user)]
        return {**page(rows, offset), "source": source("Teams delivery", "#renewals/delivery")}
    if view == "owner_directory":
        rows = [fields(row, "display_name job_title") for row in directory.directory_users(db, user)
                if matches(query.search, row["display_name"], row["job_title"])]
        return {**page(rows, offset), "source": source("Subscriptions", "#subscriptions")}
    lookup = {"recommendations": logic.recommendations, "alerts": logic.alerts, "anomalies": logic.anomalies}[view]
    return {**page(lookup(db, today, currency), offset), "currency": currency, "as_of": today,
            "source": source("Budgets and forecasts", "#cloud/budgets")}


class ScenarioInput(ToolInput):
    daily_variable: Annotated[float, Field(ge=0, le=1e10)]
    monthly_fixed: Annotated[float, Field(ge=0, le=1e10)]
    one_time: Annotated[float, Field(ge=0, le=1e10)]
    months: Annotated[int, Field(ge=1, le=12)]
    currency: Currency


def forecast_scenario(db: Session, user: Principal, today: date, query: ScenarioInput) -> dict:
    result = intelligence.client_onboarding_scenario(today, Decimal(str(query.daily_variable)),
                    Decimal(str(query.monthly_fixed)), Decimal(str(query.one_time)), query.months, query.currency)
    return {**result, "source": source("Spend planning", FORECASTS + "/planning")}


LOOKUPS = {
    "azure_forecast": (AzureForecastInput, azure_forecast,
        "Read the latest Azure tenant scan for forecast risks, resource group forecasts, billing coverage, or warning history. "
        "Use view=risk for current forecasted items, budget flags, overrun, or near-budget questions. "
        "Returns forecast and billing dates, status, currency, model, budgets, test error, and coverage."),
    "reported_spend": (SpendInput, reported_spend,
        "Get actual reported spend by vendor, service, location, resource, resource group, or Azure subscription. "
        "Use ISO dates (null defaults to the current reporting month), filters, pagination, and optional daily net spend. "
        "Use resource with a search term for individual charges and group for resource-group charges."),
    "risk_queue": (RiskInput, risk_queue,
        "Read saved risk items and decisions. Pass a risk ID to get source evidence and individual reported resource costs. "
        "Kinds distinguish Azure/workspace budgets, credit runway, renewal reviews, and observed anomalies."),
    "cost_forecast": (ForecastInput, cost_forecast,
        "Read workspace month-end spend forecasts, multi-horizon projections, credit and quota runway, "
        "resource group budgets, resource usage projections, or Forecast Accuracy and budget replay results."),
    "deployment_data": (DeploymentInput, deployment_data,
        "Read flagged Azure deployment estimates and billing verification, list Azure catalog regions or sizes, "
        "search retail meters, or calculate a Linux VM estimate from explicitly supplied usage. "
        "Use watchlist before verification to find the change ID. Retail prices and reported billed trends are distinct."),
    "deployment_quote": (MeterQuoteInput, deployment_quote,
        "Calculate a 30-day Azure deployment quote using exact meter IDs from meter_search and quantities supplied by the user. "
        "Only combine with a saved budget when the user confirms the cost is additional to that forecast."),
    "workspace_evidence": (EvidenceInput, workspace_evidence,
        "Look up spend allocation, cost recommendations, alerts, anomalies, resource inventory, source health and imports, "
        "management reports, licence plans or sync status, renewal inbox or delivery history, "
        "subscription history or invoice evidence, and the Finance owner directory."),
    "forecast_scenario": (ScenarioInput, forecast_scenario,
        "Calculate incremental onboarding costs using the user's daily variable, monthly fixed, one-time costs, period and currency."),
}


def tool_definitions() -> list[dict]:
    return [{"type": "function", "name": name, "strict": True, "description": description,
             "parameters": inputs.model_json_schema()} for name, (inputs, _, description) in LOOKUPS.items()]


def read_tool(db: Session, user: Principal, name: str, args: dict, today: date) -> dict:
    if "workspace" not in user.scopes:
        return {"error": "Workspace-wide access is required."}
    inputs, lookup, _ = LOOKUPS[name]
    try:
        query = inputs.model_validate(args)
    except ValidationError as exc:
        return {"error": "Some lookup inputs are invalid.", "fields": [".".join(map(str, error["loc"]))
                for error in exc.errors(include_input=False, include_url=False)]}
    try:
        return lookup(db, user, today, query)
    except HTTPException as exc:
        return {"error": exc.detail}
    except ValueError as exc:
        return {"error": str(exc)}
