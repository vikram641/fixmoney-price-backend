import asyncio
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query, Request
from pymongo.errors import PyMongoError
from db.mongo import database, snapshot_key
from db.cache import read_snapshot, write_snapshot, snapshot_generation
from api.catalog_engine import search_listings, FRESHNESS_SECONDS
from api.config import settings
from api.cities import location_status
from fastapi import Header
from api.models import SearchRequest
from secrets import compare_digest
from datetime import timedelta
from api.popularity import record_search, normalize_query
from api.demand import admit_demand, RELEASE_LOCK
from db.cache import client
from uuid import uuid4
from redis.exceptions import RedisError

router = APIRouter(prefix="/v1/products", tags=["catalog"])

# Bound open cache-miss requests per API process; cached searches bypass this gate.
_wait_slots = asyncio.Semaphore(32)


async def wait_for_collection(db, key, request, deadline):
    """Wait for the shared durable job without starting another scraper."""
    async with asyncio.timeout_at(deadline):
        async with _wait_slots:
            while True:
                if await request.is_disconnected():
                    return None, "COLLECTION_CANCELLED"
                snapshot = await db.search_snapshots.find_one({"_id": key})
                if snapshot is not None:
                    observed = snapshot["observed_at"]
                    if observed.tzinfo is None:
                        observed = observed.replace(tzinfo=timezone.utc)
                    return {"response": snapshot["response"], "observed_at": observed.isoformat(),
                            "complete": snapshot.get("complete", True)}, None
                job = await db.collection_queue.find_one({"_id": key}, {"status": 1})
                if not job or job["status"] not in {"PENDING", "RUNNING"}:
                    return None, "COLLECTION_FAILED"
                await asyncio.sleep(2)



@router.get("/search")
async def catalog_search(
    request: Request,
    query: str = Query(min_length=1, max_length=200),
    pin: str = Query(pattern=r"^[0-9]{6}$"),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    platforms: list[str] = Query(default=["blinkit", "zepto", "flipkart"]),
    x_collection_token: str = Header(default=""),
):
    deadline = asyncio.get_running_loop().time() + 30
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    access = await location_status(db, pin, lat, lon, platforms)
    if not access['service_available']:
        return {**access, 'query': query, 'pin': pin, 'total_groups': 0, 'results': []}
    if not x_collection_token:
        await record_search(db, query, pin, lat, lon)
    legacy_key = snapshot_key(query, pin, lat, lon, platforms)
    key = snapshot_key(normalize_query(query), pin, lat, lon, platforms)
    doc = await read_snapshot(key)
    source = "redis" if doc is not None else "mongodb"
    if doc is None:
        generation = await snapshot_generation(key)
        try:
            doc = await db.search_snapshots.find_one({"_id": key})
            if doc is None and legacy_key != key:
                generation = await snapshot_generation(legacy_key)
                doc = await db.search_snapshots.find_one({"_id": legacy_key})
                if doc is not None:
                    key = legacy_key
        except PyMongoError:
            raise HTTPException(503, "Catalog database unavailable")
        if doc is not None:
            observed = doc["observed_at"]
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
            doc = {"response": doc["response"], "observed_at": observed.isoformat(),
                   "complete": doc.get("complete", True)}
            await write_snapshot(key, doc, generation)
    if doc is None:
        try:
            groups, observed = await search_listings(db, query, pin, lat, lon, platforms)
        except PyMongoError:
            raise HTTPException(503, "Catalog database unavailable")
        if groups:
            age = max(0, (datetime.now(timezone.utc) - observed).total_seconds())
            return {"query": query, "pin": pin, "total_groups": len(groups),
                    "results": groups, "platform_statuses": [], "cached": False,
                    "source": "mongodb_catalog", "status": "AVAILABLE",
                    "observed_at": observed.isoformat(), "age_seconds": int(age),
                    "stale": age > FRESHNESS_SECONDS}
        if settings.collection_enabled and settings.collection_token and compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
            job = await request_collection(SearchRequest(query=query, pin=pin, lat=lat, lon=lon, platforms=platforms), x_collection_token)
            return {"query": query, "pin": pin, "total_groups": 0, "results": [], **job}
        if not x_collection_token:
            await admit_demand(db, query, pin, lat, lon, platforms,
                               identity=request.client.host if request.client else None)
        job = await db.collection_queue.find_one({"_id": key}, {"status": 1})
        status = "NOT_COLLECTED"
        if job and job["status"] in {"PENDING", "RUNNING"}:
            config = await db.system_configs.find_one({"_id": "public_demand"}) or {}
            if (settings.collection_enabled and settings.refresh_enabled
                    and config.get("enabled") is True and config.get("on_demand") is True
                    and not x_collection_token):
                try:
                    doc, status = await wait_for_collection(db, key, request, deadline)
                except TimeoutError:
                    status = "COLLECTION_TIMEOUT"
                except PyMongoError:
                    raise HTTPException(503, "Catalog database unavailable")
                source = "mongodb"
            else:
                status = "QUEUED" if job["status"] == "PENDING" else "COLLECTING"
        elif job and job["status"] in {"FAILED", "PARTIAL_DONE", "DONE"}:
            status = "COLLECTION_FAILED"
        if doc is None:
            return {"query": query, "pin": pin, "total_groups": 0,
                    "results": [], "platform_statuses": [], "cached": False,
                    "source": "mongodb", "status": status,
                    "observed_at": None, "stale": None,
                    "message": "Prices for this product are currently unavailable. Please try again later."}
    observed = datetime.fromisoformat(doc["observed_at"])
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = max(0, (datetime.now(timezone.utc) - observed).total_seconds())
    if age > FRESHNESS_SECONDS:
        refresh_job = None
        if settings.collection_enabled and settings.collection_token and compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
            refresh_job = await request_collection(SearchRequest(query=query, pin=pin, lat=lat, lon=lon, platforms=platforms), x_collection_token)
        return {**doc["response"], "query": query, "cached": True,
                "source": source, "status": "STALE_AVAILABLE",
                "observed_at": observed.isoformat(), "age_seconds": int(age),
                "stale": True, "comparison_available": False, "refresh_job": refresh_job}
    statuses = doc["response"].get("platform_statuses", [])
    complete = doc.get("complete", all(s["status"] in {"SUCCESS", "DISABLED"} for s in statuses))
    return {**doc["response"], "query": query, "cached": True,
            "source": source, "status": "AVAILABLE" if complete else "PARTIAL_AVAILABLE",
            "complete": complete, "comparison_available": True,
            "failed_platforms": [s["platform"] for s in statuses if s["status"] not in {"SUCCESS", "DISABLED"}],
            "observed_at": observed.isoformat(), "age_seconds": int(age),
            "stale": age > 900}


