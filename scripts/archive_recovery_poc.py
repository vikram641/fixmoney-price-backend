"""Local fault-injection model, not a production Drive worker."""
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

PAYLOAD = b"synthetic archive recovery fixture"
KEY = hashlib.sha256(PAYLOAD).hexdigest()

class Interrupted(Exception):
    pass

def attempt(root, fault=None):
    # SQLite serializes local competing attempts; remote operations are modeled by files.
    with closing(sqlite3.connect(root / "manifest.db", timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS manifests (key TEXT PRIMARY KEY, digest TEXT NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        remote = root / KEY
        partial = root / (KEY + ".partial")
        if not remote.exists():
            partial.write_bytes(PAYLOAD[:5])
            if fault == "upload":
                raise Interrupted("partial upload")
            partial.write_bytes(PAYLOAD)
            partial.replace(remote)
        if fault == "after_upload":
            raise Interrupted("worker stopped after upload")
        if hashlib.sha256(remote.read_bytes()).hexdigest() != KEY:
            raise ValueError("checksum mismatch")
        if fault == "manifest":
            raise Interrupted("manifest unavailable")
        db.execute("INSERT OR IGNORE INTO manifests VALUES (?, ?)", (KEY, KEY))
        if fault == "before_commit":
            raise Interrupted("transaction interrupted")
    return eligible(root)

def eligible(root):
    remote = root / KEY
    if not remote.exists() or hashlib.sha256(remote.read_bytes()).hexdigest() != KEY:
        return False
    with closing(sqlite3.connect(root / "manifest.db")) as db, db:
        return db.execute("SELECT digest FROM manifests WHERE key=?", (KEY,)).fetchone() == (KEY,)

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def check_retry(self, fault):
        with self.assertRaises(Interrupted):
            attempt(self.root, fault)
        self.assertFalse(eligible(self.root))
        self.assertTrue(attempt(self.root))
        self.assertTrue(attempt(self.root))
        with closing(sqlite3.connect(self.root / "manifest.db")) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM manifests").fetchone()[0], 1)

    def test_interrupted_upload(self):
        self.check_retry("upload")

    def test_crash_after_upload(self):
        self.check_retry("after_upload")

    def test_manifest_failure(self):
        self.check_retry("manifest")

    def test_uncommitted_manifest(self):
        self.check_retry("before_commit")

    def test_corrupt_archive(self):
        self.assertTrue(attempt(self.root))
        (self.root / KEY).write_bytes(b"corrupt")
        self.assertFalse(eligible(self.root))
        with self.assertRaises(ValueError):
            attempt(self.root)

    def test_concurrent_local_attempts(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: attempt(self.root), range(8)))
        self.assertTrue(all(results))
        with closing(sqlite3.connect(self.root / "manifest.db")) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM manifests").fetchone()[0], 1)
        self.assertEqual(len(list(self.root.glob(KEY))), 1)

if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RecoveryTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(json.dumps({"status": "COMPLETE" if result.wasSuccessful() else "FAILED",
                      "tests": result.testsRun, "failures": len(result.failures),
                      "errors": len(result.errors), "mode": "local simulation",
                      "remote_drive_tested": False, "source_deletion_performed": False}, indent=2))
    raise SystemExit(0 if result.wasSuccessful() else 1)
