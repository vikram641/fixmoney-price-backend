from datetime import datetime, timedelta, timezone
import pytest
from pydantic import ValidationError
from api.batch_prices import BatchRequest, price_status
from api.rate_limit import policy

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

@pytest.mark.parametrize("age,stock,expected", [(0, True, "AVAILABLE"), (900, True, "AVAILABLE"), (901, True, "STALE"), (-1, True, "STALE"), (0, False, "UNAVAILABLE")])
def test_price_status(age, stock, expected):
    assert price_status({"observed_at": NOW-timedelta(seconds=age), "in_stock": stock}, NOW) == expected

def test_missing_price():
    assert price_status(None, NOW) == "NOT_COLLECTED"

def test_naive_mongo_timestamp():
    assert price_status({"observed_at": NOW.replace(tzinfo=None), "in_stock": True}, NOW) == "AVAILABLE"

@pytest.mark.parametrize("ids", [[], ["bad"], ["a"*64]*51])
def test_invalid_batch(ids):
    with pytest.raises(ValidationError):
        BatchRequest(pin="122001", lat=28.46, lon=77.06, listing_ids=ids)

def test_valid_batch():
    assert BatchRequest(pin="122001", lat=28.46, lon=77.06, listing_ids=["a"*64]).listing_ids == ["a"*64]

def test_batch_rate_limit():
    assert policy("POST", "/v1/products/prices/batch") == ("batch_prices", 30, True)
