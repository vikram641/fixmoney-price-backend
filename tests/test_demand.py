import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest
from api import demand

@pytest.fixture
def setup(monkeypatch):
    db = MagicMock()
    db.system_configs.find_one = AsyncMock(return_value={"enabled": True})
    db.search_popularity.find_one = AsyncMock(return_value={"search_count": 3})
    db.collection_queue.find_one = AsyncMock(return_value=None)
    db.collection_queue.count_documents = AsyncMock(return_value=0)
    db.collection_queue.update_one = AsyncMock(return_value=MagicMock(upserted_id="new"))
    redis = MagicMock()
    redis.eval = AsyncMock(return_value=1)
    monkeypatch.setattr(demand.settings, "collection_enabled", True)
    monkeypatch.setattr(demand, "client", lambda: redis)
    return db, redis

def run(db, query="  Amul   Milk ", platforms=None):
    return asyncio.run(demand.admit_demand(db, query, "122001", 28.46, 77.06,
        platforms if platforms is not None else ["blinkit", "zepto", "flipkart"]))

def test_admission(setup):
    db, redis = setup
    assert run(db)
    doc = db.collection_queue.update_one.call_args.args[1]["$setOnInsert"]
    assert doc["query_key"] == "amul milk"
    assert doc["priority"] == 20
    assert doc["status"] == "PENDING"
    assert doc["source"] == "public_demand"
    redis.eval.assert_awaited_once()

@pytest.mark.parametrize("reason", ["disabled", "low_demand", "duplicate", "queue_full", "budget"])
def test_denied(setup, reason):
    db, redis = setup
    if reason == "disabled":
        db.system_configs.find_one.return_value = None
    elif reason == "low_demand":
        db.search_popularity.find_one.return_value = {"search_count": 2}
    elif reason == "duplicate":
        db.collection_queue.find_one.return_value = {"status": "DONE"}
    elif reason == "queue_full":
        db.collection_queue.count_documents.return_value = 20
    else:
        redis.eval.return_value = 0
    assert not run(db)
    db.collection_queue.update_one.assert_not_awaited()

@pytest.mark.parametrize("query", ["", "a", "a"*81, "https://example.com", "---"])
def test_invalid_query(setup, query):
    db, redis = setup
    assert not run(db, query)
    redis.eval.assert_not_awaited()

def test_platform_subset_denied(setup):
    db, redis = setup
    assert not run(db, platforms=["blinkit"])
    redis.eval.assert_not_awaited()

def test_redis_unavailable(setup, monkeypatch):
    db, redis = setup
    monkeypatch.setattr(demand, "client", lambda: None)
    assert not run(db)
    db.collection_queue.update_one.assert_not_awaited()
