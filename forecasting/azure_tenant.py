"""Read resource-group inventory, billing history and budgets in a single Azure tenant."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

import httpx

from backend.connectors.azure_costs import AzureCostConnector
from backend.connectors.azure_identity import AzureIdentityError, azure_token, expected_subscriptions, list_azure_subscriptions
from forecasting.azure_billing import billing_store, refresh_subscription
from forecasting.data import Scope
from forecasting.deployment_changes import CHANGE_QUERY, parse_deployment_changes


class ScanError(RuntimeError):
    """A user-visible problem with the Azure scan."""


@dataclass
class SubscriptionScan:
    subscription_id: str
    name: str
    groups: list[dict] | None
    costs: dict[Scope, dict[date, Decimal]] | None
    budgets: list[dict] | None
    issues: list[str]
    deployment_changes: list[dict] = field(default_factory=list)
    resource_costs: dict = field(default_factory=dict)
    billing_status: str | None = None


def _tenant_subscriptions() -> list[tuple[str, str]]:
    try:
        accounts = list_azure_subscriptions()
    except AzureIdentityError as exc:
        raise ScanError(str(exc)) from exc
    subscriptions = sorted({account["id"]: account["name"] for account in accounts
                            if account["state"] == "Enabled"}.items())
    if not subscriptions:
        raise ScanError("The Azure service principal has no readable enabled subscriptions in this tenant.")
    return subscriptions


def _issue(action: str, error: Exception) -> str:
    code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
    reason = {401: "sign-in required", 403: "access denied", 429: "Azure rate limit"}.get(code, "request unavailable")
    return f"{action} — {reason}"


def _scan_subscription(account: tuple[str, str], start: date, end: date) -> SubscriptionScan:
    subscription_id, name = account
    report = SubscriptionScan(subscription_id, name, None, None, None, [])
    try:
        token = azure_token(subscription_id)
    except AzureIdentityError as exc:
        report.issues.append(str(exc))
        return report
    with httpx.Client(timeout=24) as client:
        azure = AzureCostConnector(subscription_id, client=client, token_getter=lambda _: token)
        for field, label, fetch in (
            ("groups", "Resource groups", azure.fetch_resource_groups),
            ("deployment_changes", "Deployment changes",
             lambda: parse_deployment_changes(azure._resource_graph(CHANGE_QUERY), subscription_id, name)),
            ("budgets", "Azure budgets", azure.fetch_budgets),
        ):
            try:
                setattr(report, field, fetch())
            except (httpx.HTTPError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
                report.issues.append(_issue(label, exc))
    refresh = refresh_subscription(billing_store, subscription_id, name, end)
    report.billing_status = refresh["status"]
    costs, report.resource_costs = billing_store.history(subscription_id, start, end)
    if costs or report.billing_status in {"collected", "group_only", "no_cost_rows"}:
        report.costs = costs
    if report.billing_status not in {"collected", "group_only", "no_cost_rows"}:
        report.issues.append(f"Billing history — {report.billing_status.replace('_', ' ')}")
    return report


def scan_tenant(today: date) -> list[SubscriptionScan]:
    accounts = _tenant_subscriptions()
    start = today - timedelta(days=120)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda account: _scan_subscription(account, start, today), accounts))
    discovered = {account[0] for account in accounts}
    results.extend(SubscriptionScan(key, name, None, None, None, ["The Azure identity cannot see this subscription."])
                   for key, name in expected_subscriptions().items() if key not in discovered)
    return results
