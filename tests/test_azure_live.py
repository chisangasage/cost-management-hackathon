from datetime import date
from decimal import Decimal

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.connectors.azure_costs import AzureCostConnector, upsert_inventory
from backend.connectors.azure_metrics import fetch_vm_cpu, upsert_vm_cpu
from backend.database import Base
from backend.ingest import import_records
from backend.models import ChargeLine, Resource, Subscription, UsageDaily
from backend.schemas import ImportInput

SUBSCRIPTION = "10000000-0000-4000-8000-000000000010"
RESOURCE = f"/subscriptions/{SUBSCRIPTION}/resourcegroups/zig/providers/microsoft.compute/virtualmachines/vm-1"


def test_azure_cost_query_and_inventory_are_account_scoped():
    requests = []

    def handle(request: httpx.Request):
        requests.append(request)
        if "ResourceGraph" in str(request.url):
            return httpx.Response(200, json={"data": [{"id": RESOURCE.upper(), "name": "vm-1", "type": "microsoft.compute/virtualmachines", "location": "WestEurope", "tags": {"Owner": "Platform", "Department": "Engineering"}}], "count": 1})
        return httpx.Response(200, json={"properties": {"columns": [{"name": "PreTaxCost"}, {"name": "ResourceId"}, {"name": "UsageDate"}, {"name": "Currency"}], "rows": [[12.5, RESOURCE.upper(), 20261201, "USD"]], "nextLink": None}})

    connector = AzureCostConnector(SUBSCRIPTION, client=httpx.Client(transport=httpx.MockTransport(handle)), token_getter=lambda _: "test-token")
    pages = connector.fetch(date(2026, 12, 1), date(2026, 12, 2))
    records = connector.normalize(pages)
    assert len(records) == 1
    assert records[0].amount == Decimal("12.5")
    assert records[0].resource_external_id == RESOURCE
    assert records[0].subscription_external_id == SUBSCRIPTION
    assert str(requests[0].url).startswith(f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/")
    assert connector.fetch_inventory()[0]["name"] == "vm-1"

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        assert upsert_inventory(db, SUBSCRIPTION, "MCPP Subscription", connector.fetch_inventory()) == 1
        first = import_records(db, ImportInput(source="azure-query", records=records))
        second = import_records(db, ImportInput(source="azure-query", records=records))
        assert first["records_inserted"] == 1
        assert second["unchanged"] == 1
        resource = db.scalar(select(Resource).where(Resource.external_id == RESOURCE))
        account = db.scalar(select(Subscription).where(Subscription.external_account_id == SUBSCRIPTION))
        charge = db.scalar(select(ChargeLine))
        assert resource.owner == "Platform"
        assert resource.location == "westeurope"
        assert account.name == "MCPP Subscription"
        assert charge.subscription_id == account.id


def test_vm_cpu_import_is_scoped_and_idempotent():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        upsert_inventory(db, SUBSCRIPTION, "MCPP Subscription", [
            {"id": RESOURCE, "name": "vm-1", "type": "microsoft.compute/virtualmachines", "tags": {}},
        ])
        resource = db.scalar(select(Resource).where(Resource.external_id == RESOURCE))
        other = Resource(provider_id=resource.provider_id, external_id="/subscriptions/other/resourcegroups/zig/providers/microsoft.compute/virtualmachines/no", name="other", kind="microsoft.compute/virtualmachines")
        db.add(other)
        db.commit()
        calls = []

        def handle(request: httpx.Request):
            calls.append(request)
            return httpx.Response(200, json={"value": [{"name": {"value": "Percentage CPU"}, "unit": "Percent", "timeseries": [{"data": [
                {"timeStamp": f"2026-11-{day:02d}T00:00:00Z", "average": 2.5} for day in range(20, 29)
            ]}]}]})

        records, _, errors = fetch_vm_cpu(SUBSCRIPTION, [resource, other], date(2026, 11, 20), date(2026, 11, 29), httpx.Client(transport=httpx.MockTransport(handle)), lambda _: "test")
        assert len(calls) == 1
        assert str(calls[0].url).startswith(f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/")
        assert len(records) == 9 and errors == []
        assert upsert_vm_cpu(db, records, "azure-monitor:test", date(2026, 11, 29))["records_inserted"] == 9
        assert upsert_vm_cpu(db, records, "azure-monitor:test", date(2026, 11, 29))["unchanged"] == 9
        assert db.scalar(select(Resource.utilization_pct).where(Resource.id == resource.id)) == Decimal("2.50")
        assert db.query(UsageDaily).count() == 9

