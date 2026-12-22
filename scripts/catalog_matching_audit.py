"""Audit existing catalog matches without scraping or database writes."""
import argparse
import json
from datetime import datetime, timezone, timedelta
from pymongo import MongoClient
from api.config import settings
from api.models import PlatformProduct
from api.matching import group_products

def run(a):
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        query = {"pin": a.pin, "lat": a.lat, "lon": a.lon}
        pipeline = [
            {"$match": query},
            {"$sort": {"observed_at": -1, "_id": 1}},
            {"$limit": a.limit + 1},
            {"$lookup": {"from": "platform_listings", "localField": "listing_id", "foreignField": "_id", "as": "listing"}},
            {"$unwind": "$listing"},
            {"$match": {"listing.platform": {"$in": ["zepto", "blinkit"]}}},
        ]
        rows = list(db.latest_prices.aggregate(pipeline, maxTimeMS=30000))
        products, stamps = [], []
        counts = {"zepto": 0, "blinkit": 0}
        for row in rows[:a.limit]:
            p = PlatformProduct.model_validate({**row["listing"], **row})
            products.append(p)
            counts[p.platform] += 1
            stamp = row["observed_at"]
            stamps.append(stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp)
        groups = group_products(products)
        matched = [g for g in groups if len({p.platform for p in g.platforms}) > 1]
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=900)
        print(json.dumps({"location": query, "platform_counts": counts,
            "groups": len(groups), "cross_platform_groups": len(matched),
            "fresh_rows": sum(s >= cutoff for s in stamps),
            "stale_rows": sum(s < cutoff for s in stamps),
            "scan_limit": a.limit, "scan_may_be_incomplete": True,
            "database_writes": False, "samples": [
                {"quantity": g.quantity, "products": [
                    {"platform": p.platform, "name": p.name, "quantity": p.quantity,
                     "price": p.price, "in_stock": p.in_stock} for p in g.platforms]}
                for g in matched[:a.samples]]}, indent=2, default=str))

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pin", default="122001")
    p.add_argument("--lat", type=float, default=28.46)
    p.add_argument("--lon", type=float, default=77.06)
    p.add_argument("--limit", type=int, default=3000)
    p.add_argument("--samples", type=int, default=15)
    a = p.parse_args()
    if not 1 <= a.limit <= 5000 or not 0 <= a.samples <= 100:
        p.error("Invalid bounds")
    run(a)