@router.get("/{listing_id}/history")
async def listing_history(
    listing_id: str,
    pin: str = Query(pattern=r"^[0-9]{6}$"),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    limit: int = Query(default=100, ge=1, le=500),
):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    access = await location_status(db, pin, lat, lon)
    if not access['service_available']:
        return {**access, 'history': []}
    key = snapshot_key(listing_id, pin, lat, lon, [])
    try:
        rows = await db.price_history.find(
            {"location_listing_id": key}, {"_id": 0}
        ).sort("observed_at", -1).limit(limit).to_list(length=limit)
    except PyMongoError:
        raise HTTPException(503, "Catalog database unavailable")
    for row in rows:
        observed = row["observed_at"]
        row["observed_at"] = (observed.replace(tzinfo=timezone.utc)
                              if observed.tzinfo is None else observed).isoformat()
    return {"listing_id": listing_id, "pin": pin, "history": rows}


@router.get("/autocomplete")
async def autocomplete(query: str = Query(min_length=1, max_length=100),
                       pin: str = Query(pattern=r"^[0-9]{6}$"),
                       lat: float = Query(ge=-90, le=90),
                       lon: float = Query(ge=-180, le=180)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    access = await location_status(db, pin, lat, lon)
    if not access['service_available']:
        return {**access, 'suggestions': []}
    # Suggestions come from previously collected searches at this location.
    import re
    rows = await db.search_snapshots.find(
        {"pin": pin, "lat": lat, "lon": lon,
         "query_key": {"$regex": "^" + re.escape(query.strip().casefold())}},
        {"query_key": 1}).limit(30).to_list(length=30)
    return {"suggestions": sorted({r["query_key"] for r in rows})[:10]}


@router.post("/collection", status_code=202)
async def request_collection(request: SearchRequest, x_collection_token: str = Header(default="")):
    if not settings.collection_enabled or not settings.collection_token:
        raise HTTPException(503, "Collection disabled")
    if not compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
        raise HTTPException(403, "Forbidden")
    query = normalize_query(request.query)
    platforms = sorted(set(request.platforms or ["blinkit", "zepto", "flipkart"]))
    if (not query or len(query) > 100 or not request.pin.isdigit()
            or len(request.pin) != 6 or request.lat is None or request.lon is None
            or not set(platforms) <= {"blinkit", "zepto", "flipkart", "instamart"}):
        raise HTTPException(422, "Invalid collection request")
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    access = await location_status(db, request.pin, request.lat, request.lon, platforms)
    if not access['service_available']:
        raise HTTPException(409, detail=access)
    key = snapshot_key(query, request.pin, request.lat, request.lon, platforms)
    now = datetime.now(timezone.utc)
    conn = client()
    if conn is None:
        raise HTTPException(503, "Collection admission unavailable")
    owner = uuid4().hex
    lock_key = "fixmoney:demand:admission-lock:v1"
    try:
        locked = await conn.set(lock_key, owner, nx=True, ex=120)
    except (RedisError, OSError, ValueError):
        raise HTTPException(503, "Collection admission unavailable")
    if not locked:
        raise HTTPException(429, "Collection admission busy", headers={"Retry-After": "2"})
    try:
        existing = await db.collection_queue.find_one({"_id": key})
        if not existing:
            if await db.collection_queue.count_documents({"status": {"$in": ["PENDING", "RUNNING"]}}) >= 100:
                raise HTTPException(429, "Collection queue full")
        await db.collection_queue.update_one({"_id": key}, {"$setOnInsert": {
            "query_key": query, "pin": request.pin, "lat": request.lat, "lon": request.lon,
            "platforms": platforms, "next_attempt": now, "status": "PENDING",
            "attempts": 0, "created_at": now}, "$max": {"priority": 100}}, upsert=True)
        # Requeue terminal jobs only when their snapshot is stale or missing.
        fresh = await db.search_snapshots.find_one({"_id": key,
            "observed_at": {"$gte": now - timedelta(seconds=FRESHNESS_SECONDS)}})
        if existing and not fresh and existing["status"] in {"DONE", "PARTIAL_DONE", "FAILED"}:
            if await db.collection_queue.count_documents({"status": {"$in": ["PENDING", "RUNNING"]}}) < 100:
                cutoff = now
                if existing["status"] in {"FAILED", "PARTIAL_DONE"}:
                    policy = await db.system_configs.find_one({"_id": "collection_policy"}) or {}
                    minutes = max(15, min(1440, int(policy.get("recovery_minutes", 30))))
                    cutoff -= timedelta(minutes=minutes)
                await db.collection_queue.update_one({"_id": key, "status": existing["status"],
                    "next_attempt": {"$lte": cutoff}}, {"$set": {"status": "PENDING",
                    "attempts": 0, "recovery_count": 0, "next_attempt": now}})
        job = await db.collection_queue.find_one({"_id": key})
        return {"job_id": key, "status": {"PENDING": "QUEUED", "RUNNING": "COLLECTING", "DONE": "DONE", "FAILED": "COLLECTION_FAILED"}.get(job["status"], job["status"])}
    finally:
        try:
            await conn.eval(RELEASE_LOCK, 1, lock_key, owner)
        except (RedisError, OSError, ValueError):
            pass


@router.get("/collection/{job_id}")
async def collection_status(job_id: str, x_collection_token: str = Header(default="")):
    if not settings.collection_token or not compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
        raise HTTPException(403, "Forbidden")
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    job = await db.collection_queue.find_one({"_id": job_id})
    if not job:
        raise HTTPException(404, "Job not found")
    access = await location_status(db, job["pin"], job["lat"], job["lon"], job["platforms"])
    if not access["service_available"]:
        return {"job_id": job_id, **access}
    return {"job_id": job_id, "status": {"PENDING": "QUEUED", "RUNNING": "COLLECTING",
            "DONE": "DONE", "FAILED": "COLLECTION_FAILED"}.get(job["status"], job["status"]),
            "attempts": job["attempts"]}
