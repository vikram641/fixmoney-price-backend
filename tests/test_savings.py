from datetime import datetime, timezone, timedelta

import pytest

from api.matching import products_match, stable_listing_id
from api.models import PlatformProduct
from api.savings import ranked_deals

NOW = datetime(2026, 12, 17, 14, tzinfo=timezone.utc)
ALLOWED = {"blinkit", "zepto", "flipkart"}


def product(platform, name="Amul Cow Milk", price=65, quantity="1 L"):
    p = PlatformProduct(platform=platform, name=name, price=price,
                        quantity=quantity, product_url=f"https://{platform}.example/item")
    p.listing_id = stable_listing_id(p)
    return p


def fixture(*products):
    rows = [{"response": {"results": [{"platforms": [p.model_dump() for p in products]}]}}]
    listings = {p.listing_id: p.model_dump() for p in products}
    prices = {p.listing_id: {"price": p.price, "in_stock": True,
                            "observed_at": NOW} for p in products}
    return rows, prices, listings


def rank(data, allowed=ALLOWED):
    return ranked_deals(*data, allowed, NOW, 10)


@pytest.mark.parametrize("name", [
    "Amul Cow Milk Tetra Pack", "Amul Cow Milk Pouch",
    "Amul Cow Milk Bottle", "Amul Cow Milk UHT", "Amul Fresh Cow Milk",
])
def test_unknown_milk_attributes_do_not_match(name):
    assert not products_match(product("blinkit"), product("zepto", name))


def test_valid_subgroup_survives():
    data = fixture(product("blinkit", price=65),
                   product("flipkart", price=64),
                   product("zepto", "Amul Cow Milk Tetra Pack", 82))
    deals = rank(data)
    assert len(deals) == 1
    assert deals[0]["savings"] == 1
    assert deals[0]["cheapest"]["platform"] == "flipkart"
    assert deals[0]["comparison"]["platform"] == "blinkit"


@pytest.mark.parametrize("condition", ["stale", "future", "out_of_stock", "missing",
                                      "disabled", "changed_name", "equal", "invalid_price"])
def test_ineligible_comparison(condition):
    a, b = product("blinkit"), product("zepto", price=70)
    data = fixture(a, b)
    rows, prices, listings = data
    allowed = ALLOWED.copy()
    if condition == "stale":
        prices[b.listing_id]["observed_at"] = NOW - timedelta(seconds=901)
    elif condition == "future":
        prices[b.listing_id]["observed_at"] = NOW + timedelta(seconds=1)
    elif condition == "out_of_stock":
        prices[b.listing_id]["in_stock"] = False
    elif condition == "missing":
        del prices[b.listing_id]
    elif condition == "disabled":
        allowed.remove("zepto")
    elif condition == "changed_name":
        listings[b.listing_id]["name"] = "Amul Cow Milk Tetra Pack"
    elif condition == "equal":
        prices[b.listing_id]["price"] = a.price
    elif condition == "invalid_price":
        prices[b.listing_id]["price"] = float("nan")
    assert rank(data, allowed) == []


def test_latest_prices_and_duplicate_groups():
    a, b = product("blinkit"), product("zepto", price=70)
    data = fixture(a, b)
    rows, prices, _ = data
    rows.append(rows[0])
    prices[a.listing_id]["price"] = 75
    deals = rank(data)
    assert len(deals) == 1
    assert deals[0]["cheapest"]["platform"] == "zepto"
    assert deals[0]["savings"] == 5


def test_ranking_and_limit():
    a, b = product("blinkit"), product("zepto", price=70)
    c = product("blinkit", "Amul Taaza Toned Milk", 30, "500 ml")
    d = product("zepto", "Amul Taaza Toned Milk", 42, "500 ml")
    for p in (c, d):
        p.product_url += "/taaza"
        p.listing_id = stable_listing_id(p)
    rows, prices, listings = fixture(a, b)
    more, more_prices, more_listings = fixture(c, d)
    rows.extend(more)
    prices.update(more_prices)
    listings.update(more_listings)
    assert [d["savings"] for d in rank((rows, prices, listings))] == [12, 5]
    assert len(ranked_deals(rows, prices, listings, ALLOWED, NOW, 1)) == 1
