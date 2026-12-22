import unittest
from unittest.mock import patch
from api.models import PlatformProduct
from api.matching import products_match, strict_products_match
from db.master_catalog import master_record


def product(name, quantity="1 kg", platform="zepto"):
    return PlatformProduct(name=name, quantity=quantity, platform=platform, price=100)


class StrictMatchingTests(unittest.TestCase):
    def test_pulses(self):
        for a,b in [("Moong Dal","Masoor Dal"), ("Kali Masoor Dal","Masoor Dal"),
                    ("Moong Dal","Mix Dal"), ("Kabuli Chana","Chana Dal")]:
            self.assertFalse(strict_products_match(product("Tata Sampann "+a),
                                                   product("Tata Sampann "+b)))

    def test_equivalent_units(self):
        self.assertTrue(strict_products_match(product("Amul Taaza Milk 1 L","1 L"),
                                              product("Amul Taaza Milk 1000 ml","1000 ml")))

    def test_pack(self):
        self.assertFalse(strict_products_match(product("Amul Milk","2 x 250 ml"),
                                               product("Amul Milk","500 ml")))

    def test_variants(self):
        self.assertFalse(strict_products_match(product("Dove Intense Repair Shampoo","200 ml"),
                                               product("Dove Daily Shine Shampoo","200 ml")))

    def test_reordered_words(self):
        self.assertTrue(strict_products_match(product("Amul Buffalo A2 Milk","1 L"),
                                              product("Amul A2 Buffalo Milk","1 L")))

    def test_unknown_brand(self):
        self.assertFalse(strict_products_match(product("Example Red Apples"),
                                               product("Example Apples Red")))

    def test_flag(self):
        with patch.dict("os.environ", {"ENABLE_STRICT_PRODUCT_MATCHING":"1"}):
            self.assertFalse(products_match(product("Tata Sampann Moong Dal"),
                                            product("Tata Sampann Masoor Dal")))

    def test_master_reuse_and_change(self):
        p = product("Amul Milk","1 L")
        a,_ = master_record("listing",p.model_dump())
        b,_ = master_record("listing",p.model_copy(update={"price":120}).model_dump())
        c,_ = master_record("listing",p.model_copy(update={"quantity":"500 ml"}).model_dump())
        self.assertEqual(a["_id"],b["_id"])
        self.assertNotEqual(a["_id"],c["_id"])

if __name__ == "__main__":
    unittest.main()
