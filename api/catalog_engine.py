import re
from datetime import datetime, timezone, timedelta
from api.models import PlatformProduct
from api.matching import group_products
from api.relevance import matches_product_intent


def tokens(value):
    value = re.sub(r"(?<=\d)\s*(ml|kg|mg|g|l)\b", r" \1", value.casefold())
    return re.findall(r"[^\W_]+", value, flags=re.UNICODE)


def matches(query, listing):
    haystack = set(tokens(" ".join(str(listing.get(k) or "")
                                  for k in ("name", "quantity", "brand"))))
    wanted = tokens(query)
    return bool(wanted) and all(word in haystack for word in wanted)


FRESHNESS_SECONDS = 900


def is_fresh(observed, now):
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return observed >= now - timedelta(seconds=FRESHNESS_SECONDS)


async def search_listings(db, query, pin, lat, lon, platforms):
    # Bound the candidate scan; this is a small-catalog MVP, not full-text search.
    pipeline = [
        {"$match": {"pin": pin, "lat": lat, "lon": lon,
                    "observed_at": {"$gte": datetime.now(timezone.utc) - timedelta(seconds=FRESHNESS_SECONDS)}}},
        {"$sort": {"observed_at": -1}},
        {"$limit": 2000},
        {"$lookup": {"from": "platform_listings", "localField": "listing_id",
                     "foreignField": "_id", "as": "listing"}},
        {"$unwind": "$listing"},
        {"$match": {"listing.platform": {"$in": platforms}}},
    ]
    products, times = [], []
    async for row in await db.latest_prices.aggregate(pipeline):
        listing = row["listing"]
        if not matches(query, listing) or not matches_product_intent(query, listing.get("name") or ""):
            continue
        products.append(PlatformProduct.model_validate({**listing, **row}))
        observed = row["observed_at"]
        times.append(observed.replace(tzinfo=timezone.utc) if observed.tzinfo is None else observed)
        if len(products) >= 300:
            break
    groups = group_products(products)
    return groups, min(times) if times else None
