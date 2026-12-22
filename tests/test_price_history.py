from db.mongo import price_changed

def test_initial_observation():
    assert price_changed(None, {"price": 100, "mrp": 120, "in_stock": True})

def test_unchanged_observation():
    current = {"price": 100, "mrp": 120, "in_stock": True}
    assert not price_changed(dict(current, eta="10 min"), current)

def test_each_change():
    current = {"price": 100, "mrp": 120, "in_stock": True}
    for field, value in [("price", 90), ("mrp", 110), ("in_stock", False)]:
        assert price_changed(dict(current, **{field: value}), current)
