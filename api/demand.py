"""Public demand admission; never performs scraping in the request."""
import logging
from datetime import datetime, timezone
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from api.config import settings
from api.popularity import normalize_query, day_start
from db.cache import client
from db.mongo import snapshot_key

logger = logging.getLogger(__name__)
BUDGET = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
local n = tonumber(redis.call('GET', KEYS[2]) or '0')
if n >= 20 then return 0 end
redis.call('SET', KEYS[1], '1', 'EX', 86400)
redis.call('INCR', KEYS[2])
if n == 0 then redis.call('EXPIRE', KEYS[2], 86400) end
return 1
"""


async def admit_demand(db, query, pin, lat, lon, platforms):
    if not settings.collection_enabled:
        return False
    query = normalize_query(query)
    # Reject unusual inputs and noncanonical platform subsets.
    if not 2 <= len(query) <= 80 or not any(c.isalnum() for c in query):
        return False
    if not all(c.isalnum() or c in " -." for c in query):
        return False
    if sorted(set(platforms)) != ["blinkit", "flipkart", "zepto"]:
        return False
    try:
        config = await db.system_configs.find_one({"_id": "public_demand"})
        if not config or config.get("enabled") is not True:
            return False
        now = datetime.now(timezone.utc)
        day = day_start(now)
        demand = await db.search_popularity.find_one({
            "_id": snapshot_key(query, pin, lat, lon, [day.isoformat()])
        })
        if not demand or demand.get("search_count", 0) < 3:
            return False
        key = snapshot_key(query, pin, lat, lon, platforms)
        if await db.collection_queue.find_one({"_id": key}):
            return False
        if await db.collection_queue.count_documents(
            {"status": {"$in": ["PENDING", "RUNNING"]}}
        ) >= 20:
            return False
        conn = client()
        if conn is None:
            return False
        if not await conn.eval(BUDGET, 2, "fixmoney:demand:key:" + key,
                               "fixmoney:demand:budget:v1"):
            return False
        result = await db.collection_queue.update_one({"_id": key}, {
            "$setOnInsert": {"query_key": query, "pin": pin, "lat": lat,
                "lon": lon, "platforms": sorted(set(platforms)),
                "next_attempt": now, "status": "PENDING", "attempts": 0,
                "created_at": now, "priority": 20, "source": "public_demand"}
        }, upsert=True)
        return result.upserted_id is not None
    except (PyMongoError, RedisError, OSError, ValueError):
        logger.warning("Public demand admission unavailable")
        return False
