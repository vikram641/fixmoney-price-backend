"""Read-only price_history sample; remote upload requires explicit opt-in."""
import argparse
import hashlib
import json
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from bson import BSON
from pymongo import MongoClient
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from api.config import settings
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.drive_archive_poc import folder, upload, download
from scripts.parquet_archive_poc import sha256


def run(limit, remote):
    if not settings.mongodb_uri:
        raise ValueError("MongoDB URI is not configured")
    # No application initialization, indexes, updates or deletes.
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=15000) as client:
        with client[settings.mongodb_database].price_history.find({}).sort("_id", 1).limit(limit).max_time_ms(30000) as cursor:
            records = [BSON.encode(doc) for doc in cursor]
    if not records:
        return {"status": "EMPTY", "rows": 0, "source_deletion_performed": False}
    # Preserve every BSON field and type without assuming a lossy mapping.
    table = pa.table({"document_bson": pa.array(records, type=pa.binary())})
    with tempfile.TemporaryDirectory(prefix="fixmoney-mongo-poc-") as tmp:
        root = Path(tmp)
        path = root / "history.parquet"
        pq.write_table(table, path, compression="zstd", compression_level=3)
        digest = sha256(path)
        path = path.rename(root / f"sample-{digest}.parquet")
        manifest = {"schema_version": 1, "collection": "price_history",
                    "encoding": "raw-bson", "rows": len(records),
                    "bytes": path.stat().st_size, "sha256": digest}
        def verify(candidate):
            if sha256(candidate) != digest or candidate.stat().st_size != manifest["bytes"]:
                raise ValueError("Archive integrity mismatch")
            if not pq.read_table(candidate).equals(table):
                raise ValueError("Restored BSON differs")
        verify(path)
        result = {"status": "COMPLETE", "rows": len(records),
                  "bson_bytes": sum(map(len, records)), "parquet_bytes": manifest["bytes"],
                  "reduction_percent": round(100 * (1 - manifest["bytes"] / sum(map(len, records))), 2),
                  "local_restore_equal": True, "remote_drive_tested": False,
                  "source_deletion_performed": False}
        if remote:
            creds = Credentials.from_authorized_user_file(str(TOKEN))
            if set(creds.scopes or []) != set(SCOPES):
                raise ValueError("Unexpected token scopes")
            with build("drive", "v3", credentials=creds, cache_discovery=False) as service:
                parent = folder(service, folder(service, "root", "FixMoney-Storage"), "mongo_sample_archives")
                file_id, reused = upload(service, parent, path, "application/octet-stream")
                restored = root / "restored.parquet"
                download(service, file_id, restored)
                verify(restored)
                mp = root / f"sample-{digest}.json"
                mp.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
                mid, _ = upload(service, parent, mp, "application/json")
                downloaded = root / "remote.json"
                download(service, mid, downloaded)
                if downloaded.read_bytes() != mp.read_bytes():
                    raise ValueError("Manifest mismatch")
                result.update(remote_drive_tested=True, remote_restore_equal=True,
                              remote_manifest_verified=True, archive_reused=reused)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--upload", action="store_true", help="Upload actual sample data to configured Drive")
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000")
    try:
        result = run(args.limit, args.upload)
    except Exception as exc:
        result = {"status": "ERROR", "error_type": type(exc).__name__}
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
