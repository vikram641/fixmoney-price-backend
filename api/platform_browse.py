"""Read-only platform browse and listing detail; no scraper calls."""
import base64
import json
import math
from datetime import datetime, timezone
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from api.cities import location_status
from api.catalog_engine import FRESHNESS_SECONDS
from api.product_identity import identity
from db.mongo import database, snapshot_key

router = APIRouter(prefix="/v1/products", tags=["platform browse"])
Platform = Literal["blinkit", "zepto", "flipkart"]
FIELDS = ("name", "brand", "quantity", "image_url", "product_url", "platform")

def encode_cursor(scope, row):
    return base64.urlsafe_b64encode(json.dumps([scope, row["price"], row["_id"]], separators=(",", ":")).encode()).decode().rstrip("=")

def decode_cursor(token, scope):
    try:
        s, price, key = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        if s != scope or type(price) not in (int, float) or not math.isfinite(price) or price <= 0 or not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError()
        return price, key
    except (ValueError, TypeError, OverflowError, UnicodeError):
        raise HTTPException(400, "Invalid pagination cursor")

def card(listing, row, now):
    observed = row["observed_at"]
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = (now - observed).total_seconds()
    return {**{k: listing.get(k) for k in FIELDS},
            "listing_id": listing["_id"], "price": row["price"],
            "mrp": row.get("mrp"), "in_stock": row.get("in_stock") is True,
            "eta": row.get("eta"), "unit_pricing": row.get("unit_pricing"),
            "observed_at": observed.isoformat(), "stale": not 0 <= age <= FRESHNESS_SECONDS}

def signature(row):
    ident, _ = identity(row)
    if ident is None:
        return None
    return (ident["brand"], ident["quantity"], ident["title"], ident["attributes"])

async def comparisons(db, listings, location, allowed, now, selected_rows=None):
    # Batch fetch only linked master candidates and exact-name candidates.
    masters = list({x["master_id"] for x in listings if x.get("master_id")})
    names = list({x["name"] for x in listings if x.get("name")})
    clauses = []
    if masters:
        clauses.append({"master_id": {"$in": masters}})
    if names:
        clauses.append({"name": {"$in": names}})
    candidates = {x["_id"]: x for x in listings}
    if clauses:
        async for x in db.platform_listings.find({"$or": clauses, "platform": {"$in": allowed}}).limit(2001).max_time_ms(3000):
            candidates[x["_id"]] = x
            if len(candidates) > 2000:
                raise HTTPException(503, "Comparison candidate limit exceeded")
    pin, lat, lon = location
    keys = [snapshot_key(x, pin, lat, lon, []) for x in candidates]
    prices = {r["listing_id"]: r async for r in db.latest_prices.find({"_id": {"$in": keys}}).max_time_ms(3000)}
    prices.update(selected_rows or {})
    grouped = {}
    for x in candidates.values():
        sig = signature(x)
        if sig is not None:
            grouped.setdefault(sig, []).append(x)
    results = []
    for listing in listings:
        sig = signature(listing)
        matches = grouped.get(sig, []) if sig is not None else []
        offers = {listing["platform"]: card(listing, prices[listing["_id"]], now)} if listing["_id"] in prices else {}
        # Do not choose arbitrarily among ambiguous same-platform identities.
        by_platform = {}
        for x in matches:
            if x["_id"] != listing["_id"] and x["platform"] != listing["platform"] and x["_id"] in prices:
                by_platform.setdefault(x["platform"], []).append(x)
        for p, rows in by_platform.items():
            if len(rows) == 1:
                offers[p] = card(rows[0], prices[rows[0]["_id"]], now)
        selected = offers.get(listing["platform"])
        if selected is None:
            continue
        fresh = [x for x in offers.values() if x["in_stock"] and not x["stale"]]
        cheapest = min(fresh, key=lambda x: (x["price"], x["platform"])) if fresh else None
        results.append({**selected, "normalized_name": listing["name"],
                        "platforms": sorted(offers.values(), key=lambda x: (x["price"], x["platform"])),
                        "cheapest_available_price": cheapest["price"] if cheapest else None,
                        "cheapest_available_platform": cheapest["platform"] if cheapest else None,
                        "detail_params": {"listing_id": listing["_id"], "pin": pin, "lat": lat, "lon": lon}})
    return results

@router.get("/by-platform")
async def browse(platform: Platform, pin: str = Query(pattern=r"^[0-9]{6}$"),
                 lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
                 limit: int = Query(20, ge=1, le=50), cursor: str | None = Query(None, max_length=512)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon, [platform])
    if not access["service_available"]:
        return {**access, "results": [], "has_more": False, "next_cursor": None}
    scope = snapshot_key("browse:" + platform, pin, lat, lon, [])
    query = {"pin": pin, "lat": lat, "lon": lon, "in_stock": True, "price": {"$gt": 0}}
    if cursor:
        price, key = decode_cursor(cursor, scope)
        query["$or"] = [{"price": {"$gt": price}}, {"price": price, "_id": {"$gt": key}}]
    pipeline = [{"$match": query}, {"$sort": {"price": 1, "_id": 1}},
                {"$lookup": {"from": "platform_listings", "localField": "listing_id", "foreignField": "_id", "as": "listing"}},
                {"$unwind": "$listing"}, {"$match": {"listing.platform": platform}},
                {"$limit": limit + 1}]
    try:
        rows = [r async for r in await db.latest_prices.aggregate(pipeline, maxTimeMS=5000)]
        page = rows[:limit]
        results = await comparisons(db, [r["listing"] for r in page], (pin, lat, lon), access["available_platforms"], datetime.now(timezone.utc), {r["listing_id"]: r for r in page})
    except PyMongoError:
        raise HTTPException(503, "Catalog query unavailable")
    return {**access, "platform": platform, "sort": "price_asc", "results": results,
            "has_more": len(rows) > limit, "next_cursor": encode_cursor(scope, page[-1]) if len(rows) > limit else None}

@router.get("/detail/{listing_id}")
async def detail(listing_id: str, pin: str = Query(pattern=r"^[0-9]{6}$"),
                 lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180)):
    if len(listing_id) != 64 or any(c not in "0123456789abcdef" for c in listing_id):
        raise HTTPException(422, "Invalid listing_id")
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    try:
        listing = await db.platform_listings.find_one({"_id": listing_id})
        if not listing:
            raise HTTPException(404, "Listing not found")
        access = await location_status(db, pin, lat, lon, [listing["platform"]])
        if not access["service_available"]:
            return {**access, "product": None}
        results = await comparisons(db, [listing], (pin, lat, lon), access["available_platforms"], datetime.now(timezone.utc))
        if not results:
            raise HTTPException(404, "Listing not collected at location")
        return {**access, "product": results[0]}
    except PyMongoError:
        raise HTTPException(503, "Catalog query unavailable")
