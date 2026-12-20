"""Public demand admission; never performs scraping in the request."""
import logging
import hashlib
from uuid import uuid4
from datetime import datetime, timezone
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from api.config import settings
from api.popularity import normalize_query
from db.cache import client
from db.mongo import snapshot_key

logger = logging.getLogger(__name__)
BUDGET = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
local fresh = redis.call('EXISTS', KEYS[2]) == 0
local n = tonumber(redis.call('GET', KEYS[2]) or '0')
if n >= 20 then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', 86400)
redis.call('INCR', KEYS[2])
if fresh then
    redis.call('EXPIRE', KEYS[2], 86400)
    redis.call('SET', KEYS[3], ARGV[1], 'EX', 86400)
end
return redis.call('GET', KEYS[3]) or 'legacy'
"""

REFUND = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('GET', KEYS[3]) ~= ARGV[2] then return 0 end
local n = tonumber(redis.call('GET', KEYS[2]) or '0')
if n <= 0 then return 0 end
redis.call('DECR', KEYS[2])
redis.call('DEL', KEYS[1])
return 1
"""


# Limit distinct missing-query votes per network identity, not per request.
VOTE = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then
    return redis.call('SCARD', KEYS[1])
end
local n = tonumber(redis.call('GET', KEYS[2]) or '0')
if n >= 10 then return 0 end
redis.call('INCR', KEYS[2])
if n == 0 then redis.call('EXPIRE', KEYS[2], 86400) end
redis.call('SADD', KEYS[1], ARGV[1])
if redis.call('SCARD', KEYS[1]) == 1 then redis.call('EXPIRE', KEYS[1], 86400) end
return redis.call('SCARD', KEYS[1])
"""


RELEASE_LOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


async def admit_demand(db, query, pin, lat, lon, platforms, identity=None):
    if not settings.collection_enabled or not identity:
        return False
    query = normalize_query(query)
    # Reject unusual inputs and noncanonical platform subsets.
    if not 2 <= len(query) <= 80 or not any(c.isalnum() for c in query):
        return False
    if not all(c.isalnum() or c in " -." for c in query):
        return False
    if sorted(set(platforms)) != ["blinkit", "flipkart", "zepto"]:
        return False
    conn = None
    locked = False
    owner = uuid4().hex
    lock_key = "fixmoney:demand:admission-lock:v1"
    try:
        config = await db.system_configs.find_one({"_id": "public_demand"})
        if not config or config.get("enabled") is not True:
            return False
        now = datetime.now(timezone.utc)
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
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        votes = await conn.eval(VOTE, 2, "fixmoney:demand:votes:v2:" + key,
                                "fixmoney:demand:client:v2:" + digest, digest)
        if votes < (1 if config.get("on_demand") is True and settings.refresh_enabled else 3):
            return False
        locked = bool(await conn.set(lock_key, owner, nx=True, ex=120))
        if not locked:
            return False
        # Serialize public admissions and recheck after acquiring the lease.
        if await db.collection_queue.find_one({"_id": key}):
            return False
        if await db.collection_queue.count_documents(
            {"status": {"$in": ["PENDING", "RUNNING"]}}
        ) >= 20:
            return False
        budget_keys = ("fixmoney:demand:key:" + key,
                       "fixmoney:demand:budget:v1", "fixmoney:demand:budget-window:v1")
        window = await conn.eval(BUDGET, 3, *budget_keys, owner)
        if not window:
            return False
        result = await db.collection_queue.update_one({"_id": key}, {
            "$setOnInsert": {"query_key": query, "pin": pin, "lat": lat,
                "lon": lon, "platforms": sorted(set(platforms)),
                "next_attempt": now, "status": "PENDING", "attempts": 0,
                "created_at": now, "priority": 100 if config.get("on_demand") is True and settings.refresh_enabled else 20, "source": "public_demand"}
        }, upsert=True)
        if result.upserted_id is not None:
            return True
        # Acknowledged no-op: safe to refund only our own reservation in the same window.
        await conn.eval(REFUND, 3, *budget_keys, owner, window)
        return False
    except (PyMongoError, RedisError, OSError, ValueError):
        logger.warning("Public demand admission unavailable")
        return False
    finally:
        if locked:
            try:
                await conn.eval(RELEASE_LOCK, 1, lock_key, owner)
            except (RedisError, OSError, ValueError):
                logger.warning("Demand admission lease release unavailable")
