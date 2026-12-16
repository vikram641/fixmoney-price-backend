from types import SimpleNamespace
from db.mongo import snapshot_coverage

def statuses(*values):
    return [SimpleNamespace(status=value) for value in values]

def test_complete():
    assert snapshot_coverage(statuses("SUCCESS", "SUCCESS", "DISABLED"))

def test_partial():
    for failure in ("TIMEOUT", "ERROR", "AUTH_REQUIRED", "EMPTY_OR_UNAVAILABLE"):
        assert not snapshot_coverage(statuses("SUCCESS", failure))

def test_empty():
    assert not snapshot_coverage([])
