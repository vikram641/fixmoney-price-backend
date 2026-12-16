from api.catalog_engine import matches


def test_quantity_formats():
    for quantity in ("180 ml", "180ml", "180 ML"):
        listing = {"name": "Dove Shampoo", "quantity": quantity}
        for query in ("Dove 180ml", "Dove 180 ml", "Dove 180 ML"):
            assert matches(query, listing)
        assert not matches("Dove 650ml", listing)
        assert not matches("Amul 180ml", listing)


def test_plain_keywords():
    listing = {"name": "Dove Intense Repair Shampoo", "quantity": "180 ml"}
    assert matches("Dove", listing)
    assert matches("Shampoo", listing)
    assert not matches("Dove Conditioner", listing)
