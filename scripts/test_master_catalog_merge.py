import unittest
from scripts.master_catalog_migration import build_plan,digest
from scripts.master_catalog_local_integration import validate
from scripts.master_catalog_merge import project


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.plan=build_plan([{"listing_id":i,"platform":p,"name":"Amul Taaza Milk","quantity":"500 ml","product_url":"https://example.com/"+i} for i,p in [("a","zepto"),("b","blinkit"),("c","flipkart")]])
        g=validate(self.plan)["master_review_groups"][0]
        self.approval={"candidate_id":g["_id"],"group_fingerprint":digest(g),"decision":"APPROVE","evidence":"Synthetic fixture: identical SKU"}

    def test_no_approval(self):
        self.assertEqual(len(project(self.plan,[])["merged_master_products"]),3)

    def test_approved_merge(self):
        p=project(self.plan,[self.approval])
        self.assertEqual(len(p["merged_master_products"]),1)
        self.assertEqual(len(p["master_redirects"]),2)
        self.assertEqual({m["_id"] for m in p["merged_platform_mappings"]},{"a","b","c"})
        self.assertEqual(len({m["master_id"] for m in p["merged_platform_mappings"]}),1)
        self.assertEqual(len(self.plan["master_products"]),3)

    def test_stale_approval(self):
        with self.assertRaises(ValueError):
            project(self.plan,[{**self.approval,"group_fingerprint":"wrong"}])

    def test_missing_evidence(self):
        with self.assertRaises(ValueError):
            project(self.plan,[{**self.approval,"evidence":""}])

    def test_duplicate_approval(self):
        with self.assertRaises(ValueError):
            project(self.plan,[self.approval,self.approval])

    def test_pending_decision(self):
        with self.assertRaises(ValueError):
            project(self.plan,[{**self.approval,"decision":"PENDING"}])


if __name__=="__main__":
    unittest.main()
