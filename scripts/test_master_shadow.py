import unittest
from unittest.mock import patch
from api.models import PlatformProduct
from api.master_shadow import summarize, observe


def product(platform, listing, name="Amul Taaza Milk", quantity="500 ml"):
    return PlatformProduct(platform=platform, listing_id=listing, name=name, quantity=quantity, price=30)


class ShadowTests(unittest.TestCase):
    def test_cross_platform(self):
        result=summarize([product("zepto","a"),product("blinkit","b")])
        self.assertEqual(result["cross_platform_review_groups"],1)

    def test_different_size(self):
        result=summarize([product("zepto","a"),product("blinkit","b",quantity="1 l")])
        self.assertEqual(result.get("cross_platform_review_groups",0),0)

    def test_repeated_listing(self):
        p=product("zepto","a")
        self.assertEqual(summarize([p,p])["repeated_listing"],1)

    def test_ambiguous(self):
        result=summarize([product("zepto","a"),product("zepto","b"),product("blinkit","c")])
        self.assertEqual(result["ambiguous_buckets"],1)
        self.assertEqual(result.get("cross_platform_review_groups",0),0)

    def test_disabled(self):
        with patch.dict("os.environ",{"ENABLE_MASTER_SHADOW":"0"}), patch("api.master_shadow.summarize") as fn:
            observe([])
            fn.assert_not_called()

    def test_failure_isolated(self):
        with patch.dict("os.environ",{"ENABLE_MASTER_SHADOW":"1"}), patch("api.master_shadow.summarize",side_effect=ValueError("test")):
            observe([])
