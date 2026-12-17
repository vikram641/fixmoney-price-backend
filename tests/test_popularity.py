from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest
from pydantic import ValidationError
from api.popularity import normalize_query, record_search, popular_searches
from api.refresh_policy import RefreshPolicy

NOW = datetime(2026, 12, 17, 14, tzinfo=timezone.utc)

@pytest.mark.parametrize("count,seconds", [(0,21600),(1,3600),(9,3600),(10,1800),(29,1800),(30,900),(99,900),(100,600)])
def test_demand_intervals(count, seconds):
    assert RefreshPolicy().interval(count) == seconds

def test_invalid_policy():
    with pytest.raises(ValidationError):
        RefreshPolicy(trending_count=10)
    with pytest.raises(ValidationError):
        RefreshPolicy(low_seconds=300)

def test_normalization():
    assert normalize_query("  AMUL   Milk ") == "amul milk"

@pytest.mark.asyncio
async def test_record_search():
    db = MagicMock()
    db.search_popularity.update_one = AsyncMock()
    await record_search(db, " AMUL Milk ", "122001", 28.46, 77.06, NOW)
    args = db.search_popularity.update_one.call_args.args
    assert args[1]["$inc"] == {"search_count": 1}
    assert args[1]["$setOnInsert"]["query_key"] == "amul milk"
    assert args[1]["$setOnInsert"]["day"].hour == 0
    assert db.search_popularity.update_one.call_args.kwargs["upsert"]

@pytest.mark.asyncio
async def test_empty_search_not_counted():
    db = MagicMock()
    db.search_popularity.update_one = AsyncMock()
    await record_search(db, "   ", "122001", 28.46, 77.06, NOW)
    db.search_popularity.update_one.assert_not_awaited()

@pytest.mark.asyncio
async def test_popular_window():
    db = MagicMock()
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[{"query": "milk", "search_count": 3}])
    db.search_popularity.aggregate = AsyncMock(return_value=cursor)
    result = await popular_searches(db, "122001", 28.46, 77.06, 10, NOW)
    pipeline = db.search_popularity.aggregate.call_args.args[0]
    assert pipeline[0]["$match"]["day"]["$gte"].day == 11
    assert pipeline[0]["$match"]["pin"] == "122001"
    assert result[0]["search_count"] == 3
