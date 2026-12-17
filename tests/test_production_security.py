import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from api import rate_limit as rl
from api import main


@pytest.mark.parametrize("method,path,expected", [
    ("GET", "/v1/cities", ("cities", 60, False)),
    ("GET", "/v1/admin/platform-health", ("admin", 30, True)),
    ("GET", "/v1/products/search", ("search", 60, False)),
])
def test_rate_limit_policy(method, path, expected):
    assert rl.policy(method, path) == expected


def request(path, token=""):
    return SimpleNamespace(method="GET", url=SimpleNamespace(path=path),
                           headers={"x-collection-token": token},
                           client=SimpleNamespace(host="127.0.0.1"))


@pytest.mark.parametrize("production", [True, False])
def test_search_redis_outage(monkeypatch, production):
    monkeypatch.setattr(rl.settings, "production_mode", production)
    monkeypatch.setattr(rl, "client", lambda: None)
    downstream = AsyncMock(return_value="allowed")
    result = asyncio.run(rl.rate_limit(request("/v1/products/search"), downstream))
    if production:
        assert result.status_code == 503
        downstream.assert_not_awaited()
    else:
        assert result == "allowed"


@pytest.mark.parametrize("path", ["/search", "/location", "/history", "/history/products"])
@pytest.mark.parametrize("token", ["", "wrong", "é"])
def test_legacy_denies_invalid_token(monkeypatch, path, token):
    monkeypatch.setattr(main.settings, "production_mode", True)
    monkeypatch.setattr(main.settings, "collection_token", "test-secret-" * 4)
    downstream = AsyncMock()
    result = asyncio.run(main.protect_legacy_routes(request(path, token), downstream))
    assert result.status_code == 403
    downstream.assert_not_awaited()


def test_public_search_does_not_require_token(monkeypatch):
    monkeypatch.setattr(main.settings, "production_mode", True)
    downstream = AsyncMock(return_value="allowed")
    assert asyncio.run(main.protect_legacy_routes(
        request("/v1/products/search"), downstream)) == "allowed"
