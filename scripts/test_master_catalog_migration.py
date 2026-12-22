import unittest
from scripts.master_catalog_migration import build_plan


def row(i,p,name="Amul Taaza Milk",quantity="500 ml"):
    return {"listing_id":i,"platform":p,"name":name,"quantity":quantity,"image_url":"https://example.com/image","product_url":"https://example.com/"+i}


class MigrationTests(unittest.TestCase):
    def test_candidates_stay_separate(self):
        plan=build_plan([row("a","zepto"),row("b","blinkit")])
        self.assertEqual(plan["summary"]["provisional_masters"],2)
        self.assertEqual(plan["summary"]["review_groups"],1)
        self.assertEqual(plan["summary"]["automatic_merges"],0)
        self.assertFalse(plan["summary"]["database_writes"])

    def test_size_difference(self):
        self.assertEqual(build_plan([row("a","zepto"),row("b","blinkit",quantity="200 ml")])["summary"]["review_groups"],0)

    def test_same_platform_ambiguity(self):
        self.assertEqual(build_plan([row("a","zepto"),row("b","zepto"),row("c","blinkit")])["summary"]["ambiguous_same_platform_rows"],3)

    def test_stable_mapping(self):
        a,b=row("a","zepto"),row("b","blinkit")
        self.assertEqual(build_plan([a,b])["platform_mappings"],list(reversed(build_plan([b,a])["platform_mappings"])))

    def test_duplicate_id_blocks(self):
        with self.assertRaises(ValueError):
            build_plan([row("a","zepto"),row("a","blinkit")])

    def test_missing_id_blocks(self):
        with self.assertRaises(ValueError):
            build_plan([row("","zepto")])

    def test_unsafe_identity_preserved(self):
        plan=build_plan([row("a","zepto",quantity="1 pack")])
        self.assertEqual(plan["summary"]["platform_mappings"],1)
        self.assertEqual(plan["summary"]["rejection_reasons"]["unsafe_declared_quantity"],1)


if __name__=="__main__":
    unittest.main()
