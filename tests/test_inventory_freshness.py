from datetime import datetime, timezone, timedelta
from api.catalog_engine import is_fresh

def test_freshness_boundary():
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    assert is_fresh(now - timedelta(seconds=900), now)
    assert not is_fresh(now - timedelta(seconds=901), now)

def test_naive_mongo_timestamp():
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    assert is_fresh(now.replace(tzinfo=None), now)
