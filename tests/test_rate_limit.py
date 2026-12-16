from api.rate_limit import policy

def test_read_policies():
    assert policy("GET", "/v1/products/search") == ("search", 60, False)
    assert policy("GET", "/v1/products/autocomplete") == ("autocomplete", 120, False)
    assert policy("GET", "/v1/products/abc/history") == ("history", 60, False)

def test_write_policies():
    assert policy("POST", "/search") == ("direct", 3, True)
    assert policy("POST", "/v1/products/collection") == ("collection", 5, True)

def test_status_and_health():
    assert policy("GET", "/v1/products/collection/abc") == ("status", 60, False)
    assert policy("GET", "/health") is None
