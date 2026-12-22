"""Local bounded discovery scheduler; existing API remains authoritative."""
import argparse
import hashlib
import json
import time
import sqlite3
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import psutil
from pymongo import MongoClient
from api.config import settings
from scripts.catalog_engine_v3 import seeds, save

def run_batch(a):
    if settings.production_mode or not settings.mongodb_uri:
        raise RuntimeError("Configured non-production environment required")
    scope = hashlib.sha256((settings.mongodb_uri + "|" + settings.mongodb_database).encode()).hexdigest()[:16]
    path = Path("data") / f"catalog-v3-{scope}-{a.platform}-122001.json"
    old = Path("data") / f"catalog-v2-{a.platform}-122001.json"
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        def count():
            return db.platform_listings.count_documents({"platform": a.platform})
        def storage():
            s = db.command("dbStats")
            return int(s.get("storageSize", 0)) + int(s.get("indexSize", 0))
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"completed": [], "baseline": count()}
        if a.import_v2 and old.exists() and not path.exists():
            state["completed"] = json.loads(old.read_text(encoding="utf-8"))["completed"]
        save(path, state)
        print(json.dumps({"current": count(), "target": a.target, "seed_count": len(list(seeds())), "completed": len(state["completed"])}), flush=True)
        requests = 0
        for category, query in seeds():
            if count() >= a.target:
                return "TARGET_REACHED"
            if query in state["completed"]:
                continue
            if requests >= a.max_queries:
                return "BATCH_COMPLETE"
            if storage() >= a.storage_limit_mib * 1024 * 1024:
                return "STORAGE_LIMIT"
            config = db.system_configs.find_one({"_id": "collection_engine"}) or {}
            ram_limit = min(80, float(config.get("ram_threshold", 80)))
            cpu_limit = min(75, float(config.get("cpu_threshold", 75)))
            if config.get("enabled") is False:
                return "COLLECTION_DISABLED"
            if psutil.virtual_memory().percent >= ram_limit or psutil.cpu_percent(interval=0.5) >= cpu_limit:
                return "LOAD_PAUSED"
            before = count()
            payload = {"query": query, "pin": "122001", "lat": 28.46, "lon": 77.06, "platforms": [a.platform]}
            req = Request("http://127.0.0.1:8085/search", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
            print(json.dumps({"category": category, "query": query, "status": "STARTING"}), flush=True)
            requests += 1
            try:
                with urlopen(req, timeout=180) as response:
                    data = json.load(response)
            except HTTPError as exc:
                print(json.dumps({"http_status": exc.code, "retry_after": exc.headers.get("Retry-After")}), flush=True)
                return ("RETRY", max(60, int(exc.headers.get("Retry-After", "60"))) if exc.headers.get("Retry-After", "60").isdigit() else 300) if exc.code in (429, 503) else "HTTP_STOP"
            except (OSError, ValueError) as exc:
                print(type(exc).__name__, flush=True)
                return ("RETRY", 60)
            status = next((s["status"] for s in data.get("platform_statuses", []) if s["platform"] == a.platform), "UNKNOWN")
            after = count()
            print(json.dumps({"query": query, "status": status, "before": before, "after": after, "cached": data.get("cached"), "new_listings": max(0, after-before)}), flush=True)
            if status not in ("SUCCESS", "EMPTY_OR_UNAVAILABLE"):
                return ("RETRY", 300) if status in ("TIMEOUT", "ERROR", "RATE_LIMITED") else "PLATFORM_STOP"
            if data.get("cached"):
                return ("RETRY", 900)
            state["completed"].append(query)
            state["last_count"] = after
            save(path, state)
            if after >= a.target:
                return "TARGET_REACHED"
            time.sleep(a.delay)
        return "SEED_LIST_EXHAUSTED"


def run(a):
    if settings.production_mode or not settings.mongodb_uri:
        raise RuntimeError("Configured non-production environment required")
    Path("data").mkdir(exist_ok=True)
    lock = sqlite3.connect("data/catalog-v4-lock.sqlite3", timeout=0)
    try:
        lock.execute("BEGIN IMMEDIATE")
        deadline = time.monotonic() + a.max_minutes * 60
        retries = 0
        while time.monotonic() < deadline:
            result = run_batch(a)
            print(result, flush=True)
            if result == "LOAD_PAUSED":
                print("Waiting for RAM <= 70% and CPU < 75%", flush=True)
                while time.monotonic() < deadline:
                    if psutil.virtual_memory().percent <= 70 and psutil.cpu_percent(interval=0.5) < 75:
                        break
                    time.sleep(30)
                continue
            if isinstance(result, tuple) and result[0] == "RETRY":
                retries += 1
                if retries > 5:
                    return "RETRY_LIMIT"
                delay = max(result[1], min(900, 60 * 2 ** (retries-1)))
                if time.monotonic() + delay >= deadline:
                    return "TIME_BUDGET"
                time.sleep(delay)
                continue
            if result == "BATCH_COMPLETE":
                retries = 0
                continue
            return result
        return "TIME_BUDGET"
    finally:
        lock.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--platform", choices=["zepto","blinkit","flipkart"], required=True)
    p.add_argument("--target", type=int, default=5000)
    p.add_argument("--max-queries", type=int, default=20)
    p.add_argument("--storage-limit-mib", type=int, required=True)
    p.add_argument("--delay", type=int, default=30)
    p.add_argument("--max-minutes", type=int, default=60)
    p.add_argument("--import-v2", action="store_true")
    a = p.parse_args()
    if not (1 <= a.target <= 5000 and 1 <= a.max_queries <= 100 and a.storage_limit_mib > 0 and a.delay >= 25 and 1 <= a.max_minutes <= 1440):
        p.error("Invalid bounds")
    print(run(a), flush=True)
