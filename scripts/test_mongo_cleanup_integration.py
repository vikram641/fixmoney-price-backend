"""Opt-in localhost MongoDB integration tests; never reads production settings."""
import hashlib
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from bson import BSON
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from pymongo import MongoClient

URI = "mongodb://127.0.0.1:27018/?directConnection=true"

def guarded_delete(collection, path, checksum, key, approved=False):
    if not approved:
        raise PermissionError("Explicit approval required")
    if hashlib.sha256(path.read_bytes()).hexdigest()!=checksum:
        raise ValueError("Archive integrity failure")
    table = pq.read_table(path)
    if table.column_names != ["document_bson"]:
        raise ValueError("Unexpected archive schema")
    matches = [BSON(raw).decode() for raw in table["document_bson"].to_pylist()
               if BSON(raw).decode()["_id"] == key]
    if len(matches)!=1:
        raise ValueError("Missing or ambiguous archive observation")
    doc = matches[0]
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(days=30)
    if doc["observed_at"] >= cutoff:
        raise ValueError("Retention violation")
    # Whole-document equality, including field order, plus retention and ID.
    result = collection.delete_one({"_id":key,"observed_at":{"$lt":cutoff},
                                    "$expr":{"$eq":["$$ROOT",{"$literal":doc}]}})
    if result.deleted_count != 1:
        raise ValueError("Source missing or changed")
    return result.deleted_count

class MongoCleanupIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MongoClient(URI,serverSelectionTimeoutMS=3000)
        cls.addClassCleanup(cls.client.close)
        cls.client.admin.command("ping")

    def setUp(self):
        self.name = "fixmoney_cleanup_test_"+uuid.uuid4().hex
        self.db = self.client[self.name]
        self.addCleanup(self.client.drop_database,self.name)
        self.col = self.db["price_history"]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"archive.parquet"
        now = datetime.now(timezone.utc)
        self.col.insert_many([{"_id":"old","observed_at":now-timedelta(days=45),"price":10},
                              {"_id":"new","observed_at":now-timedelta(days=1),"price":20}])
        rawcol = self.col.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))
        self.raw = {d["_id"]:d.raw for d in rawcol.find({})}
        pq.write_table(pa.table({"document_bson":pa.array(list(self.raw.values()),type=pa.binary())}),
                       self.path,compression="zstd")
        self.checksum = hashlib.sha256(self.path.read_bytes()).hexdigest()

    def test_delete_restore(self):
        self.assertEqual(guarded_delete(self.col,self.path,self.checksum,"old",True),1)
        self.assertIsNone(self.col.find_one({"_id":"old"}))
        self.col.insert_one(BSON(self.raw["old"]).decode())
        rawcol = self.col.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))
        self.assertEqual(rawcol.find_one({"_id":"old"}).raw,self.raw["old"])

    def test_approval(self):
        with self.assertRaises(PermissionError):
            guarded_delete(self.col,self.path,self.checksum,"old")
        self.assertEqual(self.col.count_documents({}),2)

    def test_recent(self):
        with self.assertRaises(ValueError):
            guarded_delete(self.col,self.path,self.checksum,"new",True)
        self.assertEqual(self.col.count_documents({}),2)

    def test_changed_content(self):
        self.col.update_one({"_id":"old"},{"$set":{"price":99}})
        with self.assertRaises(ValueError):
            guarded_delete(self.col,self.path,self.checksum,"old",True)
        self.assertEqual(self.col.find_one({"_id":"old"})["price"],99)

    def test_added_field(self):
        self.col.update_one({"_id":"old"},{"$set":{"extra":True}})
        with self.assertRaises(ValueError):
            guarded_delete(self.col,self.path,self.checksum,"old",True)
        self.assertEqual(self.col.count_documents({}),2)

    def test_corruption(self):
        self.path.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            guarded_delete(self.col,self.path,self.checksum,"old",True)
        self.assertEqual(self.col.count_documents({}),2)

if __name__=="__main__":
    unittest.main()
