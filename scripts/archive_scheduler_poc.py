"""Single-host archive scheduler POC. Never deletes source data."""
import argparse
import json
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from bson import BSON
from bson.json_util import dumps, loads
from pymongo import MongoClient
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from api.config import settings
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.drive_archive_poc import folder, upload, download
from scripts.parquet_archive_poc import sha256

def cycle(days, batch, remote):
    with closing(sqlite3.connect(TOKEN.parent / "archive-shared-lock.sqlite3", timeout=120)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        return _cycle(days, batch, remote)


def _cycle(days, batch, remote):
    if not settings.mongodb_uri:
        raise ValueError("MongoDB URI missing")
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with closing(sqlite3.connect(TOKEN.parent / "archive-scheduler-poc.sqlite3", timeout=120)) as state, state:
        state.execute("BEGIN IMMEDIATE")
        state.execute("CREATE TABLE IF NOT EXISTS progress (name TEXT PRIMARY KEY, cursor TEXT)")
        saved = state.execute("SELECT cursor FROM progress WHERE name=?", (settings.mongodb_database,)).fetchone()
        query = {"observed_at": {"$lt": cutoff}}
        if saved:
            last = loads(saved[0])
            query["$or"] = [{"observed_at": {"$gt": last["observed_at"]}},
                            {"observed_at": last["observed_at"], "_id": {"$gt": last["_id"]}}]
        with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=15000) as client:
            with client[settings.mongodb_database].price_history.find(query).sort([("observed_at",1),("_id",1)]).limit(batch).max_time_ms(30000) as cursor:
                docs = list(cursor)
        result = {"status":"COMPLETE", "eligible_batch_rows":len(docs), "retention_days":days,
                  "dry_run":not remote, "source_deletion_performed":False, "checkpoint_advanced":False}
        if not docs or not remote:
            return result
        creds = Credentials.from_authorized_user_file(str(TOKEN))
        if set(creds.scopes or []) != set(SCOPES):
            raise ValueError("Unexpected token scopes")
        groups = {}
        for doc in docs:
            groups.setdefault(doc["observed_at"].date().isoformat(), []).append(BSON.encode(doc))
        with build("drive","v3",credentials=creds,cache_discovery=False) as service, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Existing sample index can read these flat manifests; physical partitions deferred.
            parent = folder(service,folder(service,"root","FixMoney-Storage"),"mongo_sample_archives")
            for day, records in sorted(groups.items()):
                table = pa.table({"document_bson":pa.array(records,type=pa.binary())})
                path = root / "batch.parquet"
                pq.write_table(table,path,compression="zstd",compression_level=3)
                digest = sha256(path)
                path = path.rename(root / f"sample-{digest}.parquet")
                manifest = {"schema_version":1,"collection":"price_history","encoding":"raw-bson",
                            "rows":len(records),"bytes":path.stat().st_size,"sha256":digest,"day":day}
                fid,_ = upload(service,parent,path,"application/octet-stream")
                restored = root / "restored.parquet"
                download(service,fid,restored)
                if sha256(restored)!=digest or not pq.read_table(restored).equals(table):
                    raise ValueError("Archive verification failed")
                mp = root / f"sample-{digest}.json"
                # Keep manifest compatible with existing sample exporter for identical archives.
                manifest.pop("day")
                mp.write_text(json.dumps(manifest,sort_keys=True),encoding="utf-8")
                mid,_ = upload(service,parent,mp,"application/json")
                check = root / "remote.json"
                download(service,mid,check)
                if check.read_bytes()!=mp.read_bytes():
                    raise ValueError("Manifest verification failed")
        from scripts.archive_index_poc import sync
        index = sync()
        last = docs[-1]
        state.execute("INSERT OR REPLACE INTO progress VALUES (?,?)",
                      (settings.mongodb_database,dumps({"observed_at":last["observed_at"],"_id":last["_id"]})))
        result.update(archives_verified=len(groups),checkpoint_advanced=True,index=index)
        return result

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--retention-days",type=int,default=30)
    p.add_argument("--batch-size",type=int,default=1000)
    p.add_argument("--upload",action="store_true")
    p.add_argument("--loop",action="store_true")
    p.add_argument("--interval-seconds",type=int,default=86400)
    a = p.parse_args()
    if not 0<=a.retention_days<=3650 or not 1<=a.batch_size<=10000 or a.interval_seconds<60:
        p.error("Invalid retention, batch or interval")
    while True:
        try:
            result = cycle(a.retention_days,a.batch_size,a.upload)
        except Exception as exc:
            result = {"status":"ERROR","error_type":type(exc).__name__}
        print(json.dumps(result,indent=2),flush=True)
        if not a.loop:
            raise SystemExit(0 if result["status"]=="COMPLETE" else 1)
        time.sleep(a.interval_seconds if result["status"]=="COMPLETE" else min(300,a.interval_seconds))
