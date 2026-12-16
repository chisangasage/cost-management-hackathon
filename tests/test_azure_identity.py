from urllib.parse import parse_qs

import httpx
import pytest

from backend.connectors import azure_identity
from backend.connectors.microsoft_licenses import read_licenses
from forecasting.azure_tenant import _tenant_subscriptions


TENANT = "10000000-0000-4000-8000-000000000001"
CLIENT = "10000000-0000-4000-8000-000000000002"
SUBSCRIPTION = "10000000-0000-4000-8000-000000000003"
OTHER_TENANT = "10000000-0000-4000-8000-000000000004"


def test_service_principal_discovers_its_tenant_and_reuses_token(monkeypatch):
    monkeypatch.setenv("MSAI_AZURE_TENANT_ID", TENANT)
    monkeypatch.setenv("MSAI_AZURE_CLIENT_ID", CLIENT)
    monkeypatch.setenv("MSAI_AZURE_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("ZIG_AZURE_TENANT_ID", TENANT)
    azure_identity._token_source.cache_clear()
    accounts = {"subscriptionId": SUBSCRIPTION, "displayName": "Accessible subscription", "tenantId": TENANT, "state": "Enabled"}
    requests = []

    def response_for(request):
        requests.append(request)
        if request.url.host == "login.microsoftonline.com":
            fields = parse_qs(request.content.decode())
            assert fields["grant_type"] == ["client_credentials"]
            assert fields["client_id"] == [CLIENT]
            assert fields["scope"] == ["https://management.azure.com/.default"]
            return httpx.Response(200, json={"access_token": "service-principal-token", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer service-principal-token"
        if request.url.params.get("page"):
            return httpx.Response(200, json={"value": [accounts]})
        return httpx.Response(200, json={"value": [{**accounts, "tenantId": OTHER_TENANT}],
                                         "nextLink": "https://management.azure.com/subscriptions?page=2"})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response_for), **kwargs))

    def post(url, **kwargs):
        timeout = kwargs.pop("timeout")
        with httpx.Client(timeout=timeout) as client:
            return client.post(url, **kwargs)

    monkeypatch.setattr(httpx, "post", post)
    assert _tenant_subscriptions() == [(SUBSCRIPTION, "Accessible subscription")]
    assert azure_identity.azure_token(SUBSCRIPTION) == "service-principal-token"
    assert sum(req.url.host == "login.microsoftonline.com" for req in requests) == 1


def test_missing_or_cross_tenant_service_credentials_fail_closed(monkeypatch):
    monkeypatch.setenv("MSAI_AZURE_TENANT_ID", TENANT)
    monkeypatch.setenv("MSAI_AZURE_CLIENT_ID", CLIENT)
    monkeypatch.delenv("MSAI_AZURE_CLIENT_SECRET", raising=False)
    with pytest.raises(azure_identity.AzureIdentityError, match="Configure MSAI_AZURE"):
        azure_identity.azure_token(SUBSCRIPTION)
    monkeypatch.setenv("MSAI_AZURE_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("ZIG_AZURE_TENANT_ID", OTHER_TENANT)
    with pytest.raises(azure_identity.AzureIdentityError, match="different tenant"):
        azure_identity.azure_token(SUBSCRIPTION)


def test_graph_licences_read_seats_and_never_forward_the_token_to_other_hosts():
    requests = []
    next_page = "https://graph.microsoft.com/v1.0/subscribedSkus?$skiptoken=page2"

    def response_for(request):
        requests.append(request)
        assert request.url.host == "graph.microsoft.com"
        assert request.headers["Authorization"] == "Bearer graph-token"
        if request.url.params.get("$skiptoken"):
            return httpx.Response(200, json={"value": []})
        return httpx.Response(200, json={"value": [{"id": "sku-row", "skuPartNumber": "SPB", "consumedUnits": 4,
                                                  "prepaidUnits": {"enabled": 5}, "capabilityStatus": "Enabled"}],
                                         "@odata.nextLink": next_page})

    with httpx.Client(transport=httpx.MockTransport(response_for)) as client:
        assert read_licenses(client, "graph-token") == [{"id": "sku-row", "sku": "SPB", "name": "Microsoft 365 Business Premium",
                                                        "enabled": 5, "assigned": 4, "status": "Enabled"}]
        assert len(requests) == 2
        requests.clear()
        next_page = "https://example.com/v1.0/subscribedSkus"
        with pytest.raises(ValueError, match="invalid licence page"):
            read_licenses(client, "graph-token")
        assert len(requests) == 1
