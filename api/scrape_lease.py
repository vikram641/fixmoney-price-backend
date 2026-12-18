import asyncio
import logging
from uuid import uuid4
from redis.exceptions import RedisError
from db.cache import client
from api.config import settings

logger = logging.getLogger(__name__)
LEASE_SECONDS = 180
HEARTBEAT_SECONDS = 45
RENEW = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('EXPIRE', KEYS[1], ARGV[2])
"""
RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""


class ScrapeLeaseUnavailable(RuntimeError):
    pass


async def run_with_scrape_lease(identity, operation):
    conn = client()
    if conn is None:
        if settings.production_mode:
            raise ScrapeLeaseUnavailable("Scraping coordination unavailable")
        return await operation()
    key = "fixmoney:scrape:lease:v1:" + identity
    owner = uuid4().hex
    try:
        acquired = await conn.set(key, owner, nx=True, ex=LEASE_SECONDS)
    except (RedisError, OSError, ValueError) as exc:
        raise ScrapeLeaseUnavailable("Scraping coordination unavailable") from exc
    if not acquired:
        raise ScrapeLeaseUnavailable("Search already running")

    async def heartbeat():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                renewed = await conn.eval(RENEW, 1, key, owner, LEASE_SECONDS)
            except (RedisError, OSError, ValueError) as exc:
                raise ScrapeLeaseUnavailable("Scraping lease renewal unavailable") from exc
            if not renewed:
                raise ScrapeLeaseUnavailable("Scraping lease lost")

    work = asyncio.create_task(operation())
    pulse = asyncio.create_task(heartbeat())
    try:
        done, _ = await asyncio.wait({work, pulse}, return_when=asyncio.FIRST_COMPLETED)
        if pulse in done:
            await pulse
        return await work
    finally:
        for task in (work, pulse):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, pulse, return_exceptions=True)
        try:
            await conn.eval(RELEASE, 1, key, owner)
        except (RedisError, OSError, ValueError):
            logger.warning("Scraping lease release unavailable")
