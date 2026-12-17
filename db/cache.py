import json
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


async def read_snapshot(key):
    try:
        conn = client()
        if conn is not None:
            value = await conn.get("fixmoney:catalog:v1:" + key)
            if value:
                return json.loads(value)
    except (RedisError, ValueError, OSError):
        pass
    return None


async def write_snapshot(key, doc):
    try:
        conn = client()
        if conn is not None and settings.redis_catalog_ttl_seconds > 0:
            await conn.set("fixmoney:catalog:v1:" + key,
                           json.dumps(doc), ex=settings.redis_catalog_ttl_seconds)
    except (RedisError, ValueError, OSError):
        pass


async def invalidate_snapshot(key):
    try:
        conn = client()
        if conn is not None:
            await conn.delete("fixmoney:catalog:v1:" + key)
    except (RedisError, ValueError, OSError):
        pass


async def close_cache():
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
