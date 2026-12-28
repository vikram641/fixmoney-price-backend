"""Bounded location-specific coverage pilot. Dry run by default; no direct catalog writes."""
import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import psutil
from pymongo import MongoClient
from api.config import settings
from api.cities import location_platforms
from api.platform_browse import signature

SUPPORTED = {"blinkit", "zepto", "flipkart"}
LOCATION = {"pin": "122001", "lat": 28.46, "lon": 77.06}


def emit(**data):
    print(json.dumps(data, default=str), flush=True)


def plan(db, allowed):
    rows = db.latest_prices.find(LOCATION, {"listing_id": 1}).limit(30001)
    ids = {r["listing_id"] for r in rows}
    if len(ids) > 30000:
        raise RuntimeError("Pilot scan limit exceeded")
    groups = {}
    for row in db.platform_listings.find({"platform": {"$in": sorted(allowed)}},
                                        {"name": 1, "brand": 1, "quantity": 1, "platform": 1}).limit(30001):
        sig = signature(row)
        if sig and sig[0]:
            groups.setdefault(sig, []).append(row)
    jobs = []
    for sig, rows in groups.items():
        present = {r["platform"] for r in rows if r["_id"] in ids}
        if not present:
            continue
        source = next(r for r in rows if r["_id"] in ids)
        query = source["name"]
        if sig[1] not in query.lower().replace(" ", ""):
            query += " " + sig[1]
        if len(query) > 100:
            continue
        for platform in sorted(allowed - present):
            key = hashlib.sha256(repr((sig, platform)).encode()).hexdigest()
            jobs.append((key, query, platform, sig))
    return jobs


def run(a):
    if settings.production_mode or not settings.mongodb_uri:
        raise RuntimeError("Configured non-production environment required")
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        city = db.city_configs.find_one({"_id": "gurugram", "enabled": True})
        loc = next((x for x in (city or {}).get("locations", []) if x.get("enabled") and all(x.get(k)==v for k,v in LOCATION.items())), None)
        if not loc:
            raise RuntimeError("Location disabled")
        allowed = SUPPORTED.intersection(location_platforms(city, loc))
        jobs = plan(db, allowed)
        emit(status="PLAN", missing_jobs=len(jobs), platforms=sorted(allowed), apply=a.apply)
        if not a.apply:
            for _, query, platform, _ in jobs[:a.limit]:
                emit(query=query, platform=platform)
            return
        Path("data").mkdir(exist_ok=True)
        scope = hashlib.sha256((settings.mongodb_uri+"|"+settings.mongodb_database).encode()).hexdigest()[:16]
        lock = sqlite3.connect("data/coverage-lock.sqlite3", timeout=0)
        state = sqlite3.connect(f"data/coverage-{scope}.sqlite3")
        try:
            lock.execute("BEGIN IMMEDIATE")
            state.execute("CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, next_at REAL)")
            state.commit()
            count = 0
            deadline = time.monotonic() + a.max_minutes * 60
            for key, query, platform, sig in jobs:
                if count >= a.limit or time.monotonic() + 180 >= deadline:
                    break
                prior = state.execute("SELECT next_at FROM attempts WHERE key=?", (key,)).fetchone()
                if prior and prior[0] > time.time():
                    continue
                cfg = db.system_configs.find_one({"_id": "collection_engine"}) or {}
                stats = db.command("dbStats")
                if cfg.get("enabled") is False or stats.get("storageSize",0)+stats.get("indexSize",0) >= a.storage_limit_mib*1024**2:
                    emit(status="COLLECTION_OR_STORAGE_STOP")
                    break
                if psutil.virtual_memory().percent >= min(80,float(cfg.get("ram_threshold",80))) or psutil.cpu_percent(interval=.5) >= min(75,float(cfg.get("cpu_threshold",75))):
                    emit(status="LOAD_PAUSED")
                    break
                payload = {**LOCATION, "query": query, "platforms": [platform]}
                req = Request("http://127.0.0.1:8085/search", data=json.dumps(payload).encode(), headers={"Content-Type":"application/json"}, method="POST")
                count += 1
                emit(status="STARTING", query=query, platform=platform)
                try:
                    with urlopen(req, timeout=180) as response:
                        result = json.load(response)
                except (OSError, ValueError) as exc:
                    emit(status="REQUEST_STOP", error=type(exc).__name__, http_status=getattr(exc,"code",None))
                    break
                status = next((x["status"] for x in result.get("platform_statuses",[]) if x["platform"]==platform),"UNKNOWN")
                if status not in ("SUCCESS","EMPTY_OR_UNAVAILABLE"):
                    emit(status="PLATFORM_STOP", platform_status=status)
                    break
                # Verify against persisted exact-location observations, not just response.
                candidates = [r for r in db.platform_listings.find({"platform":platform}, {"name":1,"brand":1,"quantity":1}) if signature(r)==sig]
                matches = [r for r in candidates if db.latest_prices.find_one({**LOCATION,"listing_id":r["_id"]},{"_id":1})]
                outcome = "MATCHED" if len(matches)==1 else "AMBIGUOUS" if matches else "NOT_FOUND"
                cooldown = 3600 if result.get("cached") else 86400
                state.execute("INSERT OR REPLACE INTO attempts VALUES (?,?)",(key,time.time()+cooldown))
                state.commit()
                emit(status=outcome, query=query, platform=platform, cached=result.get("cached"), matches=len(matches))
                time.sleep(a.delay)
            emit(status="BATCH_END", requests=count)
        finally:
            state.close()
            lock.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--delay", type=int, default=45)
    p.add_argument("--max-minutes", type=int, default=60)
    p.add_argument("--storage-limit-mib", type=int, default=400)
    a = p.parse_args()
    if not (1 <= a.limit <= 100 and a.delay >= 25 and 4 <= a.max_minutes <= 180 and 1 <= a.storage_limit_mib <= 400):
        p.error("Invalid bounds")
    run(a)
