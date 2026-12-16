"""Authenticate Azure management reads as the configured Entra service principal."""

import json
import os
import time
from dataclasses import dataclass, field
from functools import lru_cache
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID

import httpx

ARM = "https://management.azure.com"
GRAPH = "https://graph.microsoft.com"
SUBSCRIPTION_API_VERSION = "2022-12-01"


class AzureIdentityError(RuntimeError):
    """A configuration or authentication problem safe to surface in the workspace."""


@dataclass(frozen=True)
class _Credentials:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)


def _credentials(values: dict[str, str] | None = None) -> _Credentials:
    if values is None:
        values = {"tenant_id": os.getenv("MSAI_AZURE_TENANT_ID"), "client_id": os.getenv("MSAI_AZURE_CLIENT_ID"),
                  "client_secret": os.getenv("MSAI_AZURE_CLIENT_SECRET")}
    tenant_id, client_id, client_secret = (values.get(key) for key in ("tenant_id", "client_id", "client_secret"))
    if not all((tenant_id, client_id, client_secret)):
        raise AzureIdentityError("Configure MSAI_AZURE_TENANT_ID, MSAI_AZURE_CLIENT_ID and MSAI_AZURE_CLIENT_SECRET in live settings.")
    try:
        tenant_id, client_id = str(UUID(tenant_id)), str(UUID(client_id))
        workspace_tenant = os.getenv("ZIG_AZURE_TENANT_ID")
        if workspace_tenant and str(UUID(workspace_tenant)) != tenant_id:
            raise AzureIdentityError("The Azure service principal belongs to a different tenant from this workspace.")
    except ValueError as exc:
        raise AzureIdentityError("Azure tenant and application IDs must be valid UUIDs.") from exc
    return _Credentials(tenant_id, client_id, client_secret)


class _TokenSource:
    def __init__(self, credentials: _Credentials, audience: str = ARM):
        self.credentials = credentials
        self.audience = audience
        self._lock = Lock()
        self._token = ""
        self._refresh_at = 0.0

    def get(self) -> str:
        with self._lock:
            now = time.monotonic()
            if now < self._refresh_at:
                return self._token

            try:
                response = httpx.post(
                    f"https://login.microsoftonline.com/{self.credentials.tenant_id}/oauth2/v2.0/token",
                    data={"grant_type": "client_credentials", "scope": f"{self.audience}/.default",
                          "client_id": self.credentials.client_id, "client_secret": self.credentials.client_secret},
                    timeout=20,
                )
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError
            except (httpx.HTTPError, ValueError):
                raise AzureIdentityError("Could not reach Microsoft Entra to authenticate the Azure service principal.") from None

            if not response.is_success:
                codes = payload.get("error_codes")
                detail = f" (Entra error {codes[0]})" if isinstance(codes, list) and codes and isinstance(codes[0], int) else ""
                raise AzureIdentityError(f"Azure service principal authentication failed{detail}.")

            try:
                token = payload["access_token"]
                expires_in = int(payload["expires_in"])
                if not isinstance(token, str) or not token or expires_in <= 0:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                raise AzureIdentityError("Microsoft Entra returned an invalid service principal token.") from None
            self._token = token
            self._refresh_at = now + max(0, expires_in - 120)
            return token


@lru_cache(maxsize=2)
def _token_source(credentials: _Credentials, audience: str = ARM) -> _TokenSource:
    return _TokenSource(credentials, audience)


def azure_token(subscription_id: str) -> str:
    UUID(subscription_id)
    return _token_source(_credentials()).get()


def graph_token() -> str:
    from backend.integration_settings import IntegrationSettingsError, configuration
    try:
        settings, _ = configuration("microsoft365")
    except IntegrationSettingsError as exc:
        raise AzureIdentityError("Microsoft Graph credentials could not be unlocked.") from exc
    return _token_source(_credentials(settings), GRAPH).get()


def service_token(audience: str) -> str:
    return _token_source(_credentials(), audience.rstrip("/")).get()


def safe_arm_next_link(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "management.azure.com":
        raise ValueError("Azure response contains an unexpected nextLink host")
    return url


def _account(row: dict) -> dict:
    subscription_id = str(UUID(row["subscriptionId"]))
    return {"id": subscription_id, "name": row.get("displayName") or subscription_id,
            "tenant_id": str(UUID(row["tenantId"])), "state": row.get("state")}


def _read_subscriptions(subscription_id: str | None = None) -> list[dict]:
    credentials = _credentials()
    token = _token_source(credentials).get()
    path = f"/subscriptions/{subscription_id}" if subscription_id else "/subscriptions"
    url = f"{ARM}{path}?api-version={SUBSCRIPTION_API_VERSION}"
    rows = []
    try:
        with httpx.Client(timeout=35, headers={"Authorization": f"Bearer {token}"}) as client:
            while url:
                try:
                    response = client.get(url)
                except httpx.TransportError:
                    response = client.get(url)
                response.raise_for_status()
                page = response.json()
                if subscription_id:
                    rows.append(_account(page))
                    break
                rows.extend(_account(item) for item in page["value"])
                link = page.get("nextLink")
                url = safe_arm_next_link(link) if link else None
    except httpx.HTTPStatusError as exc:
        raise AzureIdentityError(f"The service principal could not read Azure subscriptions (HTTP {exc.response.status_code}).") from None
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise AzureIdentityError("Azure subscription discovery failed for the service principal.") from None
    return [row for row in rows if row["tenant_id"] == credentials.tenant_id]


def list_azure_subscriptions() -> list[dict]:
    return _read_subscriptions()


def azure_account(subscription_id: str) -> dict:
    subscription_id = str(UUID(subscription_id))
    accounts = _read_subscriptions(subscription_id)
    if not accounts or accounts[0]["id"] != subscription_id:
        raise AzureIdentityError("The configured subscription is outside the service principal's tenant or access scope.")
    return accounts[0]


def expected_subscriptions() -> dict[str, str]:
    """Approved tenant inventory used to report scopes the credential cannot see."""
    try:
        raw = json.loads(os.getenv("ZIG_AZURE_SUBSCRIPTION_ROSTER", "{}"))
        return {str(UUID(key)): str(name)[:160] for key, name in raw.items()}
    except (ValueError, AttributeError, TypeError):
        raise AzureIdentityError("The configured Azure subscription roster is invalid.") from None
