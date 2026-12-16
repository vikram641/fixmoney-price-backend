from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from db.mongo import database, snapshot_key
from db.cache import read_snapshot, write_snapshot

router = APIRouter(prefix="/v1/products", tags=["catalog"])


@router.get("/search")
async def catalog_search(
    query: str = Query(min_length=1, max_length=200),
    pin: str = Query(pattern=r"^[0-9]{6}$"),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    platforms: list[str] = Query(default=["blinkit", "zepto", "flipkart"]),
):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    key = snapshot_key(query, pin, lat, lon, platforms)
    doc = await read_snapshot(key)
    source = "redis" if doc is not None else "mongodb"
    if doc is None:
        try:
            doc = await db.search_snapshots.find_one({"_id": key})
        except PyMongoError:
            raise HTTPException(503, "Catalog database unavailable")
        if doc is not None:
            observed = doc["observed_at"]
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
            doc = {"response": doc["response"], "observed_at": observed.isoformat()}
            await write_snapshot(key, doc)
    if doc is None:
        return {"query": query, "pin": pin, "total_groups": 0,
                "results": [], "platform_statuses": [], "cached": False,
                "source": "mongodb", "status": "NOT_COLLECTED",
                "observed_at": None, "stale": None}
    observed = datetime.fromisoformat(doc["observed_at"])
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = max(0, (datetime.now(timezone.utc) - observed).total_seconds())
    return {**doc["response"], "query": query, "cached": True,
            "source": source, "status": "AVAILABLE",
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
    key = snapshot_key(listing_id, pin, lat, lon, [])
    try:
        rows = await db.price_history.find(
            {"location_listing_id": key}, {"_id": 0}
        ).sort("observed_at", -1).limit(limit).to_list(length=limit)
    except PyMongoError:
        raise HTTPException(503, "Catalog database unavailable")
    return {"listing_id": listing_id, "pin": pin, "history": rows}
