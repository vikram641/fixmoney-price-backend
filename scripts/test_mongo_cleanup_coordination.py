"""Local-only coordination prototype. No production settings or price history access."""
import unittest
import uuid
from datetime import datetime, timezone
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern

URI = "mongodb://127.0.0.1:27018/?directConnection=true"

class Coordination:
    """Non-expiring exclusive ownership; crashed owners require manual recovery."""
    def __init__(self, db):
        self.locks = db.get_collection("locks",write_concern=WriteConcern(w=1,j=True))
        self.audit = db.get_collection("audit",write_concern=WriteConcern(w=1,j=True))

    def acquire(self, owner):
        try:
            self.locks.insert_one({"_id":"cleanup","owner":owner,"created_at":datetime.now(timezone.utc)})
            return True
        except DuplicateKeyError:
            return False

    def release(self, owner):
        return self.locks.delete_one({"_id":"cleanup","owner":owner}).deleted_count == 1

    def begin(self, owner, operation):
        if not self.locks.find_one({"_id":"cleanup","owner":owner}):
            raise PermissionError("Not lock owner")
        self.audit.insert_one({"_id":operation,"owner":owner,"status":"PREPARED",
                               "created_at":datetime.now(timezone.utc)})

    def finish(self, owner, operation, status):
        if status not in ("COMPLETE","FAILED"):
            raise ValueError("Invalid terminal status")
        if not self.locks.find_one({"_id":"cleanup","owner":owner}):
            raise PermissionError("Not lock owner")
        result = self.audit.update_one({"_id":operation,"owner":owner,"status":"PREPARED"},
                                       {"$set":{"status":status,"finished_at":datetime.now(timezone.utc)}})
        if result.modified_count != 1:
            raise ValueError("Invalid audit transition")

class CoordinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MongoClient(URI,serverSelectionTimeoutMS=3000)
        cls.addClassCleanup(cls.client.close)
        cls.client.admin.command("ping")

    def setUp(self):
        name = "fixmoney_coordination_test_"+uuid.uuid4().hex
        self.addCleanup(self.client.drop_database,name)
        self.db = self.client[name]
        self.a = Coordination(self.db)
        self.other = MongoClient(URI,serverSelectionTimeoutMS=3000)
        self.addCleanup(self.other.close)
        self.b = Coordination(self.other[name])

    def test_exclusive_ownership(self):
        self.assertTrue(self.a.acquire("a"))
        self.assertFalse(self.b.acquire("b"))
        self.assertTrue(self.a.release("a"))
        self.assertTrue(self.b.acquire("b"))

    def test_wrong_owner_cannot_release(self):
        self.assertTrue(self.a.acquire("a"))
        self.assertFalse(self.b.release("b"))
        self.assertFalse(self.b.acquire("b"))

    def test_interrupted_owner_blocks_takeover(self):
        self.assertTrue(self.a.acquire("a"))
        self.a.begin("a","operation")
        self.assertFalse(self.b.acquire("b"))
        self.assertEqual(self.b.audit.find_one({"_id":"operation"})["status"],"PREPARED")

    def test_audit_completion(self):
        self.assertTrue(self.a.acquire("a"))
        self.a.begin("a","operation")
        self.a.finish("a","operation","COMPLETE")
        self.assertEqual(self.b.audit.find_one({"_id":"operation"})["status"],"COMPLETE")
        with self.assertRaises(ValueError):
            self.a.finish("a","operation","FAILED")

    def test_non_owner_cannot_prepare(self):
        self.assertTrue(self.a.acquire("a"))
        with self.assertRaises(PermissionError):
            self.b.begin("b","operation")
        self.assertEqual(self.a.audit.count_documents({}),0)

    def test_duplicate_operation_rejected(self):
        self.assertTrue(self.a.acquire("a"))
        self.a.begin("a","operation")
        with self.assertRaises(DuplicateKeyError):
            self.a.begin("a","operation")

if __name__=="__main__":
    unittest.main()
