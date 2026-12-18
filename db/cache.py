import json
from uuid import uuid4
from redis.asyncio import Redis, BlockingConnectionPool
from redis.exceptions import RedisError
from api.config import settings

_client = None


def client():
    global _client
    if not settings.redis_url:
        return None
    if _client is None:
        pool = BlockingConnectionPool.from_url(
            settings.redis_url, decode_responses=True,
            socket_connect_timeout=settings.redis_connect_timeout,
            socket_timeout=settings.redis_socket_timeout,
            max_connections=settings.redis_max_connections,
            timeout=settings.redis_pool_timeout,
        )
        _client = Redis.from_pool(pool)
    return _client


# A random generation avoids ABA when a generation key expires.
# Both keys share a Redis Cluster hash tag.
def snapshot_keys(key):
    prefix = "fixmoney:catalog:v2:{" + key + "}"
    return prefix + ":data", prefix + ":generation"


WRITE_IF_CURRENT = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""

INVALIDATE = """
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2])
redis.call('DEL', KEYS[1])
return 1
"""


async def snapshot_generation(key):
    try:
        conn = client()
        if conn is not None:
            _, generation = snapshot_keys(key)
            await conn.set(generation, uuid4().hex, nx=True,
                           ex=max(300, settings.redis_catalog_ttl_seconds * 2))
            return await conn.get(generation)
    except (RedisError, ValueError, OSError):
        pass
    return None


async def read_snapshot(key):
    try:
        conn = client()
        if conn is not None:
            data, _ = snapshot_keys(key)
            value = await conn.get(data)
            if value:
                return json.loads(value)
    except (RedisError, ValueError, OSError):
        pass
    return None


async def write_snapshot(key, doc, generation=None):
    # No token means no safe cache fill; Mongo remains authoritative.
    if not generation:
        return False
    try:
        conn = client()
        if conn is not None and settings.redis_catalog_ttl_seconds > 0:
            return bool(await conn.eval(
                WRITE_IF_CURRENT, 2, *snapshot_keys(key), generation,
                json.dumps(doc), settings.redis_catalog_ttl_seconds))
    except (RedisError, ValueError, OSError):
        pass
    return False


async def invalidate_snapshot(key):
    try:
        conn = client()
        if conn is not None:
            await conn.eval(INVALIDATE, 2, *snapshot_keys(key), uuid4().hex,
                            max(300, settings.redis_catalog_ttl_seconds * 2))
    except (RedisError, ValueError, OSError):
        pass


async def close_cache():
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
