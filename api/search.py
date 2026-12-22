import asyncio
import json
import logging
import time
from fastapi import APIRouter, HTTPException
from api.scrape_lease import run_with_scrape_lease, ScrapeLeaseUnavailable
from api.direct_lease import run_direct_owned
from api.config import settings
from api.models import (
    SearchRequest,
    SearchResponse,
    PlatformProduct,
    PlatformStatus,
    PriceHistoryResponse,
    PriceHistoryItem,
    TrackedProductsResponse,
    TrackedProductItem,
)
from api.matching import group_products
from api.master_shadow import observe as observe_master_shadow
from api.geo import geocode_pin
from scraper.blinkit import BlinkitScraper
from scraper.zepto import ZeptoScraper, ZeptoAuthRequired
from scraper.instamart import InstamartScraper, InstamartRateLimited
from scraper.flipkart import FlipkartScraper, FlipkartRateLimited, FlipkartAuthRequired
from scraper.bigbasket import BigBasketScraper
from db.repository import (
    save_search_record,
    save_product_and_snapshot,
    get_price_history_by_normalized_name,
    get_all_tracked_products,
)
from api.relevance import filter_relevant_products
from db.mongo import save_snapshot, database, snapshot_key, collection_claim
from datetime import datetime, timezone
from api.platform_health import cooling_down, record_health, rate_limit_active, record_rate_limit
logger = logging.getLogger(__name__)

router = APIRouter(tags=["search"])

SCRAPERS = {
    "blinkit": BlinkitScraper(),
    "zepto": ZeptoScraper(),
    "instamart": InstamartScraper(),
    "flipkart": FlipkartScraper(),
    "bigbasket": BigBasketScraper(),
}

SEARCH_CACHE: dict[str, tuple[float, SearchResponse]] = {}
_cache_lock = asyncio.Lock()
_search_lock = asyncio.Lock()
_platform_slots = asyncio.Semaphore(3)
_last_search_finished = time.monotonic()


async def release_idle_browsers():
    while True:
        await asyncio.sleep(15)
        if _search_lock.locked() or time.monotonic() - _last_search_finished < 60:
            continue
        async with _search_lock:
            if time.monotonic() - _last_search_finished >= 60:
                for name in ('zepto', 'instamart'):
                    scraper = SCRAPERS[name]
                    if scraper._context is not None:
                        async with scraper.lock:
                            await scraper.close_context()
                        logger.info('IDLE_BROWSER_RELEASE %s', name)



async def close_all_scrapers() -> None:
    for scraper in SCRAPERS.values():
        await scraper.close_context()


async def run_single_scraper(
    scraper_name: str, query: str, pin: str, lat: float | None, lon: float | None
) -> tuple[list[PlatformProduct], PlatformStatus]:
    started = time.monotonic()
    products = []
    scraper = SCRAPERS.get(scraper_name)
    if not scraper:
        status = "UNKNOWN_PLATFORM"
    elif not _is_platform_enabled(scraper_name):
        status = "DISABLED"
    else:
        try:
            products = await asyncio.wait_for(
                scraper.search(query=query, pin=pin, lat=lat, lon=lon),
                timeout=settings.scraper_timeout_seconds,
            )
            status = "SUCCESS" if products else "EMPTY_OR_UNAVAILABLE"
        except (InstamartRateLimited, FlipkartRateLimited):
            status = "RATE_LIMITED"
            try:
                await record_rate_limit(scraper_name)
            except Exception:
                logger.exception("Rate limit persistence failed")
        except (ZeptoAuthRequired, FlipkartAuthRequired):
            status = "AUTH_REQUIRED"
        except asyncio.TimeoutError:
            status = "TIMEOUT"
        except Exception:
            logger.exception("Scraper %s failed", scraper_name)
            status = "ERROR"
    return products, PlatformStatus(platform=scraper_name, status=status,
        product_count=len(products), elapsed_ms=int((time.monotonic() - started) * 1000))


async def resolve_lat_lon(pin: str, lat: float | None, lon: float | None) -> tuple[float, float]:
    place = await geocode_pin(pin)
    if not place:
        return (
            lat if lat is not None else settings.default_lat,
            lon if lon is not None else settings.default_lon,
        )
    if lat is not None and lon is not None and abs(lat - place["lat"]) < 0.5 and abs(lon - place["lon"]) < 0.5:
        return (lat, lon)
    return (place["lat"], place["lon"])


