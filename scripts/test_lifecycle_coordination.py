"""Local integration harness; synthetic actions only, no production access."""
import uuid
import unittest
from pymongo import MongoClient
from scripts.test_mongo_cleanup_coordination import Coordination, URI

def coordinated_run(coord, actions, owner=None):
    owner = owner or uuid.uuid4().hex
    if not coord.acquire(owner):
        return {"status":"BLOCKED","reason":"LOCK_HELD"}
    operation = uuid.uuid4().hex
    coord.begin(owner, operation)
    try:
        for action in actions:
            outcome = action()
            if outcome.get("status") != "COMPLETE" or outcome.get("truncated"):
                coord.finish(owner, operation, "FAILED")
                coord.release(owner)
                return {"status":"BLOCKED","operation":operation}
    except Exception:
        coord.finish(owner, operation, "FAILED")
        coord.release(owner)
        return {"status":"BLOCKED","operation":operation}
    # BaseException or process termination deliberately leaves ownership
    # and PREPARED audit intact; never automatically steal the lock.
    coord.finish(owner, operation, "COMPLETE")
    coord.release(owner)
    return {"status":"COMPLETE","operation":operation}

def inspect_interruption(coord):
    lock = coord.locks.find_one({"_id":"cleanup"})
    if not lock:
        return {"status":"IDLE"}
    pending = list(coord.audit.find({"owner":lock["owner"],"status":"PREPARED"},{"_id":1}))
    return {"status":"LOCK_HELD","owner":lock["owner"],
            "pending_operations":[x["_id"] for x in pending],
            "automatic_takeover":False}

class LifecycleCoordinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MongoClient(URI,serverSelectionTimeoutMS=3000)
        cls.addClassCleanup(cls.client.close)
        cls.client.admin.command("ping")

    def setUp(self):
        name = "fixmoney_lifecycle_test_"+uuid.uuid4().hex
        self.addCleanup(self.client.drop_database,name)
        self.coord = Coordination(self.client[name])

    def test_success(self):
        calls=[]
        result=coordinated_run(self.coord,[lambda: calls.append(i) or {"status":"COMPLETE"} for i in []]+[lambda: calls.append("scheduler") or {"status":"COMPLETE"},lambda: calls.append("recovery") or {"status":"COMPLETE"},lambda: calls.append("report") or {"status":"COMPLETE"}])
        self.assertEqual(calls,["scheduler","recovery","report"])
        self.assertEqual(result["status"],"COMPLETE")
        self.assertEqual(inspect_interruption(self.coord)["status"],"IDLE")

    def test_failure_stops_later_stages(self):
        calls=[]
        result=coordinated_run(self.coord,[lambda: {"status":"BLOCKED"},lambda: calls.append(1)])
        self.assertEqual(calls,[])
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(self.coord.audit.find_one({"_id":result["operation"]})["status"],"FAILED")

    def test_truncation_blocks(self):
        result=coordinated_run(self.coord,[lambda: {"status":"COMPLETE","truncated":True}])
        self.assertEqual(result["status"],"BLOCKED")

    def test_interrupt_preserves_lock(self):
        def interrupt():
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            coordinated_run(self.coord,[interrupt],owner="interrupted")
        state=inspect_interruption(self.coord)
        self.assertEqual(state["owner"],"interrupted")
        self.assertEqual(len(state["pending_operations"]),1)
        self.assertEqual(coordinated_run(self.coord,[])["status"],"BLOCKED")

    def test_existing_lock_prevents_actions(self):
        self.coord.acquire("other")
        calls=[]
        self.assertEqual(coordinated_run(self.coord,[lambda: calls.append(1)])["status"],"BLOCKED")
        self.assertEqual(calls,[])

if __name__=="__main__":
    unittest.main()
