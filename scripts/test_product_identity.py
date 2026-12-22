import unittest
from api.product_identity import identity, candidate_tier, compatible, quantity_value


def product(name,quantity):
    result,error=identity({"name":name,"quantity":quantity})
    if error:
        raise AssertionError(error)
    return result


class IdentityTests(unittest.TestCase):
    def test_quantity(self):
        self.assertEqual(quantity_value("0.5 kg"),quantity_value("500 g"))
        self.assertNotEqual(quantity_value("2 x 250 ml"),quantity_value("500 ml"))
        self.assertIsNone(quantity_value("450-550g"))
        self.assertIsNone(quantity_value("1 pack"))
        self.assertEqual(quantity_value("1 pc"),"1pcs")

    def test_milk_sizes(self):
        self.assertFalse(compatible(product("Amul Taaza Milk","200 ml"),product("Amul Taaza Milk","500 ml")))

    def test_pulse_types(self):
        for a,b in [("Moong Dal","Masoor Dal"),("Moong Dal","Mix Dal"),("Kabuli Chana","Chana Dal"),("Kali Masoor Dal","Masoor Dal")]:
            self.assertFalse(compatible(product("Tata Sampann "+a,"1 kg"),product("Tata Sampann "+b,"1 kg")))

    def test_nutrient(self):
        self.assertEqual(product("Country Delight 10 g Protein Greek Yogurt","100 g")["quantity"],"100g")

    def test_unknown_brand(self):
        a=product("Kinnaur Apple","300 g")
        self.assertEqual(candidate_tier(a,a),"unknown_brand_exact_review")

    def test_known_brand(self):
        a=product("Dove Intense Repair Shampoo","180 ml")
        self.assertEqual(candidate_tier(a,a),"known_brand_exact_review")

    def test_conflict(self):
        self.assertIsNone(identity({"name":"Amul Milk 200 ml","quantity":"500 ml"})[0])

    def test_sugar_free(self):
        self.assertEqual(product("Paper Boat Sugar Free Drink","600 ml")["quantity"],"600ml")


if __name__=="__main__":
    unittest.main()
