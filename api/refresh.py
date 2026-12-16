import asyncio
import logging
from datetime import datetime, timedelta, timezone

from api.config import settings
from api.cities import location_status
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
        access = await location_status(db, doc['pin'], doc['lat'], doc['lon'], doc['platforms'])
        if not access['service_available']:
            continue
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


async def collect_once():
    if not settings.collection_enabled:
        return
    db = database()
    if db is None:
        return
    now = datetime.now(timezone.utc)
    from pymongo import ReturnDocument
    job = await db.collection_queue.find_one_and_update(
        {"status": {"$in": ["PENDING", "RUNNING"]}, "next_attempt": {"$lte": now},
         "attempts": {"$lt": 3}},
        {"$set": {"status": "RUNNING", "next_attempt": now + timedelta(minutes=30)},
         "$inc": {"attempts": 1}},
        sort=[("next_attempt", 1)], return_document=ReturnDocument.AFTER)
    if not job:
        return
    access = await location_status(db, job['pin'], job['lat'], job['lon'], job['platforms'])
    if not access['service_available']:
        await db.collection_queue.update_one({'_id': job['_id']}, {'$set': {'status': 'PENDING'}, '$inc': {'attempts': -1}})
        return
    try:
        await execute_concurrent_search(query=job["query_key"], pin=job["pin"],
            lat=job["lat"], lon=job["lon"], platforms=job["platforms"], force_refresh=True)
        saved = await db.search_snapshots.find_one({"_id": job["_id"], "observed_at": {"$gte": now}})
        status = "DONE" if saved else ("FAILED" if job["attempts"] >= 3 else "PENDING")
    except Exception:
        logger.exception("Collection failed")
        status = "FAILED" if job["attempts"] >= 3 else "PENDING"
    await db.collection_queue.update_one({"_id": job["_id"]}, {"$set": {"status": status}})


async def run_refresh_cycle():
    last_refresh = float("-inf")
    while True:
        try:
            await collect_once()
            if asyncio.get_running_loop().time() - last_refresh >= max(900, settings.refresh_interval_seconds):
                await refresh_once()
                last_refresh = asyncio.get_running_loop().time()
        except Exception:
            logger.exception("Refresh cycle failed")
        await asyncio.sleep(30 if settings.collection_enabled else max(900, settings.refresh_interval_seconds))
