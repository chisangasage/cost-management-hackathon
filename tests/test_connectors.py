from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from backend.connectors.csv_costs import read_cost_csv
from backend.connectors.openai_costs import OpenAICostConnector


def test_csv_import_with_stable_source_key():
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        file = Path(directory) / "charges.csv"
        file.write_text("source_key,date,provider,resource_id,cost,currency\nline-1,2026-12-01,Azure,vm-1,3.60,USD\n", encoding="utf-8")
        rows = read_cost_csv(file)
    assert rows[0].source_key == "line-1"
    assert rows[0].amount == Decimal("3.60")
    assert rows[0].resource_external_id == "vm-1"


def test_openai_costs_connector_paginates_and_uses_stable_key():
    start = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    requests = []

    def handle(request: httpx.Request):
        requests.append(request)
        page = request.url.params.get("page")
        result = {"amount": {"value": 1.25 if page else 1.0, "currency": "usd"}, "line_item": "input tokens", "model": "demo", "project_id": "proj-1"}
        return httpx.Response(200, json={"data": [{"start_time": start, "results": [result]}], "has_more": not bool(page), "next_page": "page-2" if not page else None})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    connector = OpenAICostConnector(admin_key="test", client=client)
    pages = connector.fetch(date(2026, 12, 1), date(2026, 12, 3))
    records = connector.normalize(pages)
    assert len(requests) == 2
    assert len(records) == 2
    assert records[0].source_key == records[1].source_key
    assert records[0].currency == "USD"
    assert records[1].amount == 1.25