def _is_platform_enabled(platform: str) -> bool:
    mapping = {
        "blinkit": settings.enable_blinkit,
        "zepto": settings.enable_zepto,
        "instamart": settings.enable_instamart,
        "flipkart": settings.enable_flipkart,
        "bigbasket": settings.enable_bigbasket,
    }
    return mapping.get(platform, True)


async def execute_concurrent_search(
    query: str,
    pin: str,
    lat: float | None = None,
    lon: float | None = None,
    platforms: list[str] | None = None,
    force_refresh: bool = False,
    retry_partial: bool = False,
) -> SearchResponse:
    async with _search_lock:
        if collection_claim.get() is not None:
            if lat is None or lon is None:
                raise ValueError("Owned collection requires explicit coordinates")
        else:
            lat, lon = await resolve_lat_lon(pin, lat, lon)
        identity = snapshot_key(" ".join(query.casefold().split()), pin, lat, lon,
                                platforms if platforms is not None else list(SCRAPERS))
        async def operation():
            return await _execute_search(query, pin, lat, lon, platforms, force_refresh, retry_partial,
                                         location_resolved=True)

        async def coordinated():
            if collection_claim.get() is not None or not settings.production_mode:
                return await operation()
            return await run_direct_owned(identity, operation)

        global _last_search_finished
        try:
            return await run_with_scrape_lease(identity, coordinated)
        finally:
            _last_search_finished = time.monotonic()


async def _limited_scraper(platform, query, pin, lat, lon):
    async with _platform_slots:
        if platform not in SCRAPERS or not _is_platform_enabled(platform):
            return await run_single_scraper(platform, query, pin, lat, lon)
        try:
            return await run_with_scrape_lease(
                "platform:" + platform,
                lambda: _scrape_platform_owned(platform, query, pin, lat, lon))
        except ScrapeLeaseUnavailable:
            # Coordination contention is not a vendor failure.
            logger.info("Platform coordination unavailable: %s", platform)
            return [], PlatformStatus(platform=platform, status="ERROR", product_count=0, elapsed_ms=0)


async def _scrape_platform_owned(platform, query, pin, lat, lon):
    try:
        if await rate_limit_active(platform):
            return [], PlatformStatus(platform=platform, status="RATE_LIMITED", product_count=0, elapsed_ms=0)
        if await cooling_down(platform, pin, lat, lon):
            return [], PlatformStatus(platform=platform, status="ERROR", product_count=0, elapsed_ms=0)
    except Exception:
        logger.exception("Platform health read failed")
        if platform in {"instamart", "flipkart"}:
            return [], PlatformStatus(platform=platform, status="ERROR", product_count=0, elapsed_ms=0)
    products, status = await run_single_scraper(platform, query, pin, lat, lon)
    try:
        await record_health(status, pin, lat, lon)
    except Exception:
        logger.exception("Platform health write failed")
    return products, status


