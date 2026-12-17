import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

from api.refresh_policy import RefreshPolicy, eligible_snapshots


def test_refresh_lookup_uses_reduce_variables():
    db = MagicMock()
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[])
    db.search_snapshots.aggregate = AsyncMock(return_value=cursor)
    now = datetime(2026, 12, 17, 14, tzinfo=timezone.utc)
    asyncio.run(eligible_snapshots(db, RefreshPolicy(), now, 20))
    pipeline = db.search_snapshots.aggregate.call_args.args[0]
    lookup = next(stage["$lookup"] for stage in pipeline if "$lookup" in stage)
    reduce = lookup["let"]["q"]["$reduce"]
    assert reduce["in"]["$concat"] == [
        "$$value",
        {"$cond": [{"$eq": ["$$value", ""]}, "", " "]},
        "$$this.match",
    ]
    assert lookup["let"]["p"] == "$pin"
    assert lookup["let"]["a"] == "$lat"
    assert lookup["let"]["o"] == "$lon"


def test_refresh_priority_is_applied_only_to_due_snapshots():
    db = MagicMock()
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[])
    db.search_snapshots.aggregate = AsyncMock(return_value=cursor)
    now = datetime(2026, 12, 17, 14, tzinfo=timezone.utc)
    asyncio.run(eligible_snapshots(db, RefreshPolicy(), now, 20))
    pipeline = db.search_snapshots.aggregate.call_args.args[0]
    due_index = pipeline.index({"$match": {"due_at": {"$lte": now}}})
    priority_index = next(i for i, stage in enumerate(pipeline)
                          if "priority_due_at" in stage.get("$set", {}))
    assert due_index < priority_index
    assert pipeline[priority_index + 1] == {
        "$sort": {"priority_due_at": 1, "due_at": 1, "_id": 1}
    }
    assert pipeline[priority_index + 2] == {"$limit": 20}
