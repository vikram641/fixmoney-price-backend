import hashlib
import logging
import re
from redis.exceptions import RedisError
from starlette.responses import JSONResponse
from db.cache import client
from api.config import settings

logger = logging.getLogger(__name__)
SCRIPT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], 60) end
return {n, redis.call('TTL', KEYS[1])}
"""

def policy(method, path):
    path = path.rstrip("/")
    if path.startswith("/v1/admin/"):
        return "admin", 30, True
    if method == "GET" and path == "/v1/cities":
        return "cities", 60, False
    if method == "POST" and path == "/v1/products/prices/batch":
        return "batch_prices", 30, True
    if method == "POST" and path == "/search":
        return "direct", 3, True
    if method == "POST" and path == "/v1/products/collection":
        return "collection", 5, True
    if path.startswith("/v1/watchlist/"):
        return "watchlist", 60 if method == "GET" else 15, True
    if path.startswith("/v1/savings/"):
        return "savings", 30, True
    if method == "GET":
        if path == "/v1/products/by-platform" or re.fullmatch(r"/v1/products/detail/[^/]+", path):
            return "platform_browse", 60, False
        if path == "/v1/products/search":
            return "search", 60, False
        if path == "/v1/products/autocomplete":
            return "autocomplete", 120, False
        if re.fullmatch(r"/v1/products/collection/[^/]+", path):
            return "status", 60, False
        if re.fullmatch(r"/v1/products/[^/]+/history", path):
            return "history", 60, False
    return None

async def rate_limit(request, call_next):
    rule = policy(request.method, request.url.path)
    if rule is None:
        return await call_next(request)
    bucket, limit, strict = rule
    # Authenticated search can enqueue expensive collection work.
    if bucket == "search" and request.headers.get("x-collection-token"):
        bucket, limit, strict = "collection", 5, True
    identity = request.client.host if request.client else "unknown"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    try:
        conn = client()
        if conn is None:
            raise RedisError("Rate limit store not configured")
        count, ttl = await conn.eval(SCRIPT, 1, f"fixmoney:ratelimit:v1:{bucket}:{digest}")
    except (RedisError, OSError, ValueError):
        logger.warning("Rate limit store unavailable for %s", bucket)
        if strict or settings.production_mode:
            return JSONResponse({"detail": "Rate limit service unavailable"}, status_code=503)
        return await call_next(request)
    if count > limit:
        return JSONResponse({"detail": "Too many requests"}, status_code=429,
                            headers={"Retry-After": str(max(1, ttl))})
    response = await call_next(request)
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(max(0, limit-count))
    return response
