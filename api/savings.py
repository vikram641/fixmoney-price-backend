from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, HTTPException, Query
from api.cities import location_status
from api.catalog_engine import FRESHNESS_SECONDS
from db.mongo import database, snapshot_key
from api.batch_prices import price_status
from math import isfinite
from api.matching import group_products
from api.models import PlatformProduct

router = APIRouter(prefix="/v1/savings", tags=["savings"])

def ranked_deals(rows, prices, listings, allowed, now, limit):
    deals = {}
    seen = set()
    for row in rows:
        for group in row.get("response", {}).get("results", []):
            products = []
            for p in group.get("platforms", []):
                lid = p.get("listing_id")
                listing = listings.get(lid)
                current = prices.get(lid)
                if not listing or listing.get("platform") != p.get("platform") or p.get("platform") not in allowed:
                    continue
                if any(listing.get(k) != p.get(k) for k in ("name", "quantity")):
                    continue
                if price_status(current, now) != "AVAILABLE":
                    continue
                price = current.get("price")
                if not isinstance(price, (int, float)) or not isfinite(price) or price <= 0:
                    continue
                observed = current["observed_at"]
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
                products.append({**p, **{k: current.get(k) for k in ("price", "mrp", "in_stock", "eta")},
                                 "unit_pricing": None, "observed_at": observed})
            # Preserve valid subgroups instead of rejecting the entire historical group.
            validated = group_products([PlatformProduct.model_validate(p) for p in products])
            by_id = {p["listing_id"]: p for p in products}
            for subgroup in validated:
                products = [by_id[p.listing_id] for p in subgroup.platforms if p.listing_id in by_id]
                if len({p["platform"] for p in products}) < 2:
                    continue
                key = tuple(sorted({p["listing_id"] for p in products}))
                if key in seen:
                    continue
                seen.add(key)
                low = min(products, key=lambda p: (p["price"], p["listing_id"]))
                high = max((p for p in products if p["platform"] != low["platform"]), key=lambda p: p["price"])
                saving = round(high["price"] - low["price"], 2)
                if saving <= 0:
                    continue
                deal = {"cheapest": low, "comparison": high, "savings": saving,
                        "observed_at": min(low["observed_at"], high["observed_at"])}
                key = low["listing_id"]
                if key not in deals or deals[key]["savings"] < saving:
                    deals[key] = deal
    return sorted(deals.values(), key=lambda d: (-d["savings"], d["cheapest"]["listing_id"]))[:limit]

@router.get("/best")
async def best(pin: str = Query(pattern=r"^[0-9]{6}$"), lat: float = Query(ge=-90, le=90),
               lon: float = Query(ge=-180, le=180), limit: int = Query(20, ge=1, le=50)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "deals": []}
    now = datetime.now(timezone.utc)
    rows = await db.search_snapshots.find({"pin": pin, "lat": lat, "lon": lon,
        "complete": True, "observed_at": {"$gte": now - timedelta(seconds=FRESHNESS_SECONDS), "$lte": now},
        "platforms": {"$not": {"$elemMatch": {"$nin": access["available_platforms"]}}}
        }).sort("observed_at", -1).limit(100).to_list(length=100)
    allowed = set(access["available_platforms"])
    if "instamart" in allowed:
        verified = await location_status(db, pin, lat, lon, ["instamart"])
        if not verified["service_available"]:
            allowed.discard("instamart")
    ids = list(dict.fromkeys(p["listing_id"] for row in rows
        for group in row.get("response", {}).get("results", [])
        for p in group.get("platforms", []) if p.get("listing_id")))
    prices, listings = {}, {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        keys = [snapshot_key(i, pin, lat, lon, []) for i in chunk]
        async for price in db.latest_prices.find({"_id": {"$in": keys}}):
            prices[price["listing_id"]] = price
        async for listing in db.platform_listings.find({"_id": {"$in": chunk}}):
            listings[listing["_id"]] = listing
    return {"deals": ranked_deals(rows, prices, listings, allowed, datetime.now(timezone.utc), limit),
            "source": "latest_prices"}

@router.get("/recent-searches")
async def recent(pin: str = Query(pattern=r"^[0-9]{6}$"), lat: float = Query(ge=-90, le=90),
                 lon: float = Query(ge=-180, le=180)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "queries": []}
    rows = await db.search_snapshots.find({"pin": pin, "lat": lat, "lon": lon},
        {"query_key": 1}).sort("observed_at", -1).limit(100).to_list(length=100)
    return {"queries": list(dict.fromkeys(r["query_key"] for r in rows))[:20]}


@router.get("/popular-searches")
async def popular(pin: str = Query(pattern=r"^[0-9]{6}$"), lat: float = Query(ge=-90, le=90),
                  lon: float = Query(ge=-180, le=180), limit: int = Query(10, ge=1, le=50)):
    from api.popularity import popular_searches
    from pymongo.errors import PyMongoError
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "queries": []}
    try:
        queries = await popular_searches(db, pin, lat, lon, limit)
    except PyMongoError:
        raise HTTPException(503, "Popularity unavailable")
    return {"queries": queries, "window_days": 7, "source": "search_requests"}
