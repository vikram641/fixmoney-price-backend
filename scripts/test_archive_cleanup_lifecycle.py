"""Synthetic SQLite lifecycle model; never connects to MongoDB or Drive."""
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from datetime import datetime, timedelta
from bson import BSON
import pyarrow as pa
import pyarrow.parquet as pq

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def read_archive(path, expected):
    if digest(path.read_bytes()) != expected:
        raise ValueError("Archive integrity failure")
    table = pq.read_table(path)
    if table.column_names != ["document_bson"]:
        raise ValueError("Unexpected schema")
    return {BSON(raw).decode()["_id"]:raw for raw in table["document_bson"].to_pylist()}

def cleanup(db, path, expected, ids, approved=False):
    if not approved:
        raise PermissionError("Explicit approval required")
    archive = read_archive(path, expected)
    cutoff = datetime.utcnow()-timedelta(days=30)
    with db:
        db.execute("BEGIN IMMEDIATE")
        for key in ids:
            row = db.execute("SELECT raw FROM history WHERE id=?",(key,)).fetchone()
            if not row or key not in archive or row[0]!=archive[key]:
                raise ValueError("Missing or changed source")
            if BSON(row[0]).decode()["observed_at"] >= cutoff:
                raise ValueError("Retention violation")
            changed = db.execute("DELETE FROM history WHERE id=? AND raw=?",(key,archive[key])).rowcount
            if changed!=1:
                raise ValueError("Concurrent modification")
    return len(ids)

class CleanupLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"archive.parquet"
        self.db = sqlite3.connect(Path(self.tmp.name)/"synthetic.sqlite3")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE history(id TEXT PRIMARY KEY,raw BLOB)")
        self.old = BSON.encode({"_id":"old","observed_at":datetime.utcnow()-timedelta(days=45),"price":10})
        self.new = BSON.encode({"_id":"new","observed_at":datetime.utcnow()-timedelta(days=1),"price":20})
        self.db.executemany("INSERT INTO history VALUES (?,?)",[("old",self.old),("new",self.new)])
        self.db.commit()
        pq.write_table(pa.table({"document_bson":pa.array([self.old,self.new],type=pa.binary())}),self.path,compression="zstd")
        self.expected = digest(self.path.read_bytes())

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM history").fetchone()[0]

    def test_delete_restore(self):
        self.assertEqual(cleanup(self.db,self.path,self.expected,["old"],True),1)
        self.assertEqual(self.count(),1)
        raw = read_archive(self.path,self.expected)["old"]
        with self.db:
            self.db.execute("INSERT INTO history VALUES (?,?)",("old",raw))
        self.assertEqual(self.count(),2)
        self.assertEqual(self.db.execute("SELECT raw FROM history WHERE id='old'").fetchone()[0],self.old)

    def test_approval_required(self):
        with self.assertRaises(PermissionError):
            cleanup(self.db,self.path,self.expected,["old"])
        self.assertEqual(self.count(),2)

    def test_retention_and_batch_rollback(self):
        with self.assertRaises(ValueError):
            cleanup(self.db,self.path,self.expected,["old","new"],True)
        self.assertEqual(self.count(),2)

    def test_corrupt_archive(self):
        self.path.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            cleanup(self.db,self.path,self.expected,["old"],True)
        self.assertEqual(self.count(),2)

    def test_missing_archive(self):
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            cleanup(self.db,self.path,self.expected,["old"],True)
        self.assertEqual(self.count(),2)

    def test_changed_source(self):
        with self.db:
            self.db.execute("UPDATE history SET raw=? WHERE id='old'",(self.new,))
        with self.assertRaises(ValueError):
            cleanup(self.db,self.path,self.expected,["old"],True)
        self.assertEqual(self.count(),2)

if __name__=="__main__":
    unittest.main()
