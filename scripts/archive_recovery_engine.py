"""Explicit opt-in recovery of missing observations. No source writes."""
import argparse
import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from bson import BSON
from pymongo import MongoClient
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from api.config import settings
from scripts.archive_ledger_poc import ROOT, rebuild, fingerprint
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.drive_archive_poc import folder, upload, download
from scripts.parquet_archive_poc import sha256


def recover(days, limit, batch, remote):
    ROOT.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(TOKEN.parent / "archive-shared-lock.sqlite3", timeout=120)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        rebuild()
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        missing = []
        scanned = conflicts = missing_count = 0
        truncated = False
        with closing(sqlite3.connect(ROOT / "ledger.sqlite3")) as ledger:
            with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=15000) as client:
                with client[settings.mongodb_database].price_history.find(
                    {"observed_at":{"$lt":cutoff}}
                ).sort([("observed_at",1),("_id",1)]).limit(limit+1).max_time_ms(30000) as cursor:
                    for doc in cursor:
                        if scanned == limit:
                            truncated = True
                            break
                        scanned += 1
                        hashes = {r[0] for r in ledger.execute("SELECT fingerprint FROM verified WHERE id=?", (str(doc["_id"]),))}
                        if not hashes:
                            missing_count += 1
                            if len(missing)<batch:
                                missing.append(doc)
                        elif hashes != {fingerprint(doc)}:
                            conflicts += 1
        result = {"status":"COMPLETE","scanned":scanned,"missing":missing_count,
                  "conflicting":conflicts,"truncated":truncated,"dry_run":not remote,
                  "recovered":0,"source_deletion_performed":False,"checkpoint_used":False}
        if conflicts:
            result["status"]="CONFLICT"
            return result
        if not remote or not missing:
            return result
        creds = Credentials.from_authorized_user_file(str(TOKEN))
        if set(creds.scopes or []) != set(SCOPES):
            raise ValueError("Unexpected token scopes")
        groups = {}
        for doc in missing:
            groups.setdefault(doc["observed_at"].date().isoformat(), []).append(BSON.encode(doc))
        with build("drive","v3",credentials=creds,cache_discovery=False) as service, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = folder(service,folder(service,"root","FixMoney-Storage"),"mongo_sample_archives")
            for records in groups.values():
                table = pa.table({"document_bson":pa.array(records,type=pa.binary())})
                path = root / "batch.parquet"
                pq.write_table(table,path,compression="zstd",compression_level=3)
                digest = sha256(path)
                path = path.rename(root / f"sample-{digest}.parquet")
                fid,_ = upload(service,parent,path,"application/octet-stream")
                restored = root / "restored.parquet"
                download(service,fid,restored)
                if sha256(restored)!=digest or not pq.read_table(restored).equals(table):
                    raise ValueError("Archive verification failed")
                manifest = {"schema_version":1,"collection":"price_history","encoding":"raw-bson",
                            "rows":len(records),"bytes":path.stat().st_size,"sha256":digest}
                mp = root / f"sample-{digest}.json"
                mp.write_text(json.dumps(manifest,sort_keys=True),encoding="utf-8")
                mid,_ = upload(service,parent,mp,"application/json")
                check = root / "remote.json"
                download(service,mid,check)
                if check.read_bytes()!=mp.read_bytes():
                    raise ValueError("Manifest verification failed")
        rebuild()
        with closing(sqlite3.connect(ROOT / "ledger.sqlite3")) as ledger:
            for doc in missing:
                hashes = {r[0] for r in ledger.execute("SELECT fingerprint FROM verified WHERE id=?", (str(doc["_id"]),))}
                if hashes != {fingerprint(doc)}:
                    raise ValueError("Recovered observation not verified in ledger")
        result.update(recovered=len(missing),archives_verified=len(groups))
        return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--retention-days",type=int,default=30)
    p.add_argument("--limit",type=int,default=10000)
    p.add_argument("--batch-size",type=int,default=1000)
    p.add_argument("--upload",action="store_true")
    a = p.parse_args()
    if not 0<=a.retention_days<=3650 or not 1<=a.limit<=100000 or not 1<=a.batch_size<=10000:
        p.error("Invalid bounds")
    try:
        result = recover(a.retention_days,a.limit,a.batch_size,a.upload)
    except Exception as exc:
        result = {"status":"ERROR","error_type":type(exc).__name__,"source_deletion_performed":False}
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["status"]=="COMPLETE" else 1)
