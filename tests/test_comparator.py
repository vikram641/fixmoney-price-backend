import asyncio
import datetime
import os
import unittest
import httpx
from api.main import app
from api.models import PlatformProduct
from api.matching import (
    clean_name,
    extract_brand,
    normalize_quantity,
    is_product_match,
    group_products,
    products_match,
    product_quantity,
    calculate_unit_pricing,
)
from api.geo import geocode_pin
from scraper.blinkit import parse_snippets
from scraper.zepto import ZeptoScraper
from api.relevance import is_relevant
from scraper.instamart import parse_search, InstamartScraper
from scraper.flipkart import parse_page
from scraper.bigbasket import parse_products
from db.repository import (
    engine,
    init_database,
    create_alert,
    get_alerts,
    delete_alert,
    update_alert_check_time,
    save_product_and_snapshot,
    get_all_tracked_products,
    get_price_history_by_normalized_name,
    save_search_record,
)


class TestMatching(unittest.TestCase):
    def test_clean_name(self):
        cleaned = clean_name("Amul Pure Fresh Milk (Toned) 500ml")
        self.assertIn("amul", cleaned)
        self.assertIn("milk", cleaned)
        self.assertIn("fresh", cleaned)
        self.assertIn("pure", cleaned)
        self.assertIn("toned", cleaned)

    def test_extract_brand(self):
        self.assertEqual(extract_brand("Amul Gold Milk"), "amul")
        self.assertEqual(extract_brand("Britannia Good Day"), "britannia")
        self.assertIsNone(extract_brand("Unknown Random Bread"))

    def test_normalize_quantity_multipliers(self):
        self.assertEqual(normalize_quantity("2 x 500g"), "2x500g")
        self.assertEqual(normalize_quantity("4 * 250 ml"), "4x250ml")
        self.assertEqual(normalize_quantity("2x1kg"), "2x1000g")
        self.assertEqual(normalize_quantity("2 x 1 L"), "2x1000ml")

    def test_parle_g_aliases(self):
        a = PlatformProduct(platform="blinkit", name="Parle-G Glucose Biscuit", quantity="250g", price=30)
        b = PlatformProduct(platform="zepto", name="Parle G Original Gluco Biscuits", quantity="250g", price=30)
        gold = PlatformProduct(platform="flipkart", name="Parle-G Gold Glucose Biscuit", quantity="250g", price=35)
        self.assertTrue(products_match(a, b))
        self.assertFalse(products_match(a, gold))

    def test_quantity_conflict(self):
        a = PlatformProduct(platform="blinkit", name="Milk 450ml", quantity="400ml", price=30)
        self.assertIsNone(product_quantity(a))

    def test_rice_variants(self):
        a = PlatformProduct(platform="blinkit", name="India Gate Feast Rozana Basmati Rice", quantity="1kg", price=120)
        b = PlatformProduct(platform="zepto", name="India Gate Feast Rozzana Basmati Rice", quantity="1000g", price=119)
        other = PlatformProduct(platform="flipkart", name="India Gate Everyday Basmati Rice", quantity="1kg", price=100)
        self.assertTrue(products_match(a, b))
        self.assertFalse(products_match(a, other))

    def test_unit_pricing(self):
        for quantity, price, unit, expected in [
            ("500g", 65, "kg", 130),
            ("2x250ml", 60, "litre", 120),
            ("6pcs", 30, "piece", 5),
        ]:
            p = PlatformProduct(platform="zepto", name="Test", quantity=quantity, price=price)
            result = calculate_unit_pricing(p)
            self.assertEqual(result.unit, unit)
            self.assertEqual(result.minimum, expected)
            self.assertEqual(result.maximum, expected)
            self.assertFalse(result.estimated)

    def test_variable_unit_pricing(self):
        p = PlatformProduct(platform="zepto", name="Potato", quantity="450-550g", price=20)
        result = calculate_unit_pricing(p)
        self.assertEqual(result.minimum, 36.36)
        self.assertEqual(result.maximum, 44.44)
        self.assertTrue(result.estimated)

    def test_invalid_unit_pricing(self):
        for quantity in ["0g", "340ml+120ml", None]:
            p = PlatformProduct(platform="zepto", name="Test", quantity=quantity, price=20)
            self.assertIsNone(calculate_unit_pricing(p))

    def test_stock_availability(self):
        a = PlatformProduct(platform="blinkit", name="Amul Milk", quantity="500ml", price=20, in_stock=False)
        b = PlatformProduct(platform="zepto", name="Amul Milk", quantity="500ml", price=30)
        group = group_products([a, b])[0]
        self.assertTrue(group.available)
        self.assertEqual(group.cheapest_available_price, 30)
        self.assertEqual(group.cheapest_available_platform, "zepto")
        unavailable = group_products([a])[0]
        self.assertFalse(unavailable.available)
        self.assertIsNone(unavailable.cheapest_available_price)
        self.assertIsNone(unavailable.cheapest_available_platform)

    def test_variable_weight(self):
        for raw, expected in [("450-550g", "450g-550g"), ("0.95-1.05kg", "950g-1050g"), ("900g - 1kg", "900g-1000g")]:
            self.assertEqual(normalize_quantity(raw), expected)
        self.assertEqual(extract_brand("India Gate Basmati Rice"), "india gate")

    def test_vegetable_relevance(self):
        fresh = PlatformProduct(platform="zepto", name="Fresh Potato", price=30)
        chips = PlatformProduct(platform="zepto", name="Potato Chips", price=30)
        self.assertTrue(is_relevant("Potato", fresh))
        self.assertFalse(is_relevant("Potato", chips))
        self.assertTrue(is_relevant("Potato Chips", chips))

    def test_normalize_quantity_singles(self):
        self.assertEqual(normalize_quantity("1 kg"), "1000g")
        self.assertEqual(normalize_quantity("500 gm"), "500g")
        self.assertEqual(normalize_quantity("1.5 ltr"), "1500ml")
        self.assertEqual(normalize_quantity("6 pcs"), "6pcs")
        self.assertIsNone(normalize_quantity(None))

    def test_is_product_match(self):
        self.assertFalse(
            is_product_match(
                "amul taaza milk",
                "amul",
                "1000ml",
                "amul taaza milk toned",
                "amul",
                "1000ml",
            )
        )
        self.assertFalse(
            is_product_match(
                "amul taaza milk",
                "amul",
                "1000ml",
                "mother dairy taaza milk",
                "mother dairy",
                "1000ml",
            )
        )
        self.assertFalse(
            is_product_match(
                "amul taaza milk",
                "amul",
                "500ml",
                "amul taaza milk",
                "amul",
                "1000ml",
            )
        )

    def test_group_products(self):
        products = [
            PlatformProduct(
                platform="blinkit",
                name="Amul Taaza Toned Milk 1L",
                product_url="https://blinkit.com/prn/123",
                price=54.0,
                quantity="1 L",
            ),
            PlatformProduct(
                platform="zepto",
                name="Amul Taaza Toned Milk 1000ml",
                price=52.0,
                quantity="1000 ml",
            ),
            PlatformProduct(
                platform="blinkit",
                name="Amul Taaza Toned Milk 1L",
                product_url="https://blinkit.com/prn/123",
                price=56.0,
                quantity="1 L",
            ),
        ]
        groups = group_products(products)
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group.cheapest_platform, "zepto")
        self.assertEqual(group.cheapest_price, 52.0)
        self.assertEqual(len(group.platforms), 2)


