import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from pymongo.errors import DuplicateKeyError
from db.mongo import database, collection_claim
from api.config import settings
from api.scrape_lease import ScrapeLeaseUnavailable

logger = logging.getLogger(__name__)
LEASE_SECONDS = 180
HEARTBEAT_SECONDS = 45


async def run_direct_owned(identity, operation):
    db = database()
    if db is None:
        if settings.production_mode:
            raise ScrapeLeaseUnavailable("Direct search ownership unavailable")
        return await operation()
    stamp = datetime.now(timezone.utc)
    owner = {"_id": identity, "claim_token": uuid4().hex}
    try:
        await db.direct_search_leases.update_one(
            {"_id": identity, "$or": [
                {"lease_until": {"$lte": stamp}},
                {"lease_until": {"$exists": False}}]},
            {"$set": {"claim_token": owner["claim_token"],
                      "lease_until": stamp + timedelta(seconds=LEASE_SECONDS)}},
            upsert=True)
    except DuplicateKeyError as exc:
        raise ScrapeLeaseUnavailable("Direct search already owned") from exc

    async def renew():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            stamp = datetime.now(timezone.utc)
            result = await db.direct_search_leases.update_one(
                {**owner, "lease_until": {"$gt": stamp}},
                {"$set": {"lease_until": stamp + timedelta(seconds=LEASE_SECONDS)}})
            if not result.matched_count:
                raise ScrapeLeaseUnavailable("Direct search ownership lost")

    async def owned():
        token = collection_claim.set({**owner, "direct_search": True})
        try:
            return await operation()
        finally:
            collection_claim.reset(token)

    work = asyncio.create_task(owned())
    pulse = asyncio.create_task(renew())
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
            await db.direct_search_leases.delete_one(owner)
        except Exception:
            logger.exception("Direct search lease release failed")
