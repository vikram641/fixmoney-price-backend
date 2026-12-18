import pytest
from scraper.flipkart import (
    validate_response, parse_page, _safe_float,
    FlipkartRateLimited, FlipkartAuthRequired,
)


@pytest.mark.parametrize("code,exception", [
    (302, RuntimeError), ("302", RuntimeError),
    (403, RuntimeError), (429, FlipkartRateLimited),
    ("429", FlipkartRateLimited), (401, FlipkartAuthRequired),
])
def test_application_status(code, exception):
    with pytest.raises(exception):
        validate_response({"RESPONSE": {"pageMeta": {
            "redirectionObject": {"statusCode": code}
        }}})


@pytest.mark.parametrize("payload", [{}, {"RESPONSE": {}},
    {"RESPONSE": {"slots": "invalid"}}])
def test_invalid_search_response(payload):
    with pytest.raises(RuntimeError):
        validate_response(payload, search=True)


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-1"])
def test_invalid_price(price):
    assert _safe_float(price) is None


def test_valid_product_without_unverified_eta():
    payload = {"RESPONSE": {"slots": [{"widget": {"data": {
        "products": [{"productInfo": {"value": {
            "titles": {"title": "Test Milk", "subtitle": "500 ml"},
            "pricing": {"finalPrice": {"value": 35}},
            "availability": {"displayState": "IN_STOCK"}
        }}}]
    }}}]}}
    validate_response(payload, search=True)
    products = parse_page(payload)
    assert len(products) == 1
    assert products[0].price == 35
    assert products[0].eta is None
