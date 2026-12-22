from fastapi import APIRouter, HTTPException
from pymongo.errors import PyMongoError
from db.mongo import database, snapshot_key

router = APIRouter(prefix="/v1/cities", tags=["cities"])
CITIES = {"gurugram": "Gurugram", "delhi": "Delhi", "pune": "Pune",
          "ghaziabad": "Ghaziabad", "noida": "Noida",
          "bengaluru": "Bengaluru", "mumbai": "Mumbai"}

async def seed_cities(db):
    for key, name in CITIES.items():
        await db.city_configs.update_one({"_id": key}, {"$setOnInsert": {
            "name": name, "enabled": key == "gurugram",
            "platforms": {"blinkit": True, "zepto": True, "flipkart": True},
            "locations": [{"pin": "122001", "lat": 28.46, "lon": 77.06,
                           "enabled": True}] if key == "gurugram" else []
        }}, upsert=True)

def location_platforms(city, location):
    # Legacy default applies only to the original configured location.
    allowed = location.get("platforms")
    if allowed is None:
        if (city.get("_id"), location.get("pin"), location.get("lat"), location.get("lon")) == ("gurugram", "122001", 28.46, 77.06):
            allowed = ["blinkit", "zepto", "flipkart"]
        else:
            allowed = []
    return sorted(p for p in allowed if city.get("platforms", {}).get(p) is True)


async def location_status(db, pin, lat, lon, platforms=()):
    try:
        city = await db.city_configs.find_one({"_id": {"$in": list(CITIES)},
                                              "locations.pin": pin})
    except PyMongoError:
        raise HTTPException(503, "City configuration unavailable")
    if not city:
        return {"status": "CITY_NOT_SUPPORTED", "city": None, "service_available": False}
    result = {"city": city["name"], "service_available": False}
    if not city.get("enabled"):
        return {**result, "status": "CITY_DISABLED"}
    location = next((loc for loc in city.get("locations", []) if loc.get("enabled") and loc["pin"] == pin and loc.get("lat") == lat and loc.get("lon") == lon), None)
    if location is None:
        return {**result, "status": "LOCATION_DISABLED"}
    allowed = location_platforms(city, location)
    if any(p not in allowed for p in platforms):
        return {**result, "status": "PLATFORM_DISABLED"}
    if "instamart" in platforms:
        mapping = await db.instamart_stores.find_one({
            "_id": snapshot_key("instamart", pin, lat, lon, []),
            "enabled": True, "verified": True})
        if not mapping:
            return {**result, "status": "PLATFORM_DISABLED"}
    return {**result, "status": "AVAILABLE", "service_available": True, "available_platforms": allowed}

@router.get("")
async def cities():
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    return {"cities": await db.city_configs.find(
        {"_id": {"$in": list(CITIES)}}).to_list(length=7)}