async def _execute_search(
    query: str,
    pin: str,
    lat: float | None = None,
    lon: float | None = None,
    platforms: list[str] | None = None,
    force_refresh: bool = False,
    retry_partial: bool = False,
    location_resolved: bool = False,
) -> SearchResponse:
    if not location_resolved:
        lat, lon = await resolve_lat_lon(pin, lat, lon)
    normalized_query = query.strip().lower()
    cache_key = f"{normalized_query}:{pin}:{lat}:{lon}:{sorted(set(platforms)) if platforms is not None else 'all'}"

    now = time.time()
    async with _cache_lock:
        if not force_refresh and cache_key in SEARCH_CACHE:
            cached_time, cached_response = SEARCH_CACHE[cache_key]
            if now - cached_time < settings.cache_ttl_seconds:
                return cached_response.model_copy(update={'cached': True, 'query': query})
            del SEARCH_CACHE[cache_key]

    selected_platforms = list(dict.fromkeys(platforms if platforms is not None else SCRAPERS.keys()))

    retained_products = []
    retained_statuses = []
    retained_times = {}
    db = database() if retry_partial else None
    if db is not None:
        previous = await db.search_snapshots.find_one({"_id": snapshot_key(query, pin, lat, lon, selected_platforms), "complete": False})
        if previous:
            old = SearchResponse.model_validate(previous["response"])
            times = previous.get("platform_observed_at", {})
            for status in old.platform_statuses:
                stamp = times.get(status.platform, previous["observed_at"])
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - stamp).total_seconds()
                if status.status == "SUCCESS" and 0 <= age < 600 and _is_platform_enabled(status.platform):
                    retained_statuses.append(status)
                    retained_times[status.platform] = stamp
            retained = set(retained_times)
            retained_products = [p for g in old.results for p in g.platforms if p.platform in retained]

    collection_started_at = datetime.now(timezone.utc)
    tasks = [
        _limited_scraper(platform, query, pin, lat, lon)
        for platform in selected_platforms if platform not in retained_times
    ]

    scraped_batches = await asyncio.gather(*tasks)

    all_products: list[PlatformProduct] = list(retained_products)
    platform_statuses = list(retained_statuses)
    for batch, status in scraped_batches:
        all_products.extend(batch)
        platform_statuses.append(status)

    relevant_products = filter_relevant_products(
    query=query,
    products=all_products
)

    observe_master_shadow([p for p in relevant_products if p.platform not in retained_times])
    grouped_results = group_products(relevant_products)

    save_tasks = [
        save_product_and_snapshot(
            normalized_name=group.normalized_name,
            platform=product.platform,
            name=product.name,
            price=product.price,
            pin=pin,
            quantity=product.quantity,
            brand=group.brand,
            image_url=product.image_url,
            product_url=product.product_url,
            mrp=product.mrp,
            in_stock=product.in_stock,
        )
        for group in grouped_results
        for product in group.platforms if product.platform not in retained_times
    ]
    if save_tasks:
        if collection_claim.get() is None:
            await asyncio.gather(*save_tasks, return_exceptions=True)
        else:
            for task in save_tasks:
                task.close()

    response = SearchResponse(
        query=query,
        pin=pin,
        total_groups=len(grouped_results),
        cached=False,
        results=grouped_results,
        platform_statuses=platform_statuses,
    )

    try:
        await save_snapshot(response, lat, lon, selected_platforms, retained_times=retained_times, collection_started_at=collection_started_at)
    except Exception:
        logger.exception("MongoDB snapshot write failed")
        if collection_claim.get() is not None or settings.production_mode:
            raise

    if collection_claim.get() is not None:
        return response

    serialized_results = json.dumps([g.model_dump() for g in grouped_results])
    await save_search_record(query=query, pin=pin, results_json=serialized_results)

    async with _cache_lock:
        expired = [k for k, (t, _) in SEARCH_CACHE.items() if now - t >= settings.cache_ttl_seconds]
        for k in expired:
            SEARCH_CACHE.pop(k, None)
        if len(SEARCH_CACHE) >= 500:
            oldest = min(SEARCH_CACHE.keys(), key=lambda k: SEARCH_CACHE[k][0])
            SEARCH_CACHE.pop(oldest, None)
        if grouped_results and settings.cache_ttl_seconds > 0 and all(s.status in {'SUCCESS', 'DISABLED'} for s in platform_statuses):
            SEARCH_CACHE[cache_key] = (
                time.time(),
                response
            )

    return response


@router.post("/search", response_model=SearchResponse)
async def search_products(request: SearchRequest) -> SearchResponse:
    try:
        return await execute_concurrent_search(
            query=" ".join(request.query.casefold().split()),
            pin=request.pin,
            lat=request.lat,
            lon=request.lon,
            platforms=request.platforms,
        )
    except ScrapeLeaseUnavailable as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from exc


@router.get("/history", response_model=PriceHistoryResponse)
async def get_product_history(name: str) -> PriceHistoryResponse:
    history_records = await get_price_history_by_normalized_name(name)
    items = [
        PriceHistoryItem(
            scraped_at=record["scraped_at"],
            platform=record["platform"],
            product_name=record["product_name"],
            price=record["price"],
            mrp=record["mrp"],
            in_stock=record["in_stock"],
            pin=record["pin"],
            logged_in=record["logged_in"],
        )
        for record in history_records
    ]
    return PriceHistoryResponse(normalized_name=name, history=items)


@router.get("/history/products", response_model=TrackedProductsResponse)
async def get_tracked_products() -> TrackedProductsResponse:
    products = await get_all_tracked_products()
    return TrackedProductsResponse(
        products=[
            TrackedProductItem(
                id=p["id"],
                normalized_name=p["normalized_name"],
                platform=p["platform"],
                name=p["name"],
                quantity=p["quantity"],
                brand=p["brand"],
                image_url=p["image_url"],
                product_url=p["product_url"],
                in_stock=p["in_stock"],
                updated_at=p["updated_at"],
            )
            for p in products
        ]
    )
