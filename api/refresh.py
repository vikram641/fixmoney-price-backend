import asyncio
import logging
from uuid import uuid4
from db.cache import client
from api.demand import RELEASE_LOCK
from redis.exceptions import RedisError
from datetime import datetime, timedelta, timezone

from api.config import settings
from api.cities import location_status
from api.search import execute_concurrent_search
from db.mongo import database, collection_claim
from api.load_control import worker_config, can_collect, retry_delay
from api.discovery import discover_once
from api.catalog_engine import FRESHNESS_SECONDS
from api.platform_health import rate_limit_active
from api.refresh_policy import RefreshPolicy, eligible_snapshots

logger = logging.getLogger(__name__)


async def refresh_once(config=None):
    db = database()
    if db is None:
        return
    config = config or await worker_config(db, settings.refresh_interval_seconds, settings.refresh_batch_size)
    now = datetime.now(timezone.utc)
    policy = RefreshPolicy.model_validate(await db.system_configs.find_one({"_id": "refresh_policy"}) or {})
    limit = config.refresh_batch_size
    docs = await eligible_snapshots(db, policy, now, limit * 5)
    completed = 0
    logger.info("Refresh cycle: %s eligible snapshots", len(docs))
    for doc in docs:
        if completed >= limit:
            break
        cutoff = now - timedelta(seconds=doc['interval'])
        if not await can_collect(config):
            break
        if settings.collection_enabled and await db.collection_queue.find_one({'status': 'PENDING', 'priority': {'$gte': 100}, 'next_attempt': {'$lte': datetime.now(timezone.utc)}}):
            break
        access = await location_status(db, doc['pin'], doc['lat'], doc['lon'], doc['platforms'])
        if not access['service_available']:
            await db.search_snapshots.update_one({'_id': doc['_id']}, {'$set': {'refresh_deferred_until': now + timedelta(minutes=30)}})
            logger.info('Refresh skipped: %s %s', doc['query_key'], access['status'])
            continue
        if any([await rate_limit_active(p) for p in doc['platforms']]):
            await db.search_snapshots.update_one({'_id': doc['_id']}, {'$set': {'refresh_deferred_until': now + timedelta(minutes=5)}})
            continue
        stamp = datetime.now(timezone.utc)
        owner = {"_id": doc["_id"], "refresh_claim_token": uuid4().hex}
        claimed = await db.search_snapshots.update_one(
            {"_id": doc["_id"], "observed_at": {"$lte": cutoff}, "$and": [
                {"$or": [{"refresh_attempted_at": {"$exists": False}},
                         {"refresh_attempted_at": {"$lte": cutoff}}]},
                {"$or": [{"refresh_lease_until": {"$exists": False}},
                         {"refresh_lease_until": {"$lte": stamp}}]},
                {"$or": [{"refresh_deferred_until": {"$exists": False}},
                         {"refresh_deferred_until": {"$lte": stamp}}]}]},
            {"$set": {"refresh_attempted_at": stamp,
                      "refresh_claim_token": owner["refresh_claim_token"],
                      "refresh_lease_until": stamp + timedelta(minutes=30)},
             "$unset": {"refresh_deferred_until": ""}})
        if not claimed.modified_count:
            continue
        completed += 1

        async def renew_refresh():
            while True:
                await asyncio.sleep(60)
                stamp = datetime.now(timezone.utc)
                renewed = await db.search_snapshots.update_one(
                    {**owner, "refresh_lease_until": {"$gt": stamp}},
                    {"$set": {"refresh_lease_until": stamp + timedelta(minutes=30)}})
                if not renewed.matched_count:
                    raise RuntimeError("Scheduled refresh lease lost")

        async def refresh_owned():
            token = collection_claim.set({**owner, "scheduled_refresh": True})
            try:
                return await execute_concurrent_search(
                    query=doc["query_key"], pin=doc["pin"],
                    lat=doc["lat"], lon=doc["lon"],
                    platforms=doc["platforms"], force_refresh=True, retry_partial=True)
            finally:
                collection_claim.reset(token)

        work = asyncio.create_task(refresh_owned())
        heartbeat = asyncio.create_task(renew_refresh())
        failed = False
        partial = False
        try:
            done, _ = await asyncio.wait({work, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat
            result = await work
            statuses = {s.platform: s.status for s in result.platform_statuses}
            partial = any(statuses.get(p) not in {"SUCCESS", "DISABLED"} for p in doc["platforms"])
            logger.info("PRICE_SYNC query=%s pin=%s groups=%s partial=%s platforms=%s", doc["query_key"], doc["pin"], result.total_groups, partial, statuses)
        except Exception:
            failed = True
            logger.exception("Scheduled refresh failed")
        finally:
            for task in (work, heartbeat):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, heartbeat, return_exceptions=True)
            update = {"$unset": {"refresh_claim_token": "", "refresh_lease_until": ""}}
            if failed or partial:
                update["$set"] = {"refresh_deferred_until": datetime.now(timezone.utc) + timedelta(minutes=15)}
            await db.search_snapshots.update_one(
                {**owner, "refresh_lease_until": {"$gt": datetime.now(timezone.utc)}}, update)
        await asyncio.sleep(5)


async def collect_once():
    if not settings.collection_enabled:
        return
    db = database()
    if db is None:
        return
    now = datetime.now(timezone.utc)
    policy = await db.system_configs.find_one({"_id": "collection_policy"}) or {}
    max_attempts = max(1, min(10, int(policy.get("max_attempts", 3))))
    max_recoveries = max(0, min(3, int(policy.get("max_recoveries", 1))))
    recovery_minutes = max(15, min(1440, int(policy.get("recovery_minutes", 30))))
    await db.collection_queue.update_many({"status": "RUNNING", "attempts": {"$gte": max_attempts}, "next_attempt": {"$lte": now}}, {"$set": {"status": "FAILED", "next_attempt": now}})
    if max_recoveries:
        conn = client()
        owner = uuid4().hex
        lock_key = "fixmoney:demand:admission-lock:v1"
        locked = False
        try:
            if conn is not None:
                locked = bool(await conn.set(lock_key, owner, nx=True, ex=120))
            if locked and await db.collection_queue.count_documents(
                {"status": {"$in": ["PENDING", "RUNNING"]}}
            ) < 100:
                await db.collection_queue.update_one({"status": {"$in": ["FAILED", "PARTIAL_DONE"]}, "$or": [{"recovery_count": {"$exists": False}}, {"recovery_count": {"$lt": max_recoveries}}], "next_attempt": {"$lte": now - timedelta(minutes=recovery_minutes)}}, {"$set": {"status": "PENDING", "attempts": 0, "next_attempt": now}, "$inc": {"recovery_count": 1}})
        except (RedisError, OSError, ValueError):
            logger.warning("Collection recovery admission unavailable")
        finally:
            if locked:
                try:
                    await conn.eval(RELEASE_LOCK, 1, lock_key, owner)
                except (RedisError, OSError, ValueError):
                    logger.warning("Recovery lease release unavailable")
    from pymongo import ReturnDocument
    claim_token = uuid4().hex
    job = await db.collection_queue.find_one_and_update(
        {"status": {"$in": ["PENDING", "RUNNING"]}, "next_attempt": {"$lte": now},
         "attempts": {"$lt": max_attempts}},
        {"$set": {"status": "RUNNING", "claim_token": claim_token, "next_attempt": now + timedelta(minutes=30)},
         "$inc": {"attempts": 1}},
        sort=[("priority", -1), ("next_attempt", 1)], return_document=ReturnDocument.AFTER)
    if not job:
        return
    logger.info("Collection started: %s attempt %s", job["_id"], job["attempts"])
    claim = {"_id": job["_id"], "status": "RUNNING",
             "attempts": job["attempts"], "claim_token": claim_token}
    access = await location_status(db, job['pin'], job['lat'], job['lon'], job['platforms'])
    if not access['service_available']:
        await db.collection_queue.update_one(claim, {'$set': {'status': 'PENDING'}, '$inc': {'attempts': -1}})
        return
    if any([await rate_limit_active(p) for p in job["platforms"]]):
        await db.collection_queue.update_one(claim, {"$set": {
            "status": "PENDING", "next_attempt": now + timedelta(minutes=5)},
            "$inc": {"attempts": -1}})
        return
    async def renew_claim():
        while True:
            await asyncio.sleep(60)
            stamp = datetime.now(timezone.utc)
            result = await db.collection_queue.update_one(
                {**claim, "next_attempt": {"$gt": stamp}},
                {"$set": {"next_attempt": stamp + timedelta(minutes=30)}})
            if not result.matched_count:
                raise RuntimeError("Collection lease lost")

    async def collect_owned():
        token = collection_claim.set(claim)
        try:
            await execute_concurrent_search(query=job["query_key"], pin=job["pin"],
                lat=job["lat"], lon=job["lon"], platforms=job["platforms"], force_refresh=True, retry_partial=True)
        finally:
            collection_claim.reset(token)
    work = asyncio.create_task(collect_owned())
    heartbeat = asyncio.create_task(renew_claim())
    try:
        done, _ = await asyncio.wait({work, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            await heartbeat
        await work
        saved = await db.search_snapshots.find_one({"_id": job["_id"], "updated_at": {"$gte": now}})
        status = ("DONE" if saved.get("complete") else "PARTIAL_DONE") if saved else ("FAILED" if job["attempts"] >= max_attempts else "PENDING")
    except Exception:
        logger.exception("Collection failed")
        status = "FAILED" if job["attempts"] >= max_attempts else "PENDING"
    finally:
        for task in (work, heartbeat):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, heartbeat, return_exceptions=True)
    # Terminal recovery cooldown is measured from completion, not the claim time.
    delay = retry_delay(job["attempts"])
    if status in {"FAILED", "PARTIAL_DONE"}:
        delay = 0  # recovery_minutes is applied by the recovery selector
    finished = await db.collection_queue.update_one({**claim, "next_attempt": {"$gt": datetime.now(timezone.utc)}},
        {"$set": {"status": status, "next_attempt": datetime.now(timezone.utc) + timedelta(seconds=delay)}})
    if finished.modified_count:
        logger.info("Collection finished: %s %s", job["_id"], status)
    else:
        logger.warning("Collection claim lost: %s", job["_id"])


async def run_refresh_cycle():
    last_refresh = float("-inf")
    while True:
        delay = 30
        try:
            db = database()
            if db is not None:
                config = await worker_config(db, settings.refresh_interval_seconds, settings.refresh_batch_size)
                delay = config.poll_seconds
                demand = await db.system_configs.find_one({'_id': 'public_demand'}) or {}
                if settings.collection_enabled and demand.get('enabled') is True and demand.get('on_demand') is True:
                    delay = min(delay, 2)
                if await can_collect(config):
                    await collect_once()
                    if settings.collection_enabled and await db.collection_queue.find_one({'status': 'PENDING', 'priority': {'$gte': 100}, 'next_attempt': {'$lte': datetime.now(timezone.utc)}}):
                        await asyncio.sleep(0)
                        continue
                    if asyncio.get_running_loop().time() - last_refresh >= min(config.refresh_interval_seconds, 300):
                        await refresh_once(config)
                        last_refresh = asyncio.get_running_loop().time()
                    if settings.collection_enabled and await can_collect(config):
                        await discover_once(db)
        except Exception:
            logger.exception("Refresh cycle failed")
        await asyncio.sleep(delay)
