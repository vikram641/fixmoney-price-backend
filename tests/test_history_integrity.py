from datetime import datetime, timedelta, timezone
from db.mongo import history_observation_id, is_new_history_observation

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

def row(price=60, stamp=NOW, key="listing"):
    return {"location_listing_id": key, "observed_at": stamp,
            "price": price, "mrp": 70, "in_stock": True}

def test_history_identity_timezone():
    assert history_observation_id(row()) == history_observation_id(row(stamp=NOW.replace(tzinfo=None)))

def test_history_identity_location():
    assert history_observation_id(row()) != history_observation_id(row(key="other"))

def test_history_identity_time():
    assert history_observation_id(row()) != history_observation_id(row(stamp=NOW + timedelta(seconds=1)))

def test_old_history_rejected():
    assert not is_new_history_observation(row(), row(65, NOW - timedelta(seconds=1)))

def test_equal_history_rejected():
    assert not is_new_history_observation(row(), row(65))

def test_new_changed_history_accepted():
    assert is_new_history_observation(row(), row(65, NOW + timedelta(seconds=1)))

def test_new_unchanged_history_rejected():
    assert not is_new_history_observation(row(), row(60, NOW + timedelta(seconds=1)))

def test_initial_history_accepted():
    assert is_new_history_observation(None, row())
