import hashlib
import json
import os
import time
from datetime import date, datetime, time as clock_time, timezone
from decimal import Decimal

import httpx

from backend.connectors.base import CostConnector
from backend.schemas import ChargeInput


class OpenAICostConnector(CostConnector):
    endpoint = "https://api.openai.com/v1/organization/costs"

    def __init__(self, admin_key: str | None = None, client: httpx.Client | None = None):
        self.admin_key = admin_key or os.getenv("OPENAI_ADMIN_KEY")
        self.client = client or httpx.Client(timeout=30)

    def health_check(self) -> bool:
        return bool(self.admin_key)

    def fetch(self, start: date, end: date) -> list[dict]:
        if not self.health_check():
            raise ValueError("OPENAI_ADMIN_KEY is required")
        if end <= start:
            raise ValueError("end must be after start")
        params = {
            "start_time": int(datetime.combine(start, clock_time(), timezone.utc).timestamp()),
            "end_time": int(datetime.combine(end, clock_time(), timezone.utc).timestamp()),
            "limit": 180,
            "group_by": "line_item",
        }
        pages = []
        while True:
            for attempt in range(3):
                response = self.client.get(self.endpoint, params=params, headers={"Authorization": f"Bearer {self.admin_key}"})
                if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                response.raise_for_status()
                break
            page = response.json()
            pages.append(page)
            if not page.get("has_more"):
                break
            cursor = page.get("next_page")
            if not cursor:
                raise ValueError("OpenAI response indicates more pages but has no next_page cursor")
            params["page"] = cursor
        return pages

    def normalize(self, pages: list[dict]) -> list[ChargeInput]:
        charges = []
        for page in pages:
            for bucket in page.get("data", []):
                usage_date = datetime.fromtimestamp(bucket["start_time"], timezone.utc).date()
                seen: dict[str, int] = {}
                for result in bucket.get("results", []):
                    amount = result["amount"]
                    identity = {"date": usage_date.isoformat(), **{key: result.get(key) for key in ("line_item", "model", "token_type", "project_id", "api_key_id", "api_source", "user_id")}}
                    fingerprint = json.dumps(identity, sort_keys=True)
                    occurrence = seen.get(fingerprint, 0)
                    seen[fingerprint] = occurrence + 1
                    source_key = "openai:" + hashlib.sha256(f"{fingerprint}:{occurrence}".encode()).hexdigest()
                    charges.append(ChargeInput(provider="OpenAI", source_key=source_key, usage_date=usage_date, amount=Decimal(str(amount["value"])), currency=amount["currency"], charge_type="usage", resource_external_id=result.get("project_id")))
        return charges

