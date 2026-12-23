import unittest
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from api.platform_browse import encode_cursor, decode_cursor, card, signature

class BrowseTests(unittest.TestCase):
    def test_cursor_roundtrip(self):
        row = {"price": 27.5, "_id": "a" * 64}
        self.assertEqual(decode_cursor(encode_cursor("scope", row), "scope"), (27.5, row["_id"]))

    def test_cursor_scope(self):
        with self.assertRaises(HTTPException):
            decode_cursor(encode_cursor("blinkit", {"price": 27, "_id": "a"*64}), "zepto")

    def test_invalid_cursor(self):
        for token in ("bad", "!!!!", encode_cursor("scope", {"price": -1, "_id": "a"*64})):
            with self.assertRaises(HTTPException):
                decode_cursor(token, "scope")

    def test_stale_card(self):
        now = datetime.now(timezone.utc)
        listing = {"_id": "a"*64, "name": "Milk", "platform": "blinkit"}
        row = {"price": 27, "in_stock": True, "observed_at": now-timedelta(hours=1)}
        self.assertTrue(card(listing, row, now)["stale"])
        row["observed_at"] = now
        self.assertFalse(card(listing, row, now)["stale"])
        row["observed_at"] = now+timedelta(seconds=1)
        self.assertTrue(card(listing, row, now)["stale"])

    def test_unresolved_identity(self):
        self.assertIsNone(signature({"name": "Milk"}))

if __name__ == "__main__":
    unittest.main()
