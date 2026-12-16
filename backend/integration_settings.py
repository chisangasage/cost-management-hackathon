"""Workspace-managed integration settings shared by the API and the worker."""

import base64
import json
import os
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from backend.database import SessionLocal
from backend.models import OperationState, utcnow
from backend.operational import data_directory, state_record

ENTRA_FIELDS = {"tenant_id": "MSAI_AZURE_TENANT_ID", "client_id": "MSAI_AZURE_CLIENT_ID",
                "client_secret": "MSAI_AZURE_CLIENT_SECRET"}
ENVIRONMENT_FIELDS = {
    "microsoft365": ENTRA_FIELDS,
    "azure-devops": {"organization": "ZIG_AZURE_DEVOPS_ORG"},
    "openai": {"admin_key": "OPENAI_ADMIN_KEY"},
    "claude": {"analytics_key": "ANTHROPIC_ANALYTICS_KEY"},
    "teams": {"workflow_url": "ZIG_TEAMS_RENEWAL_WORKFLOW_URL", "finance_recipient": "ZIG_TEAMS_FINANCE_RECIPIENT"},
}
_key_lock = Lock()


class IntegrationSettingsError(ValueError):
    pass


def _local_key_path() -> Path:
    return data_directory() / ".integration-key"


def _cipher(*, create: bool = False) -> Fernet:
    raw = os.getenv("ZIG_INTEGRATIONS_KEY") or os.getenv("ZIG_SESSION_KEY")
    try:
        if raw:
            Fernet(raw.encode())
            derived = sha256(b"zig-integrations\0" + base64.urlsafe_b64decode(raw)).digest()
            return Fernet(base64.urlsafe_b64encode(derived))
        if os.getenv("ZIG_HOSTED") != "1":
            path = _local_key_path()
            with _key_lock:
                if create and not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as key_file:
                            key_file.write(Fernet.generate_key())
                    except FileExistsError:
                        pass
                return Fernet(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise IntegrationSettingsError("The integration encryption key is unavailable or invalid.") from exc
    raise IntegrationSettingsError("Set ZIG_INTEGRATIONS_KEY in the API and worker settings.")


def _key(source: str) -> str:
    return f"integration:{source}"


def _configured_from_env(source: str) -> dict[str, str]:
    values = {name: os.getenv(env, "").strip() for name, env in ENVIRONMENT_FIELDS[source].items()}
    if source == "claude" and not values["analytics_key"]:
        values["analytics_key"] = os.getenv("ANTHROPIC_ADMIN_KEY", "").strip()
    return values


def _decode(source: str, record: dict) -> dict[str, str]:
    if not record.get("encrypted"):
        return _configured_from_env(source)
    try:
        payload = json.loads(_cipher().decrypt(record["encrypted"].encode()))
    except (InvalidToken, ValueError) as exc:
        raise IntegrationSettingsError("Saved integration settings could not be unlocked.") from exc
    if payload.get("source") != source:
        raise IntegrationSettingsError("Saved integration settings do not match this provider.")
    return payload["values"]


def configuration(source: str, db: Session | None = None) -> tuple[dict[str, str], dict]:
    if db is None:
        with SessionLocal() as session:
            return configuration(source, session)
    row = db.get(OperationState, _key(source))
    record = row.payload if row else {}
    return _decode(source, record), record


def validate_workflow_url(value: str) -> None:
    url = urlsplit(value)
    host = url.hostname or ""
    if (url.scheme != "https" or not host.endswith((".api.powerplatform.com", ".logic.azure.com"))
            or url.port not in (None, 443) or url.username or url.password or url.fragment
            or not url.path or not value.isascii() or re.search(r"[\s\\]", value)):
        raise IntegrationSettingsError("Enter the HTTPS callback URL from an authenticated Teams workflow.")


def save_configuration(source: str, supplied: dict[str, str], actor: str) -> None:
    keys = ENVIRONMENT_FIELDS[source]
    if not supplied or set(supplied) - set(keys) or any(not value.strip() or len(value) > 4096
            or re.search(r"[\x00-\x1f\x7f]", value) for value in supplied.values()):
        raise IntegrationSettingsError("Enter valid settings for this integration.")
    with state_record(_key(source), update=True) as record:
        current = _decode(source, record)
        values = {**current, **{key: value.strip() for key, value in supplied.items()}}
        required = set(keys) - ({"finance_recipient"} if source == "teams" else set())
        if any(not values.get(key) for key in required):
            raise IntegrationSettingsError("Complete the required connection settings.")
        if source == "microsoft365":
            try:
                values.update(tenant_id=str(UUID(values["tenant_id"])), client_id=str(UUID(values["client_id"])))
                tenant = os.getenv("ZIG_AZURE_TENANT_ID") or os.getenv("MSAI_AZURE_TENANT_ID")
                if tenant and UUID(tenant) != UUID(values["tenant_id"]):
                    raise IntegrationSettingsError("Use an Entra application from this workspace's tenant.")
            except ValueError as exc:
                if isinstance(exc, IntegrationSettingsError):
                    raise
                raise IntegrationSettingsError("Enter valid Entra tenant and application IDs.") from exc
        if source == "azure-devops":
            org = values["organization"].rstrip("/").removeprefix("https://dev.azure.com/")
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,79}", org):
                raise IntegrationSettingsError("Use an Azure DevOps organization name or its dev.azure.com URL.")
            values["organization"] = org
        if source == "teams":
            validate_workflow_url(values["workflow_url"])
            if "sig" in parse_qs(urlsplit(values["workflow_url"]).query, keep_blank_values=True):
                raise IntegrationSettingsError("Use an OAuth-protected workflow URL instead of a signed callback.")
            recipient = values.get("finance_recipient")
            if recipient and not re.fullmatch(r"[a-fA-F0-9-]{36}|[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", recipient):
                raise IntegrationSettingsError("Enter a Finance email address or Entra object ID.")
        if values == current and record.get("encrypted"):
            return
        encrypted = _cipher(create=True).encrypt(json.dumps({"source": source, "values": values}).encode()).decode()
        record.clear()
        record.update(encrypted=encrypted, updated_at=utcnow().isoformat(), updated_by=actor)


def record_teams_test(revision: str, status: str) -> None:
    with state_record(_key("teams"), update=True) as record:
        if record.get("updated_at") == revision:
            record.update(test_status=status, tested_at=utcnow().isoformat())
            if status == "delivered":
                record["verified_at"] = record["tested_at"]


def enable_teams(enabled: bool) -> None:
    with state_record(_key("teams"), update=True) as record:
        if not record.get("encrypted") or (enabled and not record.get("verified_at")):
            raise IntegrationSettingsError("Save and verify the Teams workflow before changing delivery.")
        record["enabled"] = enabled
