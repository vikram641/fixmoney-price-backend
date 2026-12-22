"""Read-only storage inventory; estimates raw BSON, not disk savings."""
import json
from bson import BSON
from pymongo import MongoClient
from api.config import settings


def main():
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as c:
        db=c[settings.mongodb_database]
        stats=db.command("dbStats")
        aliases=list(db.master_aliases.find({"status":"APPROVED"}))
        orphan_bytes=0
        metadata_bytes=0
        valid=0
        orphan_count=0
        for a in aliases:
            row=db.platform_listings.find_one({"_id":a["listing_id"],"master_id":a["target_master_id"]})
            target=db.master_products.find_one({"_id":a["target_master_id"]})
            old=db.master_products.find_one({"_id":a["_id"]})
            if not row or not target or not old:
                continue
            valid+=1
            if not db.platform_listings.count_documents({"master_id":a["_id"]}):
                orphan_count+=1
                orphan_bytes+=len(BSON.encode(old))
            reduced=dict(row)
            for key in ("name","image_url","brand","quantity"):
                if key in row and row[key] is not None and row[key]==target.get(key):
                    reduced.pop(key)
            metadata_bytes+=len(BSON.encode(row))-len(BSON.encode(reduced))
        print(json.dumps({"status":"AUDIT_COMPLETE","approved_aliases":len(aliases),
            "valid_aliases":valid,"unreferenced_alias_source_masters":orphan_count,
            "retained_rollback_master_bson_bytes":orphan_bytes,
            "identical_alias_listing_metadata_bson_bytes":metadata_bytes,
            "database_storage_plus_indexes_bytes":stats.get("storageSize",0)+stats.get("indexSize",0),
            "database_writes":False,"source_deletion":False,"deletion_authorized":False}))


if __name__=="__main__":
    main()
