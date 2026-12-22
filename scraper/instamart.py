import asyncio
import hashlib
import httpx
from db.mongo import database, snapshot_key
import logging
from urllib.parse import quote_plus, urlsplit, parse_qs
from api.models import PlatformProduct
from scraper.base import BaseScraper

logger = logging.getLogger(__name__)

IMG_PREFIX = "https://instamart-media-assets.swiggy.com/swiggy/image/upload/fl_lossy,f_auto,q_auto,h_272,w_252/"


def _money(val) -> float | None:
    if isinstance(val, dict):
        units = val.get("units")
        if units in (None, ""):
            return None
        try:
            return float(units) + float(val.get("nanos") or 0) / 1e9
        except (ValueError, TypeError):
            return None
    if isinstance(val, (int, float, str)) and str(val).strip():
        try:
            return float(str(val).replace("₹", "").replace(",", "").strip())
        except (ValueError, TypeError):
            return None
    return None


def parse_search(payload: dict) -> list[PlatformProduct]:
    products: list[PlatformProduct] = []
    seen = set()
    for card in (payload.get("data") or {}).get("cards") or []:
        inner = ((card.get("card") or {}).get("card") or {})
        items = ((inner.get("gridElements") or {}).get("infoWithStyle") or {}).get("items") or []
        for item in items:
            product_id = item.get("productId")
            for var in item.get("variations") or []:
                sku = var.get("skuId")
                if not sku or sku in seen:
                    continue
                price_info = var.get("price") or {}
                name = var.get("displayName") or item.get("displayName")
                offer_price = _money(price_info.get("offerPrice"))
                price = offer_price if offer_price is not None else _money(price_info.get("mrp"))
                if not name or price is None:
                    continue
                images = var.get("imageIds") or []
                in_stock = bool(item.get("inStock", True)) and bool(item.get("isAvail", True)) and bool((var.get("inventory") or {}).get("inStock", True))
                seen.add(sku)
                products.append(
                    PlatformProduct(
                        platform="instamart",
                        name=str(name).strip(),
                        price=price,
                        mrp=_money(price_info.get("mrp")),
                        quantity=var.get("quantityDescription"),
                        in_stock=in_stock,
                        product_url=None,
                        listing_id=hashlib.sha256(f"v1:instamart:{sku}".encode()).hexdigest(),
                        image_url=IMG_PREFIX + images[0] if images else None,
                        eta=None,
                    )
                )
    return products


class InstamartRateLimited(RuntimeError):
    pass


def check_rate_limit(http_status, body=None):
    if http_status == 429 or (isinstance(body, dict) and str(body.get("statusCode")) == "429"):
        raise InstamartRateLimited("Instamart rate limit (429)")


class InstamartScraper(BaseScraper):
    def __init__(self):
        super().__init__("instamart")

    async def search(self, query, pin, lat=None, lon=None):
        db = database()
        if db is None or lat is None or lon is None:
            raise RuntimeError("Instamart requires verified location configuration")
        config = await db.instamart_stores.find_one({
            "_id": snapshot_key("instamart", pin, lat, lon, []),
            "enabled": True, "verified": True,
        })
        if not config:
            raise RuntimeError("Instamart store mapping not verified for this location")
        params = {
            "offset": "0", "ageConsent": "false", "layoutId": "4771",
            "storeId": str(config["storeId"]),
            "primaryStoreId": str(config["primaryStoreId"]),
            "secondaryStoreId": str(config.get("secondaryStoreId") or ""),
        }
        async with self.lock:
            try:
                return await self._direct(query, params)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
                if not config.get("browser_fallback_enabled", False):
                    raise
                return await self._browser(query, params)

    async def _direct(self, query, params):
        products = {}
        offsets = set()
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            for _ in range(3):
                offset = params["offset"]
                if offset in offsets:
                    break
                offsets.add(offset)
                response = await client.post(
                    "https://instamart.in/api/instamart/search/v2",
                    params=params,
                    json={"facets": [], "sortAttribute": "", "query": query,
                          "search_results_offset": offset,
                          "page_type": "INSTAMART_AUTO_SUGGEST_PAGE",
                          "is_pre_search_tag": False},
                )
                check_rate_limit(response.status_code)
                response.raise_for_status()
                body = response.json()
                check_rate_limit(response.status_code, body)
                if not isinstance(body.get("data"), dict) or not isinstance(body["data"].get("cards"), list):
                    raise RuntimeError("Unexpected Instamart response")
                for product in parse_search(body):
                    products[product.listing_id] = product
                next_offset = (body["data"].get("pageOffset") or {}).get("nextOffset")
                if next_offset in (None, ""):
                    break
                params = {**params, "offset": str(next_offset)}
                await asyncio.sleep(1)
        return list(products.values())

    async def _browser(self, query, params):
        # Only a normally configured browser session is used; never inject cookies.
        context = await self.get_context(headless=False)
        page = await context.new_page()
        try:
            def matches(response):
                url = urlsplit(response.url)
                if url.hostname != "instamart.in" or url.path != "/api/instamart/search/v2":
                    return False
                args = parse_qs(url.query, keep_blank_values=True)
                return all(args.get(k) == [params[k]] for k in
                           ("storeId", "primaryStoreId", "secondaryStoreId", "offset"))
            async with page.expect_response(matches, timeout=30000) as pending:
                nav = await page.goto(
                    "https://instamart.in/search?custom_back=true&query=" + quote_plus(query),
                    wait_until="domcontentloaded", timeout=30000)
                if nav:
                    check_rate_limit(nav.status)
                if nav and nav.status >= 400:
                    raise RuntimeError(f"Instamart navigation HTTP {nav.status}")
            response = await pending.value
            check_rate_limit(response.status)
            if response.status != 200:
                raise RuntimeError(f"Instamart browser HTTP {response.status}")
            if (response.request.post_data_json or {}).get("query") != query:
                raise RuntimeError("Instamart browser query mismatch")
            body = await response.json()
            check_rate_limit(response.status, body)
            return parse_search(body)
        finally:
            await page.close()
