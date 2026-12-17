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
    redis.set = AsyncMock(return_value=True)
    redis.eval = AsyncMock(side_effect=lambda script, *args: 3 if script == demand.VOTE else 1)
    monkeypatch.setattr(demand.settings, "collection_enabled", True)
    monkeypatch.setattr(demand, "client", lambda: redis)
    return db, redis

def run(db, query="  Amul   Milk ", platforms=None):
    return asyncio.run(demand.admit_demand(db, query, "122001", 28.46, 77.06,
        platforms if platforms is not None else ["blinkit", "zepto", "flipkart"], identity="192.0.2.1"))

def test_admission(setup):
    db, redis = setup
    assert run(db)
    doc = db.collection_queue.update_one.call_args.args[1]["$setOnInsert"]
    assert doc["query_key"] == "amul milk"
    assert doc["priority"] == 20
    assert doc["status"] == "PENDING"
    assert doc["source"] == "public_demand"
    assert redis.eval.await_count == 3

@pytest.mark.parametrize("reason", ["disabled", "low_demand", "duplicate", "queue_full", "budget"])
def test_denied(setup, reason):
    db, redis = setup
    if reason == "disabled":
        db.system_configs.find_one.return_value = None
    elif reason == "low_demand":
        redis.eval.side_effect = None
        redis.eval.return_value = 2
    elif reason == "duplicate":
        db.collection_queue.find_one.return_value = {"status": "DONE"}
    elif reason == "queue_full":
        db.collection_queue.count_documents.return_value = 20
    else:
        redis.eval.side_effect = [3, 0, 1]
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


def test_missing_identity_denied(setup):
    db, redis = setup
    assert not asyncio.run(demand.admit_demand(db, "amul milk", "122001", 28.46, 77.06,
        ["blinkit", "zepto", "flipkart"]))
    redis.eval.assert_not_awaited()


def test_client_vote_cap_denied(setup):
    db, redis = setup
    redis.eval.side_effect = [0]
    assert not run(db)
    db.collection_queue.update_one.assert_not_awaited()


def test_vote_uses_hashed_identity(setup):
    db, redis = setup
    assert run(db)
    args = redis.eval.call_args_list[0].args
    assert args[0] == demand.VOTE
    assert "192.0.2.1" not in str(args)
    assert len(args[-1]) == 64


def test_admission_lock_busy(setup):
    db, redis = setup
    redis.set.return_value = False
    assert not run(db)
    db.collection_queue.update_one.assert_not_awaited()


def test_queue_rechecked_under_lock(setup):
    db, redis = setup
    db.collection_queue.count_documents.side_effect = [19, 20]
    assert not run(db)
    db.collection_queue.update_one.assert_not_awaited()
    assert redis.eval.call_args.args[0] == demand.RELEASE_LOCK


def test_acknowledged_noop_refunds(setup):
    db, redis = setup
    db.collection_queue.update_one.return_value = MagicMock(upserted_id=None)
    assert not run(db)
    assert [c.args[0] for c in redis.eval.call_args_list] == [
        demand.VOTE, demand.BUDGET, demand.REFUND, demand.RELEASE_LOCK]


def test_ambiguous_write_does_not_refund(setup):
    from pymongo.errors import NetworkTimeout
    db, redis = setup
    db.collection_queue.update_one.side_effect = NetworkTimeout("unknown outcome")
    assert not run(db)
    assert [c.args[0] for c in redis.eval.call_args_list] == [
        demand.VOTE, demand.BUDGET, demand.RELEASE_LOCK]
