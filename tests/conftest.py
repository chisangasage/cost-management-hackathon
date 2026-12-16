import os

import pytest

# The suite uses disposable databases and explicitly mocks provider or user access.
os.environ["ZIG_ENV_FILE"] = ".pytest_cache/test-environment"
os.environ["ZIG_DATA_MODE"] = "live"
if os.getenv("ZIG_TEST_POSTGRES") != "1":
    os.environ["DATABASE_URL"] = "sqlite://"


@pytest.fixture
def workspace_user(monkeypatch):
    from backend.auth import ALL_SCOPES, Principal, current_user
    from backend.main import app

    user = Principal("test-finance", "Test Finance", None, None, ALL_SCOPES)
    monkeypatch.setitem(app.dependency_overrides, current_user, lambda: user)
    return user
