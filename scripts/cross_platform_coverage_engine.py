"""Bounded location-specific coverage pilot. Dry run by default; no direct catalog writes."""
import argparse
import re
from collections import defaultdict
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


def short_query(query, sig):
    brand = sig[0]
    types = ("baby shampoo", "shampoo", "conditioner", "body wash", "face wash",
             "toothpaste", "milk", "curd", "paneer", "butter", "ghee", "rice",
             "atta", "biscuits", "chips", "coffee", "tea", "detergent", "soap")
    kind = next((t for t in types if re.search(r"\b"+re.escape(t)+r"\b", query.lower())), None)
    return (brand + " " + kind) if kind else query


def coverage(db, platform):
    ids = {r["listing_id"] for r in db.latest_prices.find({**LOCATION, "platform":platform},{"listing_id":1})}
    found = defaultdict(list)
    for row in db.platform_listings.find({"platform":platform},{"name":1,"brand":1,"quantity":1}):
        if row["_id"] in ids:
            sig = signature(row)
            if sig:
                found[sig].append(row["_id"])
    return found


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
        batches = defaultdict(list)
        for key, query, platform, sig in jobs:
            batches[(platform, short_query(query,sig))].append((key,query,sig))
        emit(status="BULK_PLAN", search_batches=len(batches))
        if not a.apply:
            for (platform, query), targets in list(batches.items())[:a.limit]:
                emit(query=query, platform=platform, targets=len(targets))
            return
        Path("data").mkdir(exist_ok=True)
        scope = hashlib.sha256((settings.mongodb_uri+"|"+settings.mongodb_database).encode()).hexdigest()[:16]
        lock = sqlite3.connect("data/coverage-lock.sqlite3", timeout=0)
        state = sqlite3.connect(f"data/coverage-v2-{scope}.sqlite3")
        try:
            lock.execute("BEGIN IMMEDIATE")
            state.execute("CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, next_at REAL)")
            state.commit()
            count = matched = 0
            deadline = time.monotonic() + a.max_minutes * 60
            blocked = set()
            for (platform, query), targets in batches.items():
                if count >= a.limit or time.monotonic()+180 >= deadline:
                    break
                if platform in blocked:
                    continue
                batch_key = hashlib.sha256(repr((platform,query)).encode()).hexdigest()
                prior = state.execute("SELECT next_at FROM attempts WHERE key=?", (batch_key,)).fetchone()
                if prior and prior[0] > time.time():
                    continue
                before = coverage(db,platform)
                targets = [t for t in targets if not before.get(t[2])]
                if not targets:
                    continue
                result = None
                for attempt in range(3):
                    if count >= a.limit or time.monotonic()+180 >= deadline:
                        break
                    while True:
                        cfg = db.system_configs.find_one({"_id":"collection_engine"}) or {}
                        stats = db.command("dbStats")
                        if cfg.get("enabled") is False or stats.get("storageSize",0)+stats.get("indexSize",0) >= a.storage_limit_mib*1024**2:
                            emit(status="COLLECTION_OR_STORAGE_STOP", requests=count, matched=matched)
                            return
                        ram, cpu = psutil.virtual_memory().percent, psutil.cpu_percent(interval=.5)
                        if ram < min(80,float(cfg.get("ram_threshold",80))) and cpu < min(75,float(cfg.get("cpu_threshold",75))):
                            break
                        emit(status="LOAD_PAUSED", ram=ram,cpu=cpu)
                        if time.monotonic()+210 >= deadline:
                            emit(status="TIME_BUDGET",requests=count,matched=matched)
                            return
                        time.sleep(30)
                    payload = {**LOCATION,"query":query,"platforms":[platform]}
                    req = Request("http://127.0.0.1:8085/search",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
                    count += 1
                    emit(status="STARTING",query=query,platform=platform,targets=len(targets),attempt=attempt+1)
                    wait = max(a.delay,60*2**attempt)
                    try:
                        with urlopen(req,timeout=180) as response:
                            data = json.load(response)
                        info = next((x for x in data.get("platform_statuses",[]) if x["platform"]==platform),{})
                        status = info.get("status","UNKNOWN")
                        emit(status="SCRAPE_RESULT",platform=platform,platform_status=status,extracted=info.get("product_count"),groups=data.get("total_groups"),cached=data.get("cached"))
                        if status in ("SUCCESS","EMPTY_OR_UNAVAILABLE"):
                            result = data
                            break
                        if status not in ("TIMEOUT","ERROR","RATE_LIMITED"):
                            blocked.add(platform)
                            break
                        if status == "RATE_LIMITED":
                            wait = max(wait,300)
                    except HTTPError as exc:
                        emit(status="HTTP_ERROR",http_status=exc.code)
                        if exc.code not in (429,503):
                            blocked.add(platform)
                            break
                        retry = exc.headers.get("Retry-After","")
                        if retry.isdigit():
                            wait = max(wait,int(retry))
                        elif exc.code == 429:
                            wait = max(wait,300)
                    except (OSError,ValueError) as exc:
                        emit(status="REQUEST_ERROR",error=type(exc).__name__)
                    if attempt < 2 and count < a.limit and time.monotonic()+wait+180 < deadline:
                        emit(status="RETRY_WAIT",seconds=wait)
                        time.sleep(wait)
                    else:
                        break
                if result is None:
                    blocked.add(platform)
                    emit(status="DEFERRED",platform=platform,query=query)
                    continue
                after = coverage(db,platform)
                hits = sum(len(after.get(sig,[]))==1 for _,_,sig in targets)
                ambiguous = sum(len(after.get(sig,[]))>1 for _,_,sig in targets)
                matched += hits
                emit(status="BULK_RESULT",query=query,platform=platform,matched=hits,ambiguous=ambiguous,not_found=len(targets)-hits-ambiguous)
                state.execute("INSERT OR REPLACE INTO attempts VALUES (?,?)",(batch_key,time.time()+(3600 if result.get("cached") else 86400)))
                state.commit()
                if time.monotonic()+a.delay < deadline:
                    time.sleep(a.delay)
            emit(status="BATCH_END",requests=count,matched=matched,deferred_platforms=sorted(blocked))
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
