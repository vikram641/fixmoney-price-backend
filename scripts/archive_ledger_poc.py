"""Read-only reconciliation against locally verified Drive archive index."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from bson import BSON
from pymongo import MongoClient
import pyarrow.parquet as pq
from api.config import settings
from scripts.archive_index_poc import ROOT, sync
from scripts.parquet_archive_poc import sha256


def canonical(value):
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    return value


def fingerprint(doc):
    return hashlib.sha256(BSON.encode(canonical(doc))).hexdigest()


def rebuild():
    # Refresh manifests before rebuilding the local ledger.
    index = sync()
    with closing(sqlite3.connect(ROOT / "index.sqlite3")) as source:
        digests = [r[0] for r in source.execute("SELECT digest FROM archives")]
    with closing(sqlite3.connect(ROOT / "ledger.sqlite3", timeout=120)) as ledger, ledger:
        ledger.execute("BEGIN IMMEDIATE")
        ledger.execute("CREATE TABLE IF NOT EXISTS verified (id TEXT, fingerprint TEXT, digest TEXT, PRIMARY KEY(id,fingerprint,digest))")
        ledger.execute("DELETE FROM verified")
        for digest in digests:
            path = ROOT / f"{digest}.parquet"
            if sha256(path) != digest:
                raise ValueError("Archive checksum mismatch")
            for raw in pq.read_table(path)["document_bson"].to_pylist():
                doc = BSON(raw).decode()
                ledger.execute("INSERT OR IGNORE INTO verified VALUES (?,?,?)",
                               (str(doc["_id"]),fingerprint(doc),digest))
        count = ledger.execute("SELECT COUNT(DISTINCT id) FROM verified").fetchone()[0]
        conflicts = ledger.execute("SELECT COUNT(*) FROM (SELECT id FROM verified GROUP BY id HAVING COUNT(DISTINCT fingerprint)>1)").fetchone()[0]
        if conflicts:
            raise ValueError("Conflicting archived observations")
    return {"status":"COMPLETE","verified_observations":count,"archives":len(digests),"index":index}


def reconcile(days, limit):
    if not settings.mongodb_uri:
        raise ValueError("MongoDB URI missing")
    cutoff = datetime.now(timezone.utc)-timedelta(days=days)
    counts = {"verified":0,"missing":0,"conflicting":0}
    missing_ids = []
    with closing(sqlite3.connect((ROOT / "ledger.sqlite3").as_uri()+"?mode=ro",uri=True)) as ledger:
        with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=15000) as client:
            with client[settings.mongodb_database].price_history.find({"observed_at":{"$lt":cutoff}}).sort([("observed_at",1),("_id",1)]).limit(limit+1).max_time_ms(30000) as cursor:
                scanned = 0
                truncated = False
                for doc in cursor:
                    if scanned == limit:
                        truncated = True
                        break
                    scanned += 1
                    hashes = {r[0] for r in ledger.execute("SELECT fingerprint FROM verified WHERE id=?",(str(doc["_id"]),))}
                    if not hashes:
                        counts["missing"] += 1
                        if len(missing_ids)<10:
                            missing_ids.append(str(doc["_id"]))
                    elif hashes == {fingerprint(doc)}:
                        counts["verified"] += 1
                    else:
                        counts["conflicting"] += 1
    return {"status":"COMPLETE","scanned":scanned,**counts,"truncated":truncated,
            "missing_id_sample":missing_ids,"retention_days":days,
            "source_deletion_performed":False,"checkpoint_used":False,
            "scope":"bounded local-cache verification; not deletion authorization"}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("command",choices=["rebuild","reconcile"])
    p.add_argument("--retention-days",type=int,default=30)
    p.add_argument("--limit",type=int,default=10000)
    a = p.parse_args()
    if not 0<=a.retention_days<=3650 or not 1<=a.limit<=100000:
        p.error("Invalid retention or limit")
    try:
        result = rebuild() if a.command=="rebuild" else reconcile(a.retention_days,a.limit)
    except Exception as exc:
        result = {"status":"ERROR","error_type":type(exc).__name__}
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["status"]=="COMPLETE" else 1)
