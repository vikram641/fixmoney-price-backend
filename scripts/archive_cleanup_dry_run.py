"""Read-only cleanup report. Never authorizes or executes deletion."""
import argparse
import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bson import BSON
from pymongo import MongoClient
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from api.config import settings
from scripts.archive_index_poc import PATTERN, verified
from scripts.archive_ledger_poc import fingerprint
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.drive_archive_poc import find, download


def report(days, limit):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with closing(sqlite3.connect(TOKEN.parent / "archive-shared-lock.sqlite3", timeout=120)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        creds = Credentials.from_authorized_user_file(str(TOKEN))
        if set(creds.scopes or []) != set(SCOPES):
            raise ValueError("Unexpected token scopes")
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(Path(tmp)/"verified.sqlite3")) as ledger:
            ledger.execute("CREATE TABLE hashes (id TEXT, fingerprint TEXT, PRIMARY KEY(id,fingerprint))")
            archives = 0
            with build("drive","v3",credentials=creds,cache_discovery=False) as service:
                parent = find(service,"root","FixMoney-Storage")
                if not parent:
                    raise ValueError("Storage folder missing")
                parent = find(service,parent["id"],"mongo_sample_archives")
                if not parent:
                    raise ValueError("Archive folder missing")
                names = {}
                token = None
                while True:
                    page = service.files().list(q=f"'{parent['id']}' in parents and trashed = false",
                        fields="nextPageToken,incompleteSearch,files(id,name)",pageSize=100,pageToken=token).execute()
                    if page.get("incompleteSearch"):
                        raise ValueError("Incomplete Drive listing")
                    for item in page.get("files",[]):
                        if item["name"] in names:
                            raise ValueError("Duplicate remote filename")
                        names[item["name"]] = item["id"]
                    token = page.get("nextPageToken")
                    if not token:
                        break
                for name, mid in sorted(names.items()):
                    match = PATTERN.fullmatch(name)
                    if not match:
                        continue
                    digest = match.group(1)
                    mp = Path(tmp)/"manifest.json"
                    ap = Path(tmp)/"archive.parquet"
                    download(service,mid,mp)
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    if (m.get("sha256")!=digest or m.get("schema_version")!=1
                        or m.get("encoding")!="raw-bson" or m.get("collection")!="price_history"):
                        raise ValueError("Invalid manifest")
                    download(service,names[f"sample-{digest}.parquet"],ap)
                    for doc in verified(ap,m):
                        ledger.execute("INSERT OR IGNORE INTO hashes VALUES (?,?)",
                                       (str(doc["_id"]),fingerprint(doc)))
                    archives += 1
                    mp.unlink()
                    ap.unlink()
            if not archives:
                raise ValueError("No verified remote archives")
            archive_conflicts = ledger.execute("SELECT COUNT(*) FROM (SELECT id FROM hashes GROUP BY id HAVING COUNT(*)>1)").fetchone()[0]
            scanned = matched = missing = conflicting = bson_bytes = 0
            truncated = False
            with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=15000) as client:
                with client[settings.mongodb_database].price_history.find(
                    {"observed_at":{"$lt":cutoff}}
                ).sort([("observed_at",1),("_id",1)]).limit(limit+1).max_time_ms(30000) as cursor:
                    for doc in cursor:
                        if scanned == limit:
                            truncated = True
                            break
                        scanned += 1
                        hashes = {r[0] for r in ledger.execute("SELECT fingerprint FROM hashes WHERE id=?",(str(doc["_id"]),))}
                        if not hashes:
                            missing += 1
                        elif hashes == {fingerprint(doc)}:
                            matched += 1
                            bson_bytes += len(BSON.encode(doc))
                        else:
                            conflicting += 1
            blocked = bool(missing or conflicting or archive_conflicts or truncated)
            return {"status":"BLOCKED" if blocked else "COMPLETE","dry_run":True,
                    "retention_days":days,"remote_archives_verified":archives,
                    "scanned":scanned,"matched":matched,"missing":missing,"conflicting":conflicting,
                    "archive_conflicting_ids":archive_conflicts,"truncated":truncated,
                    "eligible_rows":0 if blocked else matched,
                    "eligible_bson_bytes":0 if blocked else bson_bytes,
                    "source_deletion_performed":False,"deletion_authorized":False,
                    "scope":"point-in-time report; not actual MongoDB disk savings or deletion authorization"}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--retention-days",type=int,default=30)
    p.add_argument("--limit",type=int,default=10000)
    a=p.parse_args()
    if not 0<=a.retention_days<=3650 or not 1<=a.limit<=100000:
        p.error("Invalid bounds")
    try:
        result=report(a.retention_days,a.limit)
    except Exception as exc:
        result={"status":"BLOCKED","error_type":type(exc).__name__,"eligible_rows":0,
                "dry_run":True,"source_deletion_performed":False,"deletion_authorized":False}
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["status"]=="COMPLETE" else 1)
