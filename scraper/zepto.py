
import asyncio
import json
import logging
import re

from urllib.parse import quote_plus, unquote, urljoin
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from api.models import PlatformProduct
from scraper.base import BaseScraper

logger = logging.getLogger(__name__)

HOME = "https://www.zepto.com/"


class ZeptoAuthRequired(Exception):
    pass


class ZeptoScraper(BaseScraper):

    def __init__(self):
        super().__init__("zepto")

        self._located_pin: str | None = None
        self._serviceable = False
        self._searches_in_context = 0
        self._location_context = None

    async def _close_search_tabs(self, context, keep):
        pages = list(context.pages)
        for page in pages:
            if page is keep:
                continue
            try:
                await asyncio.wait_for(page.close(), timeout=5)
            except Exception as exc:
                logger.warning("Zepto: Tab cleanup failed: %s", exc)
        remaining = len(context.pages)
        logger.info("Zepto: Tab cleanup: before=%s remaining=%s", len(pages), remaining)
        if remaining != 1 or keep.is_closed():
            self._searches_in_context = 30

    async def _cookie(
        self, context, name: str
    ) -> str | None:

        for cookie in await context.cookies(HOME):
            if cookie["name"] == name:
                return cookie["value"]

        return None

    async def _save_debug(self, page):

        try:
            await page.screenshot(
                path="zepto_location_debug.png"
            )

            html = await page.content()

            with open(
                "zepto_location_debug.html",
                "w",
                encoding="utf-8"
            ) as file:
                file.write(html)

            logger.info("Zepto: Debug files saved")

        except Exception as exc:
            logger.warning(
                "Zepto: Debug capture failed: %s", exc
            )

    async def _set_location(
        self, context, page, pin: str
    ) -> bool:

        logger.info(
            "Zepto: Setting location for PIN %s", pin
        )

        await page.goto(
            HOME,
            wait_until="domcontentloaded",
            timeout=30000
        )

        address = page.locator(
            '[data-testid="user-address"]'
        )

        await address.wait_for(
            state="visible",
            timeout=15000
        )

        await address.click()

        box = page.locator(
            'input[placeholder="Search a new address"]'
        )

        await box.wait_for(
            state="visible",
            timeout=10000
        )

        await box.fill("")

        await box.press_sequentially(
            pin,
            delay=150
        )

        logger.info("Zepto: PIN entered: %s", pin)

        suggestions = page.locator(
            '[data-testid="address-search-item"]'
        )

        await suggestions.first.wait_for(
            state="visible",
            timeout=15000
        )

        logger.info(
            "Zepto: Address suggestions found: %s",
            await suggestions.count()
        )

        await suggestions.first.click()

        logger.info(
            "Zepto: Address suggestion clicked"
        )

        # Updated confirmation selector
        confirm = page.get_by_text(
            "Confirm & Continue",
            exact=True
        ).first

        try:
            await confirm.wait_for(
                state="visible",
                timeout=20000
            )

            logger.info(
                "Zepto: Confirmation button found"
            )

            await confirm.click(timeout=10000)

            logger.info(
                "Zepto: Confirmation button clicked"
            )

        except PlaywrightTimeoutError:

            # Some location flows may finish directly
            if await box.is_visible():

                logger.warning(
                    "Zepto: Confirmation button not detected"
                )

                await self._save_debug(page)

                return False

        # Wait for location selector to close
        try:
            await box.wait_for(
                state="hidden",
                timeout=15000
            )

            await confirm.wait_for(
                state="hidden",
                timeout=10000
            )

        except PlaywrightTimeoutError:

            logger.warning(
                "Zepto: LOCATION_SELECTION_INCOMPLETE"
            )

            await self._save_debug(page)

            return False

        # Check serviceability
        for _ in range(10):

            raw = await self._cookie(
                context,
                "serviceability"
            )

            if raw:
                try:
                    data = json.loads(unquote(raw))

                    serviceable = bool(
                        (
                            data.get("primaryStore")
                            or {}
                        ).get("serviceable")
                    )

                    if serviceable:

                        logger.info(
                            "Zepto: Serviceability confirmed"
                        )

                        return True

                except (ValueError, TypeError):
                    pass

            await page.wait_for_timeout(500)

        logger.warning(
            "Zepto: Serviceability not confirmed"
        )

        await self._save_debug(page)

        return False

    async def parse_cards(self, cards, eta=None) -> list[PlatformProduct]:
        products = []
        # Extract product details
        for card in await cards.all():

            try:

                name = await card.locator(
                    '[data-slot-id="ProductName"]'
                ).inner_text(timeout=3000)

                quantity = await card.locator(
                    '[data-slot-id="PackSize"]'
                ).inner_text(timeout=3000)

                price_text = await card.locator(
                    '[data-slot-id="EdlpPrice"]'
                ).inner_text(timeout=3000)

                prices = re.findall(
                    r"₹\s*([\d,]+(?:\.\d+)?)",
                    price_text
                )

                if not prices:
                    continue

                price = float(
                    prices[0].replace(",", "")
                )

                mrp = (
                    float(
                        prices[1].replace(",", "")
                    )
                    if len(prices) > 1
                    else None
                )

                href = await card.get_attribute(
                    "href",
                    timeout=3000
                )

                # Extract product image
                image_url = None

                try:

                    await card.scroll_into_view_if_needed(
                        timeout=3000
                    )

                    img = card.locator("img").first

                    image_url = await img.evaluate(
                        "(img) => img.currentSrc || img.src",
                        timeout=3000
                    )

                    if (
                        not image_url
                        or "defaultPlaceholder" in image_url
                    ):
                        image_url = None

                except Exception:
                    pass

                # Check stock availability
                stock = await card.locator(
                    '[data-is-out-of-stock]'
                ).first.get_attribute(
                    "data-is-out-of-stock",
                    timeout=3000
                )

                products.append(
                    PlatformProduct(
                        platform="zepto",
                        name=name.strip(),
                        price=price,
                        mrp=mrp,
                        quantity=quantity.strip(),
                        in_stock=stock == "false",
                        product_url=(
                            urljoin(HOME, href)
                            if href else None
                        ),
                        image_url=image_url,
                        eta=eta
                    )
                )

            except Exception as exc:

                logger.warning(
                    "Zepto: Product parsing failed: %s",
                    exc
                )

        return products

    async def search(
        self,
        query: str,
        pin: str,
        lat: float | None = None,
        lon: float | None = None
    ) -> list[PlatformProduct]:

        async with self.lock:

            if self._searches_in_context >= 30:
                logger.info("Zepto: Recycling browser session after searches or failed cleanup")
                await self.close_context()
                self._searches_in_context = 0
            context = await self.get_context()
            if context is not self._location_context:
                self._located_pin = None
                self._serviceable = False
                self._location_context = context
                self._searches_in_context = 0
            # Keep one live tab: closing the last headed Chromium tab can exit it.
            page = None
            self._searches_in_context += 1
            try:
                page = next((p for p in context.pages if not p.is_closed()), None)
                if page is None:
                    page = await context.new_page()
                await self._close_search_tabs(context, page)
                if len(context.pages) != 1 or page.is_closed():
                    raise RuntimeError("Zepto browser tabs could not be stabilized")
                # Reused pages must not accumulate route handlers.
                await page.unroute_all(behavior="wait")

                # Block unnecessary resources
                await page.route(
                    "**/*",
                    lambda route: (
                        route.abort()
                        if route.request.resource_type
                        in ["media", "font"]
                        else route.continue_()
                    )
                )

                # Set location
                if (
                    self._located_pin != pin
                    or not self._serviceable
                ):

                    self._serviceable = (
                        await self._set_location(
                            context,
                            page,
                            pin
                        )
                    )

                    self._located_pin = (
                        pin if self._serviceable else None
                    )

                if not self._serviceable:

                    logger.warning(
                        "Zepto: Location setup failed for %s",
                        pin
                    )

                    return []

                # Open search page
                search_url = (
                    f"{HOME}search?"
                    f"query={quote_plus(query.strip())}"
                )

                logger.info(
                    "Zepto: Searching for %s", query
                )

                await page.goto(
                    search_url,
                    wait_until="domcontentloaded",
                    timeout=30000
                )

                cards = page.locator(
                    '[data-testid="product-card"]'
                )

                login_required = page.get_by_text(
                    "Oops! Please login to continue searching",
                    exact=False
                )

                # Wait for products or authentication message
                await cards.first.or_(
                    login_required
                ).first.wait_for(
                    state="visible",
                    timeout=30000
                )

                if await login_required.is_visible():

                    logger.warning(
                        "Zepto: AUTH_REQUIRED - "
                        "Manual login needed"
                    )

                    raise ZeptoAuthRequired("Manual login needed")

                # Extract delivery time
                eta = None

                try:
                    eta_text = await page.locator(
                        '[data-testid="delivery-time"]'
                    ).first.inner_text(timeout=3000)

                    eta = " ".join(eta_text.split())

                except Exception:

                    logger.warning(
                        "Zepto: Delivery time unavailable"
                    )

                products = []

                logger.info(
                    "Zepto: Product cards found: %s",
                    await cards.count()
                )

                products = await self.parse_cards(cards, eta)

                logger.info(
                    "Zepto: %s products extracted",
                    len(products)
                )

                return products

            except ZeptoAuthRequired:
                raise

            except PlaywrightTimeoutError as exc:
                self._located_pin = None
                self._serviceable = False
                raise TimeoutError('Zepto browser timeout') from exc

            except Exception as exc:

                self._located_pin = None
                self._serviceable = False

                logger.error(
                    "Zepto search failed: %s",
                    exc
                )

                raise

            finally:

                if page is not None and not page.is_closed():
                    try:
                        await page.goto("about:blank", wait_until="commit", timeout=5000)
                        await page.unroute_all(behavior="wait")
                    except Exception as exc:
                        logger.warning("Zepto: Page reset failed: %s", exc)
                        self._searches_in_context = 30
                    await self._close_search_tabs(context, page)
                else:
                    self._searches_in_context = 30
