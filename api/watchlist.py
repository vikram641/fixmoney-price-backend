"""Internal watchlist API; collection token is server-only, not user authentication."""
from datetime import datetime, timezone, timedelta
from secrets import compare_digest
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from api.config import settings
from api.cities import location_status
from api.catalog_engine import FRESHNESS_SECONDS
from db.mongo import database, snapshot_key

router = APIRouter(prefix="/v1/watchlist", tags=["watchlist"])

def authorize(x_collection_token: str = Header(default="")):
    if not settings.collection_token or not compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
        raise HTTPException(403, "Forbidden")

class WatchRequest(BaseModel):
    listing_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    pin: str = Field(pattern=r"^[0-9]{6}$")
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    target_price: float = Field(gt=0, le=1000000, allow_inf_nan=False)

def db_required():
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database unavailable")
    return db

def qualifies(price, target, now):
    if not price or price.get("in_stock") is not True:
        return False
    observed = price["observed_at"]
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return now - timedelta(seconds=FRESHNESS_SECONDS) <= observed <= now and 0 < price["price"] <= target

@router.put("/{owner}", dependencies=[Depends(authorize)])
async def add_watch(owner: str, request: WatchRequest):
    db = db_required()
    listing = await db.platform_listings.find_one({"_id": request.listing_id})
    if not listing:
        raise HTTPException(404, "Listing not found")
    access = await location_status(db, request.pin, request.lat, request.lon, [listing["platform"]])
    if not access["service_available"]:
        raise HTTPException(409, detail=access)
    price_key = snapshot_key(request.listing_id, request.pin, request.lat, request.lon, [])
    if not await db.latest_prices.find_one({"_id": price_key}):
        raise HTTPException(404, "Listing not collected at location")
    key = snapshot_key(owner, price_key, 0, 0, [])
    await db.watchlist.update_one({"_id": key}, {"$set": {
        **request.model_dump(), "owner": owner, "price_key": price_key,
        "platform": listing["platform"], "name": listing["name"]},
        "$setOnInsert": {"created_at": datetime.now(timezone.utc)}}, upsert=True)
    return {"watch_id": key}

@router.get("/{owner}", dependencies=[Depends(authorize)])
async def list_watches(owner: str):
    return {"items": await db_required().watchlist.find({"owner": owner}).limit(100).to_list(length=100)}

@router.delete("/{owner}/{watch_id}", dependencies=[Depends(authorize)])
async def remove_watch(owner: str, watch_id: str):
    result = await db_required().watchlist.delete_one({"owner": owner, "_id": watch_id})
    if not result.deleted_count:
        raise HTTPException(404, "Watch not found")
    return {"success": True}

@router.get("/{owner}/events", dependencies=[Depends(authorize)])
async def events(owner: str):
    return {"events": await db_required().watch_events.find({"owner": owner}).sort("created_at", -1).limit(100).to_list(length=100)}

async def evaluate_watches(db, price_keys):
    now = datetime.now(timezone.utc)
    async for watch in db.watchlist.find({"price_key": {"$in": list(price_keys)}}):
        price = await db.latest_prices.find_one({"_id": watch["price_key"]})
        if not qualifies(price, watch["target_price"], now):
            continue
        # One event per watch and qualifying price; repeated refreshes are idempotent.
        key = snapshot_key(watch["_id"], str(price["price"]), watch["target_price"], 0, [])
        await db.watch_events.update_one({"_id": key}, {"$setOnInsert": {
            "owner": watch["owner"], "watch_id": watch["_id"], "name": watch["name"],
            "price": price["price"], "target_price": watch["target_price"],
            "platform": watch["platform"], "created_at": now}}, upsert=True)
