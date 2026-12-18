from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Annotated
from api.cities import location_status
from api.catalog_engine import FRESHNESS_SECONDS
from db.mongo import database, snapshot_key

router = APIRouter(prefix="/v1/products", tags=["prices"])
ListingId = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

class BatchRequest(BaseModel):
    pin: str = Field(pattern=r"^[0-9]{6}$")
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(ge=-180, le=180, allow_inf_nan=False)
    listing_ids: list[ListingId] = Field(min_length=1, max_length=50)

def price_status(row, now):
    if not row:
        return "NOT_COLLECTED"
    observed = row["observed_at"]
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = (now - observed).total_seconds()
    if age < 0 or age > FRESHNESS_SECONDS:
        return "STALE"
    return "AVAILABLE" if row.get("in_stock") is True else "UNAVAILABLE"

@router.post("/prices/batch")
async def batch_prices(body: BatchRequest):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, body.pin, body.lat, body.lon)
    if not access["service_available"]:
        return {**access, "results": []}
    ids = list(dict.fromkeys(body.listing_ids))
    keys = [snapshot_key(i, body.pin, body.lat, body.lon, []) for i in ids]
    prices = {r["_id"]: r async for r in db.latest_prices.find({"_id": {"$in": keys}})}
    listings = {r["_id"]: r async for r in db.platform_listings.find({"_id": {"$in": ids}})}
    now = datetime.now(timezone.utc)
    results = []
    for i, key in zip(ids, keys):
        listing = listings.get(i)
        row = prices.get(key)
        if listing and listing["platform"] not in access["available_platforms"]:
            results.append({"listing_id": i, "status": "PLATFORM_DISABLED"})
            continue
        if not listing:
            row = None
        result = {"listing_id": i, "status": price_status(row, now)}
        if row:
            result.update({k: row.get(k) for k in ("price", "mrp", "in_stock", "eta", "observed_at")})
            observed = row["observed_at"]
            result["observed_at"] = (observed.replace(tzinfo=timezone.utc)
                                     if observed.tzinfo is None else observed).isoformat()
            result["platform"] = listing["platform"]
        results.append(result)
    return {"source": "mongodb", "results": results}
