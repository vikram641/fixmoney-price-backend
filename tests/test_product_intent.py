import pytest

from api.relevance import matches_product_intent, is_relevant
from api.models import PlatformProduct


@pytest.mark.parametrize("query,name,expected", [
    ("rajma masala", "Everest Rajma Masala", True),
    ("rajma masala", "Catch Rajma Masala", True),
    ("rajma masala", "Kitchens of India Ready to Cook (Rajma Masala With Jeera Rice)", False),
    ("rajma masala", "Chandni Chowk Ready to Eat Rajma Masala", False),
    ("rajma masala", "Ready-to-cook Rajma Masala Spice Mix", True),
    ("ready to eat rajma masala", "Ready to Eat Rajma Masala", True),
    ("rajma masala with jeera rice", "Rajma Masala With Jeera Rice", True),
    ("chole masala", "Ready-to-eat Chole Masala", False),
    ("garam masala", "Garam Masala Powder", True),
    ("rajma", "Ready to Eat Rajma Masala", True),
    ("milk", "Amul Milk", True),
])
def test_intent(query, name, expected):
    assert matches_product_intent(query, name) is expected


def test_collection_rejects_prepared_meal():
    product = PlatformProduct(platform="blinkit", name="Ready to Eat Rajma Masala",
                              price=139, quantity="285 g")
    assert not is_relevant("rajma masala", product)


def test_collection_keeps_spice():
    product = PlatformProduct(platform="blinkit", name="Everest Rajma Masala",
                              price=49, quantity="50 g")
    assert is_relevant("rajma masala", product)