class TestScraperParsers(unittest.TestCase):
    def test_blinkit_parser(self):
        snippets = [
            {
                "widget_type": "product_card_snippet_type_2",
                "data": {
                    "product_id": 12345,
                    "name": {"text": "Amul Milk"},
                    "variant": {"text": "500 ml"},
                    "atc_action": {
                        "add_to_cart": {
                            "cart_item": {
                                "product_name": "Amul Milk",
                                "price": "₹30",
                                "mrp": "₹32",
                                "unit": "500 ml",
                                "inventory": 5,
                            }
                        }
                    },
                },
            }
        ]
        results = parse_snippets(snippets)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].platform, "blinkit")
        self.assertEqual(results[0].price, 30.0)
        self.assertEqual(results[0].mrp, 32.0)
        self.assertTrue(results[0].in_stock)
        self.assertEqual(results[0].product_url, "https://blinkit.com/prn/12345")

    def test_zepto_parser(self):
        from playwright.async_api import async_playwright

        async def run():
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                try:
                    page = await browser.new_page()
                    await page.set_content("""
                    <a data-testid="product-card" href="/pn/milk">
                      <span data-slot-id="ProductName">Amul Milk</span>
                      <span data-slot-id="PackSize">500 ml</span>
                      <span data-slot-id="EdlpPrice">₹30 ₹35</span>
                      <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7">
                      <span data-is-out-of-stock="false"></span>
                    </a>
                    <a data-testid="product-card" href="/pn/rice">
                      <span data-slot-id="ProductName">Rice</span>
                      <span data-slot-id="PackSize">1 kg</span>
                      <span data-slot-id="EdlpPrice">₹1,200</span>
                      <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7">
                      <span data-is-out-of-stock="true"></span>
                    </a>
                    """)
                    products = await ZeptoScraper().parse_cards(page.locator('[data-testid="product-card"]'), "9 mins")
                    self.assertEqual(len(products), 2)
                    self.assertEqual(products[0].price, 30)
                    self.assertEqual(products[0].mrp, 35)
                    self.assertEqual(products[0].quantity, "500 ml")
                    self.assertEqual(products[0].product_url, "https://www.zepto.com/pn/milk")
                    self.assertTrue(products[0].in_stock)
                    self.assertTrue(products[0].image_url)
                    self.assertEqual(products[0].eta, "9 mins")
                    self.assertEqual(products[1].price, 1200)
                    self.assertIsNone(products[1].mrp)
                    self.assertFalse(products[1].in_stock)
                finally:
                    await browser.close()
        asyncio.run(run())

    def test_instamart_parser(self):
        payload = {
            "data": {
                "cards": [
                    {
                        "card": {
                            "card": {
                                "gridElements": {
                                    "infoWithStyle": {
                                        "items": [
                                            {
                                                "productId": "im123",
                                                "displayName": "Butter",
                                                "inStock": True,
                                                "isAvail": True,
                                                "variations": [
                                                    {
                                                        "skuId": "test-butter-100g",
                                                        "displayName": "Amul Butter 100g",
                                                        "price": {"offerPrice": {"units": 55, "nanos": 0}},
                                                        "quantityDescription": "100g",
                                                    }
                                                ],
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    }
                ]
            }
        }
        results = parse_search(payload)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].platform, "instamart")
        self.assertEqual(results[0].price, 55.0)
        self.assertTrue(results[0].listing_id)
        items = payload["data"]["cards"][0]["card"]["card"]["gridElements"]["infoWithStyle"]["items"]
        variants = items[0]["variations"]
        variants.append(dict(variants[0]))
        self.assertEqual(len(parse_search(payload)), 1)
        variants.append({**variants[0], "skuId": "test-butter-200g", "quantityDescription": "200g"})
        parsed = parse_search(payload)
        self.assertEqual(len(parsed), 2)
        self.assertNotEqual(parsed[0].listing_id, parsed[1].listing_id)

    def test_flipkart_parser(self):
        payload = {
            "RESPONSE": {
                "slots": [
                    {
                        "widget": {
                            "data": {
                                "products": [
                                    {
                                        "productInfo": {
                                            "value": {
                                                "titles": {"title": "Sugar 1kg", "subtitle": "1 kg"},
                                                "pricing": {
                                                    "finalPrice": {"value": 48.0},
                                                    "mrp": {"value": 55.0},
                                                },
                                                "baseUrl": "/sugar/p/123",
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    }
                ]
            }
        }
        results = parse_page(payload)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].platform, "flipkart")
        self.assertEqual(results[0].price, 48.0)
        self.assertEqual(results[0].mrp, 55.0)

    def test_bigbasket_parser(self):
        payload = {
            "tabs": [
                {
                    "product_info": {
                        "products": [
                            {
                                "desc": "Tea 500g",
                                "brand": {"name": "Tata Tea"},
                                "pricing": {"discount": {"prim_price": {"sp": "250"}, "mrp": "270"}},
                                "availability": {"avail_status": "001"},
                                "w": "500g",
                                "absolute_url": "/pd/1234/tata-tea",
                            }
                        ]
                    }
                }
            ]
        }
        results = parse_products(payload)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].platform, "bigbasket")
        self.assertEqual(results[0].price, 250.0)
        self.assertEqual(results[0].mrp, 270.0)
        self.assertTrue(results[0].in_stock)


class TestGeo(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_pin(self):
        self.assertIsNone(await geocode_pin("invalid"))
        self.assertIsNone(await geocode_pin("123"))
        self.assertIsNone(await geocode_pin(""))


class TestScraperLocking(unittest.IsolatedAsyncioTestCase):
    async def test_get_context_inside_search_lock_does_not_deadlock(self):
        class FakeContext:
            pages = [object()]

            async def cookies(self):
                return []

        scraper = InstamartScraper()
        scraper._context = FakeContext()
        async with scraper.lock:
            context = await asyncio.wait_for(scraper.get_context(), timeout=1)
        self.assertIs(context, scraper._context)


class TestMatchingV5(unittest.TestCase):
    def test_rice_descriptive_alias(self):
        from api.matching import products_match
        a = PlatformProduct(platform="blinkit", name="India Gate Everyday Basmati Rice (Medium Grain)", quantity="1 kg", price=100)
        b = PlatformProduct(platform="zepto", name="India Gate Everyday Basmati Rice | Fluffy Medium Grains", quantity="1 kg", price=100)
        self.assertTrue(products_match(a, b))
        self.assertFalse(products_match(a, b.model_copy(update={"name": "India Gate Feast Rozana Basmati Rice (Medium Grain)"})))

    def test_parle_variant_alias(self):
        from api.matching import products_match
        for variant in ("Gold", "Royale"):
            a = PlatformProduct(platform="blinkit", name=f"Parle-G {variant} Biscuit", quantity="250 g", price=30)
            b = PlatformProduct(platform="zepto", name=f"Parle-G {variant}", quantity="250 g", price=30)
            self.assertTrue(products_match(a, b))
            self.assertFalse(products_match(a, b.model_copy(update={"name": "Parle-G Glucose Biscuit"})))

    def test_embedded_weight_range(self):
        from api.matching import normalize_quantity
        self.assertEqual(normalize_quantity("Baby Potato 450-550g"), "450g-550g")

    def test_stable_listing_identity(self):
        from api.matching import stable_listing_id
        a = PlatformProduct(platform="flipkart", name="Rice", price=100, product_url="https://www.flipkart.com/rice/p/item?pid=ABC")
        b = a.model_copy(update={"price": 110, "product_url": "https://www.flipkart.com/new-rice/p/item?pid=ABC&tracking=1"})
        self.assertIsNotNone(stable_listing_id(a))
        self.assertEqual(stable_listing_id(a), stable_listing_id(b))
        self.assertNotEqual(stable_listing_id(a), stable_listing_id(b.model_copy(update={"product_url": "https://www.flipkart.com/rice/p/item?pid=XYZ"})))
        self.assertIsNone(stable_listing_id(a.model_copy(update={"product_url": None})))


class TestPlatformStatuses(unittest.IsolatedAsyncioTestCase):
    async def test_platform_outcomes(self):
        from unittest.mock import AsyncMock, patch
        from api.search import run_single_scraper, SCRAPERS
        from scraper.zepto import ZeptoAuthRequired

        product = PlatformProduct(platform="zepto", name="Milk", price=30)
        with patch("api.search._is_platform_enabled", return_value=True):
            for outcome, expected in [
                ([product], "SUCCESS"),
                ([], "EMPTY_OR_UNAVAILABLE"),
                (ZeptoAuthRequired(), "AUTH_REQUIRED"),
                (TimeoutError(), "TIMEOUT"),
                (RuntimeError(), "ERROR"),
            ]:
                mock = AsyncMock()
                if isinstance(outcome, Exception):
                    mock.side_effect = outcome
                else:
                    mock.return_value = outcome
                with patch.object(SCRAPERS["zepto"], "search", mock):
                    products, status = await run_single_scraper("zepto", "Milk", "122001", None, None)
                    self.assertEqual(status.status, expected)
                    self.assertEqual(status.product_count, len(products))

    async def test_disabled_and_unknown(self):
        from unittest.mock import patch
        from api.search import run_single_scraper
        with patch("api.search._is_platform_enabled", return_value=False):
            for platform, expected in [("zepto", "DISABLED"), ("invalid", "UNKNOWN_PLATFORM")]:
                products, status = await run_single_scraper(platform, "Milk", "122001", None, None)
                self.assertEqual(products, [])
                self.assertEqual(status.status, expected)


class TestDatabaseRepository(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_database()

    async def asyncTearDown(self):
        await engine.dispose()

    async def test_alert_lifecycle(self):
        alert = await create_alert(
            product_query="test milk",
            target_price=40.0,
            pin="110001",
            platform="zepto",
        )
        self.assertIsNotNone(alert)
        self.assertEqual(alert.product_query, "test milk")
        self.assertEqual(alert.target_price, 40.0)

        alerts = await get_alerts(active_only=True)
        self.assertTrue(any(a.id == alert.id for a in alerts))

        await update_alert_check_time(alert.id)

        deleted = await delete_alert(alert.id)
        self.assertTrue(deleted)

    async def test_save_product_snapshot_and_history(self):
        test_prod_name = f"Test Product {datetime.datetime.now().timestamp()}"
        await save_product_and_snapshot(
            normalized_name=test_prod_name,
            platform="blinkit",
            name=test_prod_name,
            price=99.0,
            pin="110001",
            brand="amul",
            quantity="500g",
        )
        history = await get_price_history_by_normalized_name(test_prod_name)
        self.assertGreaterEqual(len(history), 1)
        self.assertEqual(history[0]["price"], 99.0)

        tracked = await get_all_tracked_products(limit=10)
        matched = [p for p in tracked if p["name"] == test_prod_name]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["brand"], "amul")

    async def test_save_search_record(self):
        await save_search_record(query="tea", pin="110001", results_json="[]")


class TestAPIEndpoints(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_database()

    async def asyncTearDown(self):
        await engine.dispose()

    async def test_endpoints(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/health")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["status"], "ok")

            res = await client.get("/location")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("pin", data)
            self.assertIn("lat", data)
            self.assertIn("lon", data)

            res = await client.post("/location", json={"pin": "000000"})
            self.assertEqual(res.status_code, 400)

            res = await client.get("/openapi.json")
            self.assertEqual(res.status_code, 200)

            from api.config import settings
            if not settings.legacy_alerts_enabled or settings.production_mode:
                res = await client.get("/alerts")
                self.assertEqual(res.status_code, 404)

            res = await client.get("/history?name=nonexistent")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["history"], [])

            res = await client.get("/history/products")
            self.assertEqual(res.status_code, 200)
            self.assertIsInstance(res.json()["products"], list)

    async def test_legacy_alert_router(self):
        from fastapi import FastAPI
        from api.alerts import router
        legacy_app = FastAPI()
        legacy_app.include_router(router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=legacy_app), base_url="http://test") as client:
            res = await client.post(
                "/alerts",
                json={
                    "product_query": "coffee",
                    "target_price": 120.0,
                    "pin": "110001",
                },
            )
            self.assertEqual(res.status_code, 200)
            created_alert = res.json()
            self.assertEqual(created_alert["product_query"], "coffee")

            res = await client.get("/alerts")
            self.assertEqual(res.status_code, 200)

            res = await client.delete(f"/alerts/{created_alert['id']}")
            self.assertEqual(res.status_code, 200)



if __name__ == "__main__":
    unittest.main()
