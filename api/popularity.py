import logging
from datetime import datetime, timezone, timedelta
from pymongo.errors import PyMongoError

from db.mongo import snapshot_key

logger = logging.getLogger(__name__)


def normalize_query(query):
    return " ".join(query.casefold().split())


def day_start(now):
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


async def record_search(db, query, pin, lat, lon, now=None):
    query = normalize_query(query)
    if not query or len(query) > 100 or not any(c.isalnum() for c in query):
        return
    day = day_start(now or datetime.now(timezone.utc))
    key = snapshot_key(query, pin, lat, lon, [day.isoformat()])
    try:
        await db.search_popularity.update_one(
            {"_id": key},
            {"$setOnInsert": {"query_key": query, "pin": pin, "lat": lat,
                              "lon": lon, "day": day, "expires_at": day + timedelta(days=8)},
             "$inc": {"search_count": 1}}, upsert=True)
    except PyMongoError:
        logger.warning("Popularity counter unavailable")


async def popular_searches(db, pin, lat, lon, limit, now=None):
    day = day_start(now or datetime.now(timezone.utc))
    cursor = await db.search_popularity.aggregate([
        {"$match": {"pin": pin, "lat": lat, "lon": lon,
                    "day": {"$gte": day - timedelta(days=6), "$lte": day}}},
        {"$group": {"_id": "$query_key", "search_count": {"$sum": "$search_count"}}},
        {"$sort": {"search_count": -1, "_id": 1}},
        {"$limit": limit},
        {"$project": {"_id": 0, "query": "$_id", "search_count": 1}},
    ])
    return await cursor.to_list(length=limit)
