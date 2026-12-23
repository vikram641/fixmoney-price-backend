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
Category = Literal["fruits_vegetables", "dairy_eggs", "groceries", "snacks", "beverages", "personal_care", "household", "health"]
# Existing catalog has no authoritative category field. Conservative title rules;
# exclusions prevent common cross-category collisions.
CATEGORY_RULES = {
    "fruits_vegetables": (r"\b(apple|banana|mango|orange|grapes|guava|papaya|pineapple|watermelon|pomegranate|kiwi|potato|onion|tomato|carrot|cucumber|capsicum|cauliflower|cabbage|spinach|broccoli|brinjal|okra|ginger|garlic|lemon|beans|peas)\b", r"\b(juice|drink|chips|pickle|sauce|powder|soap|shampoo|biscuit|jam|oil|flavou?red|dried|tea|cream)\b"),
    "dairy_eggs": (r"\b(milk|curd|yogurt|yoghurt|paneer|cheese|butter|ghee|eggs?|lassi|buttermilk)\b", r"\b(soap|shampoo|lotion|body|chocolate|biscuit|peanut|almond butter|coconut milk|protein powder)\b"),
    "groceries": (r"\b(rice|atta|flour|dal|lentils?|pulses|sugar|salt|spice|masala|oil|poha|sooji|besan|oats|pasta|noodles|chana|rajma|rava|maida)\b", r"\b(hair|body|massage|essential|shampoo|soap|chips|face|skin|engine)\b"),
    "snacks": (r"\b(chips|crisps|namkeen|biscuit[s]?|cookies|chocolate|popcorn|wafer[s]?|nachos|crackers|bhujia|cake|muffin)\b", r"\b(shampoo|soap|protein powder|body wash)\b"),
    "beverages": (r"\b(tea|coffee|juice|soft drink|energy drink|soda|cola|drinking water|sparkling water|coconut water|beverage)\b", r"\b(soap|shampoo|face|body|detergent|tea tree)\b"),
    "personal_care": (r"\b(shampoo|conditioner|toothpaste|toothbrush|body wash|face wash|face cream|sunscreen|deodorant|hair oil|lotion|hand wash|bath soap|sanitary pads|razor|moisturizer)\b", None),
    "household": (r"\b(detergent|dishwash|dishwashing|floor cleaner|toilet cleaner|laundry|garbage bag[s]?|tissue[s]?|paper towel[s]?|room freshener|scrubber|mop|bleach|surface cleaner)\b", None),
    "health": (r"\b(protein powder|whey protein|multivitamin[s]?|vitamin [a-z0-9]+|electrolyte[s]?|health supplement|nutrition supplement|bandage[s]?|thermometer|first aid|creatine|omega 3)\b", r"\b(shampoo|soap|face|body wash|lotion)\b"),
}

def category_filter(category):
    include, exclude = CATEGORY_RULES[category]
    rule = {"$regex": include, "$options": "i"}
    if exclude:
        rule["$not"] = {"$regex": exclude, "$options": "i"}
    return {"listing.name": rule}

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
async def browse(pin: str = Query(pattern=r"^[0-9]{6}$"),
                 lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
                 limit: int = Query(20, ge=1, le=50), cursor: str | None = Query(None, max_length=512),
                 platform: Platform | None = None, category: Category | None = None):
    if platform is None and category is None:
        raise HTTPException(422, "Provide platform or category")
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon, [platform] if platform else [])
    if not access["service_available"]:
        return {**access, "results": [], "has_more": False, "next_cursor": None}
    scope = snapshot_key("browse:" + (platform or "all") + (":" + category if category else ""), pin, lat, lon, [])
    query = {"pin": pin, "lat": lat, "lon": lon, "in_stock": True, "price": {"$gt": 0}}
    if cursor:
        price, key = decode_cursor(cursor, scope)
        query["$or"] = [{"price": {"$gt": price}}, {"price": price, "_id": {"$gt": key}}]
    pipeline = [{"$match": query}, {"$sort": {"price": 1, "_id": 1}},
                {"$lookup": {"from": "platform_listings", "localField": "listing_id", "foreignField": "_id", "as": "listing"}},
                {"$unwind": "$listing"}, {"$match": {"listing.platform": platform if platform else {"$in": access["available_platforms"]}, **(category_filter(category) if category else {})}},
                {"$limit": limit + 1}]
    try:
        rows = [r async for r in await db.latest_prices.aggregate(pipeline, maxTimeMS=5000)]
        page = rows[:limit]
        results = await comparisons(db, [r["listing"] for r in page], (pin, lat, lon), access["available_platforms"], datetime.now(timezone.utc), {r["listing_id"]: r for r in page})
    except PyMongoError:
        raise HTTPException(503, "Catalog query unavailable")
    return {**access, "platform": platform, **({"category": category} if category else {}), "sort": "price_asc", "results": results,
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
