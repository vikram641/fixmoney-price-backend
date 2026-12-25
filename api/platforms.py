"""Location-aware platform directory; logo discovery never blocks public reads."""
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
import httpx
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from api.cities import location_status
from db.mongo import database

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/platforms", tags=["platforms"])
DEFAULTS = {
    "blinkit": ("Blinkit", "https://blinkit.com/", 1),
    "zepto": ("Zepto", "https://www.zepto.com/", 2),
    "flipkart": ("Flipkart Minutes", "https://www.flipkart.com/", 3),
}

async def seed_platforms(db):
    for key, (name, website, order) in DEFAULTS.items():
        await db.platforms.update_one({"_id": key}, {"$setOnInsert": {
            "name": name, "website_url": website, "image_url": None,
            "enabled": True, "display_order": order,
        }}, upsert=True)

class LogoParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.candidates = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "icon" in (a.get("rel") or "").lower().split():
            if a.get("href"):
                self.candidates.append(a["href"])

async def discover_logo(key):
    # Only fetch fixed official homepages, never arbitrary database/user URLs.
    # Flipkart's generic favicon is not a verified Minutes logo.
    if key == "flipkart":
        return None
    website = DEFAULTS[key][1]
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        async with client.stream("GET", website) as response:
            if response.status_code != 200:
                return None
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) >= 512000:
                    break
        parser = LogoParser()
        parser.feed(data.decode("utf-8", errors="replace"))
        for candidate in parser.candidates:
            url = urljoin(website, candidate)
            parsed = urlparse(url)
            if parsed.scheme == "https" and parsed.hostname == urlparse(website).hostname and not parsed.username and not parsed.password and parsed.port in (None, 443):
                async with client.stream("GET", url) as response:
                    if response.status_code == 200 and response.headers.get("content-type", "").lower().startswith("image/"):
                        return url
    return None

async def refresh_platform_logos(db):
    while True:
        for key in DEFAULTS:
            try:
                now = datetime.now(timezone.utc)
                claimed = await db.platforms.find_one_and_update({
                    "_id": key, "enabled": True, "image_url": {"$in": [None, ""]},
                    "$or": [{"logo_attempted_at": {"$exists": False}},
                            {"logo_attempted_at": {"$lt": now - timedelta(hours=24)}}],
                }, {"$set": {"logo_attempted_at": now}})
                if claimed:
                    url = await discover_logo(key)
                    if url:
                        await db.platforms.update_one({"_id": key, "image_url": {"$in": [None, ""]}},
                            {"$set": {"image_url": url, "logo_source": "official_site_icon", "logo_updated_at": now}})
            except (httpx.HTTPError, PyMongoError, ValueError):
                logger.warning("Platform logo discovery failed for %s", key)
        await asyncio.sleep(3600)

@router.get("")
async def platforms(pin: str = Query(pattern=r"^[0-9]{6}$"),
                    lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "platforms": [], "total_platforms": 0}
    try:
        rows = await db.platforms.find({"_id": {"$in": access["available_platforms"]}, "enabled": True}).sort([("display_order", 1), ("_id", 1)]).to_list(length=50)
    except PyMongoError:
        raise HTTPException(503, "Platform directory unavailable")
    items = [{"platform": r["_id"], "name": r["name"], "image_url": r.get("image_url"),
              "website_url": r.get("website_url"), "display_order": r.get("display_order", 0)}
             for r in rows]
    return {**access, "platforms": items, "total_platforms": len(items)}
