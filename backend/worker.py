"""Schedule forecast scans and the Africa/Lusaka daily refresh."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from backend.daily_job import run_daily
from backend.database import verify_live_database
from backend.models import utcnow
from backend.operational import business_date, state_record
from backend.predictive_scans import _run_due_scan

logger = logging.getLogger(__name__)


def _daily_due(now: datetime) -> bool:
    with state_record("daily-job") as state:
        if state.get("status") == "queued":
            return True
        if state.get("status") == "running" and state.get("started_at"):
            return utcnow() - datetime.fromisoformat(state["started_at"]) > timedelta(hours=2)
        if state.get("status") == "failed" and state.get("finished_at"):
            return utcnow() - datetime.fromisoformat(state["finished_at"]) > timedelta(hours=1)
        if state.get("status") == "partial" and state.get("finished_at") and any(
            row.get("cost") == "rate_limited" for row in state.get("azure", [])
        ) and utcnow() - datetime.fromisoformat(state["finished_at"]) > timedelta(hours=3):
            return True
        return now.hour >= 8 and state.get("as_of") != now.date().isoformat()


def _daily():
    try:
        with state_record("daily-job") as state:
            manual = state.get("manual", False)
        result = run_daily(business_date(), force=manual)
        logger.info("Daily refresh %s", result["status"])
    except Exception:
        with state_record("daily-job", update=True) as state:
            state.update(status="failed", finished_at=utcnow().isoformat(),
                         issues={"job": "The daily refresh stopped unexpectedly."})
        logger.exception("Daily refresh failed")


def main():
    verify_live_database()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    with ThreadPoolExecutor(max_workers=2) as pool:
        scan = daily = None
        while True:
            try:
                if scan is None or scan.done():
                    if scan and scan.exception():
                        logger.error("Forecast scheduler failed", exc_info=scan.exception())
                    scan = pool.submit(_run_due_scan)
                if (daily is None or daily.done()) and _daily_due(datetime.now(ZoneInfo("Africa/Lusaka"))):
                    daily = pool.submit(_daily)
            except Exception:
                logger.exception("Could not schedule the next refresh")
            time.sleep(15)


if __name__ == "__main__":
    main()
