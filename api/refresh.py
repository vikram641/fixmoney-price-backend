import asyncio
import logging
from datetime import datetime, timedelta, timezone

from api.config import settings
from api.search import execute_concurrent_search
from db.mongo import database

logger = logging.getLogger(__name__)


async def refresh_once():
    db = database()
    if db is None:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(
        seconds=max(900, settings.refresh_interval_seconds))
    limit = max(1, min(10, settings.refresh_batch_size))
    docs = await db.search_snapshots.find({
        "observed_at": {"$lte": cutoff},
        "$or": [{"refresh_attempted_at": {"$exists": False}},
                {"refresh_attempted_at": {"$lte": cutoff}}],
    }).sort("observed_at", 1).limit(limit).to_list(length=limit)
    for doc in docs:
        claimed = await db.search_snapshots.update_one(
            {"_id": doc["_id"], "$or": [
                {"refresh_attempted_at": {"$exists": False}},
                {"refresh_attempted_at": {"$lte": cutoff}}]},
            {"$set": {"refresh_attempted_at": datetime.now(timezone.utc)}})
        if not claimed.modified_count:
            continue
        try:
            result = await execute_concurrent_search(
                query=doc["query_key"], pin=doc["pin"],
                lat=doc["lat"], lon=doc["lon"],
                platforms=doc["platforms"], force_refresh=True)
            logger.info("Scheduled refresh: %s groups", result.total_groups)
        except Exception:
            logger.exception("Scheduled refresh failed")
        await asyncio.sleep(5)


async def run_refresh_cycle():
    while True:
        try:
            await refresh_once()
        except Exception:
            logger.exception("Refresh cycle failed")
        await asyncio.sleep(max(900, settings.refresh_interval_seconds))
