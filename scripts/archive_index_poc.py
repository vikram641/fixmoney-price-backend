"""Read-only Drive archive index POC; no MongoDB writes or remote mutations."""
import argparse
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from datetime import timezone
from bson import BSON
from bson.json_util import dumps
import pyarrow.parquet as pq
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.drive_archive_poc import find, download
from scripts.parquet_archive_poc import sha256

ROOT = TOKEN.parent / "archive-index-poc"
PATTERN = re.compile(r"sample-([a-f0-9]{64})\.json")


def verified(path, manifest):
    if path.stat().st_size != manifest["bytes"] or sha256(path) != manifest["sha256"]:
        raise ValueError("Archive checksum mismatch")
    table = pq.read_table(path)
    if table.column_names != ["document_bson"] or table.num_rows != manifest["rows"]:
        raise ValueError("Archive schema or row count mismatch")
    return [BSON(raw).decode() for raw in table["document_bson"].to_pylist()]


def sync():
    ROOT.mkdir(parents=True, exist_ok=True)
    creds = Credentials.from_authorized_user_file(str(TOKEN))
    if set(creds.scopes or []) != set(SCOPES):
        raise ValueError("Unexpected token scopes")
    hits = misses = 0
    with build("drive", "v3", credentials=creds, cache_discovery=False) as service:
        parent = find(service, "root", "FixMoney-Storage")
        if not parent:
            raise ValueError("Storage folder missing")
        parent = find(service, parent["id"], "mongo_sample_archives")
        if not parent:
            raise ValueError("Sample folder missing")
        parent = parent["id"]
        files = []
        token = None
        while True:
            page = service.files().list(q=f"'{parent}' in parents and trashed = false",
                fields="nextPageToken,files(id,name)", pageSize=100, pageToken=token).execute()
            files.extend(page.get("files", []))
            token = page.get("nextPageToken")
            if not token:
                break
        names = {}
        for item in files:
            if item["name"] in names:
                raise ValueError("Duplicate remote filename")
            names[item["name"]] = item["id"]
        with closing(sqlite3.connect(ROOT / "index.sqlite3", timeout=120)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS archives (digest TEXT PRIMARY KEY, file_id TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS keys (digest TEXT, listing TEXT, pin TEXT, day TEXT, PRIMARY KEY(digest, listing, pin, day))")
            db.execute("CREATE INDEX IF NOT EXISTS lookup ON keys(listing,pin,day)")
            db.execute("DELETE FROM keys")
            db.execute("DELETE FROM archives")
            for name, mid in sorted(names.items()):
                match = PATTERN.fullmatch(name)
                if not match:
                    continue
                digest = match.group(1)
                with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
                    manifest_path = Path(tmp) / "manifest.json"
                    download(service, mid, manifest_path)
                    m = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if (m.get("sha256") != digest or m.get("schema_version") != 1
                        or m.get("encoding") != "raw-bson" or m.get("collection") != "price_history"):
                        raise ValueError("Invalid manifest")
                    fid = names[f"sample-{digest}.parquet"]
                    cached = ROOT / f"{digest}.parquet"
                    if cached.exists() and sha256(cached) == digest:
                        hits += 1
                        docs = verified(cached, m)
                    else:
                        misses += 1
                        temp = Path(tmp) / "archive.parquet"
                        download(service, fid, temp)
                        docs = verified(temp, m)
                        temp.replace(cached)
                    keys = {(digest, str(d["listing_id"]), str(d["pin"]), d["observed_at"].date().isoformat()) for d in docs}
                    db.execute("INSERT INTO archives VALUES (?,?)", (digest, fid))
                    db.executemany("INSERT INTO keys VALUES (?,?,?,?)", sorted(keys))
            count = db.execute("SELECT COUNT(*) FROM archives").fetchone()[0]
            keys = db.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
    return {"status":"COMPLETE", "archives_indexed":count, "index_keys":keys,
            "cache_hits":hits, "archive_downloads":misses}


def lookup(listing=None, pin=None, start=None, end=None, *, full=False):
    with closing(sqlite3.connect(ROOT / "index.sqlite3")) as db:
        if listing is None:
            example = db.execute("SELECT listing,pin FROM keys ORDER BY listing,pin LIMIT 1").fetchone()
            if not example:
                raise ValueError("Empty index")
            listing, pin = example
        clauses, args = ["listing=?"], [listing]
        for field, op, value in [("pin","=",pin),("day",">=",start),("day","<=",end)]:
            if value is not None:
                clauses.append(field+op+"?")
                args.append(value)
        digests = db.execute("SELECT DISTINCT digest FROM keys WHERE "+" AND ".join(clauses), args).fetchall()
    rows = {}
    for (digest,) in digests:
        path = ROOT / f"{digest}.parquet"
        if sha256(path) != digest:
            raise ValueError("Cached archive corrupt; run sync")
        for raw in pq.read_table(path)["document_bson"].to_pylist():
            d = BSON(raw).decode()
            day = d["observed_at"].date().isoformat()
            if str(d["listing_id"]) != listing or (pin is not None and str(d["pin"]) != pin):
                continue
            if (start and day < start) or (end and day > end):
                continue
            key = str(d["_id"])
            if key in rows and rows[key] != raw:
                raise ValueError("Conflicting observation")
            rows[key] = raw
    if full:
        return [BSON(raw).decode() for raw in rows.values()]
    return {"status":"COMPLETE","listing_id":listing,"pin":pin,
            "candidate_archives":len(digests),"matched_rows":len(rows),
            "sample": [BSON(raw).decode() for raw in sorted(rows.values(), key=lambda r:BSON(r).decode()["observed_at"])[:3]]}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["sync","lookup"])
    p.add_argument("--listing-id")
    p.add_argument("--pin")
    p.add_argument("--start")
    p.add_argument("--end")
    a = p.parse_args()
    try:
        result = sync() if a.command == "sync" else lookup(a.listing_id,a.pin,a.start,a.end)
    except Exception as exc:
        result = {"status":"ERROR","error_type":type(exc).__name__}
    print(dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
