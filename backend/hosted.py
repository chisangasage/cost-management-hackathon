"""Initialize the staging schema and supervise the web and job processes."""

import os
import signal
import subprocess
import sys
import time

from alembic import command
from alembic.config import Config

from backend.auth import settings
from backend.operational import data_directory, exclusive_job


def migrate():
    for _ in range(60):
        with exclusive_job("schema-migrations") as acquired:
            if acquired:
                command.upgrade(Config("alembic.ini"), "head")
                return
        time.sleep(2)
    raise RuntimeError("Timed out waiting for the database migration lock.")


def main():
    settings()
    data_directory().mkdir(parents=True, exist_ok=True)
    migrate()
    processes = []
    stopping = False

    def stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0",
                                           "--port", os.getenv("PORT", "8000"), "--no-access-log"]))
        processes.append(subprocess.Popen([sys.executable, "-m", "backend.worker"]))
        while not stopping:
            if any(process.poll() is not None for process in processes):
                raise SystemExit("A Cost Management process stopped. Restart the container.")
            time.sleep(1)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()
