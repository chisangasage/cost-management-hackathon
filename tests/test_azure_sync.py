from datetime import date

from backend.azure_sync import load_tenant_costs
from backend.ingest import import_records
from backend.models import ChargeLine, Subscription
from backend.schemas import ChargeInput, ImportInput
from test_system import app, client_with_db
from backend.database import get_db

SUB = "11111111-1111-1111-1111-111111111111"
HEADER = "Date,SubscriptionId,SubscriptionName,ResourceGroup,ResourceId,BillingCurrencyCode,CostInBillingCurrency,BillingStatus\n"


def write(path, rows):
    path.write_text(HEADER + "".join(f"{day},{SUB},ZigOS-Prod,rg,/subscriptions/{SUB}/resourcegroups/rg/vm{n},USD,{amount},reported\n"
                                      for n, (day, amount) in enumerate(rows)))


def test_loads_every_subscription_once_and_updates_revised_amounts(tmp_path):
    _, factory = client_with_db()
    try:
        snapshot = tmp_path / "azure.csv"
        write(snapshot, [("2026-12-01", "10.5"), ("2026-12-02", "4")])
        with factory() as db:
            assert load_tenant_costs(db, snapshot)["records_inserted"] == 2
            assert load_tenant_costs(db, snapshot)["records_inserted"] == 0
            write(snapshot, [("2026-12-01", "12"), ("2026-12-02", "4")])
            assert load_tenant_costs(db, snapshot)["records_updated"] == 1
            assert sum(row.amount for row in db.query(ChargeLine)) == 16
            assert db.query(Subscription).filter(Subscription.external_account_id == SUB).one().name == "ZigOS-Prod"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_skips_days_the_cost_management_import_already_has(tmp_path):
    _, factory = client_with_db()
    try:
        snapshot = tmp_path / "azure.csv"
        write(snapshot, [("2026-12-01", "10"), ("2026-12-02", "4")])
        with factory() as db:
            import_records(db, ImportInput(source=f"azure-query:{SUB}", records=[ChargeInput(
                provider="Azure", source_key="q1", usage_date=date(2026, 12, 1), amount=10, currency="USD", subscription_external_id=SUB)]))
            result = load_tenant_costs(db, snapshot)
            assert (result["records_inserted"], result["skipped_already_imported"]) == (1, 1)
            assert sum(row.amount for row in db.query(ChargeLine)) == 14
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_missing_snapshot_is_explained(tmp_path):
    _, factory = client_with_db()
    try:
        with factory() as db:
            assert load_tenant_costs(db, tmp_path / "none.csv") == {"loaded": False, "reason": "No Azure billing snapshot yet. Run the tenant billing refresh first."}
    finally:
        app.dependency_overrides.pop(get_db, None)
