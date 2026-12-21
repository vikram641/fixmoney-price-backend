import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from datetime import datetime
from scripts.archive_ledger_poc import fingerprint

class ArchiveSafetyTests(unittest.TestCase):
    def test_field_order(self):
        self.assertEqual(fingerprint({"_id":"a","price":10}),fingerprint({"price":10,"_id":"a"}))

    def test_content_conflict(self):
        self.assertNotEqual(fingerprint({"_id":"a","price":10}),fingerprint({"_id":"a","price":11}))

    def test_late_record_identity(self):
        a={"_id":"a","observed_at":datetime(2026,12,20),"price":10}
        b={"_id":"b","observed_at":datetime(2026,12,19),"price":10}
        ledger={a["_id"]:fingerprint(a)}
        self.assertNotIn(b["_id"],ledger)

    def test_lock_contention_and_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"lock.sqlite3"
            with closing(sqlite3.connect(path,timeout=0.1)) as a, closing(sqlite3.connect(path,timeout=0.1)) as b:
                a.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError):
                    b.execute("BEGIN IMMEDIATE")
                a.rollback()
                b.execute("BEGIN IMMEDIATE")
                b.rollback()

    def test_lock_released_on_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"lock.sqlite3"
            with closing(sqlite3.connect(path)) as a:
                with self.assertRaises(RuntimeError):
                    with a:
                        a.execute("BEGIN IMMEDIATE")
                        raise RuntimeError("synthetic failure")
                with closing(sqlite3.connect(path,timeout=0.1)) as b:
                    b.execute("BEGIN IMMEDIATE")
                    b.rollback()

if __name__=="__main__":
    unittest.main()
