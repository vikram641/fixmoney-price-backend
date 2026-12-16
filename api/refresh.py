import asyncio
import logging
from datetime import datetime, timedelta, timezone

from api.config import settings
from api.cities import location_status
from api.search import execute_concurrent_search
from db.mongo import database
from api.load_control import worker_config, can_collect, retry_delay
from api.discovery import discover_once

logger = logging.getLogger(__name__)


async def refresh_once(config=None):
    db = database()
    if db is None:
        return
    config = config or await worker_config(db, settings.refresh_interval_seconds, settings.refresh_batch_size)
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=config.refresh_interval_seconds)
    limit = config.refresh_batch_size
    docs = await db.search_snapshots.find({
        "observed_at": {"$lte": cutoff},
        "$or": [{"refresh_attempted_at": {"$exists": False}},
                {"refresh_attempted_at": {"$lte": cutoff}}],
    }).sort("observed_at", 1).limit(limit).to_list(length=limit)
    logger.info("Refresh cycle: %s eligible snapshots", len(docs))
    for doc in docs:
        if not await can_collect(config):
            break
        if settings.collection_enabled and await db.collection_queue.find_one({'status': 'PENDING', 'next_attempt': {'$lte': datetime.now(timezone.utc)}}):
            break
        access = await location_status(db, doc['pin'], doc['lat'], doc['lon'], doc['platforms'])
        if not access['service_available']:
            logger.info('Refresh skipped: %s %s', doc['query_key'], access['status'])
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
            logger.info("Scheduled refresh: %s groups; platforms=%s", result.total_groups, [s.model_dump() for s in result.platform_statuses])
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
    await db.collection_queue.update_many({"status": "RUNNING", "attempts": {"$gte": 3}, "next_attempt": {"$lte": now}}, {"$set": {"status": "FAILED"}})
    await db.collection_queue.update_one({"status": {"$in": ["FAILED", "PARTIAL_DONE"]}, "recovery_count": {"$ne": 1}, "next_attempt": {"$lte": now - timedelta(minutes=30)}}, {"$set": {"status": "PENDING", "attempts": 0, "next_attempt": now, "recovery_count": 1}})
    from pymongo import ReturnDocument
    job = await db.collection_queue.find_one_and_update(
        {"status": {"$in": ["PENDING", "RUNNING"]}, "next_attempt": {"$lte": now},
         "attempts": {"$lt": 3}},
        {"$set": {"status": "RUNNING", "next_attempt": now + timedelta(minutes=30)},
         "$inc": {"attempts": 1}},
        sort=[("priority", -1), ("next_attempt", 1)], return_document=ReturnDocument.AFTER)
    if not job:
        return
    logger.info("Collection started: %s attempt %s", job["_id"], job["attempts"])
    access = await location_status(db, job['pin'], job['lat'], job['lon'], job['platforms'])
    if not access['service_available']:
        await db.collection_queue.update_one({'_id': job['_id']}, {'$set': {'status': 'PENDING'}, '$inc': {'attempts': -1}})
        return
    try:
        await execute_concurrent_search(query=job["query_key"], pin=job["pin"],
            lat=job["lat"], lon=job["lon"], platforms=job["platforms"], force_refresh=True, retry_partial=True)
        saved = await db.search_snapshots.find_one({"_id": job["_id"], "updated_at": {"$gte": now}})
        status = ("DONE" if saved.get("complete") else "PARTIAL_DONE") if saved else ("FAILED" if job["attempts"] >= 3 else "PENDING")
    except Exception:
        logger.exception("Collection failed")
        status = "FAILED" if job["attempts"] >= 3 else "PENDING"
    await db.collection_queue.update_one({"_id": job["_id"]}, {"$set": {"status": status, "next_attempt": datetime.now(timezone.utc) + timedelta(seconds=retry_delay(job["attempts"]))}})
    logger.info("Collection finished: %s %s", job["_id"], status)


async def run_refresh_cycle():
    last_refresh = float("-inf")
    while True:
        delay = 30
        try:
            db = database()
            if db is not None:
                config = await worker_config(db, settings.refresh_interval_seconds, settings.refresh_batch_size)
                delay = config.poll_seconds
                if await can_collect(config):
                    await collect_once()
                    if asyncio.get_running_loop().time() - last_refresh >= config.refresh_interval_seconds:
                        await refresh_once(config)
                        last_refresh = asyncio.get_running_loop().time()
                    if settings.collection_enabled and await can_collect(config):
                        await discover_once(db)
        except Exception:
            logger.exception("Refresh cycle failed")
        await asyncio.sleep(delay)
