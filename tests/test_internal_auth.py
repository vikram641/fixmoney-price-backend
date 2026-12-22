import asyncio
import pytest
from fastapi import HTTPException
from api.config import settings
from api.watchlist import authorize
from api.platform_health import platform_health


@pytest.mark.parametrize("token", ["", "wrong", "é", "🔒"])
def test_watchlist_rejects_invalid_token(monkeypatch, token):
    monkeypatch.setattr(settings, "collection_token", "a" * 32)
    with pytest.raises(HTTPException) as exc:
        authorize(token)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("token", ["", "wrong", "é", "🔒"])
def test_admin_rejects_invalid_token(monkeypatch, token):
    monkeypatch.setattr(settings, "collection_token", "a" * 32)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(platform_health(token))
    assert exc.value.status_code == 403


def test_watchlist_accepts_valid_token(monkeypatch):
    monkeypatch.setattr(settings, "collection_token", "a" * 32)
    authorize("a" * 32)
