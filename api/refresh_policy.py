from datetime import timedelta
from pydantic import BaseModel, Field, model_validator
from api.popularity import normalize_query, day_start


class RefreshPolicy(BaseModel):
    priority_boost_seconds: int = Field(21600, ge=0, le=86400)
    trending_count: int = Field(100, ge=1)
    popular_count: int = Field(30, ge=1)
    frequent_count: int = Field(10, ge=1)
    trending_seconds: int = Field(600, ge=300, le=86400)
    popular_seconds: int = Field(900, ge=300, le=86400)
    frequent_seconds: int = Field(1800, ge=300, le=86400)
    normal_seconds: int = Field(3600, ge=300, le=86400)
    low_seconds: int = Field(21600, ge=300, le=86400)

    @model_validator(mode="after")
    def ordered(self):
        if not self.trending_count > self.popular_count > self.frequent_count:
            raise ValueError("Demand thresholds must descend")
        if not self.trending_seconds <= self.popular_seconds <= self.frequent_seconds <= self.normal_seconds <= self.low_seconds:
            raise ValueError("Refresh intervals must ascend")
        return self

    def interval(self, count):
        if count >= self.trending_count:
            return self.trending_seconds
        if count >= self.popular_count:
            return self.popular_seconds
        if count >= self.frequent_count:
            return self.frequent_seconds
        return self.normal_seconds if count else self.low_seconds


async def eligible_snapshots(db, policy, now, limit):
    # Join daily counters at the exact location, then filter by demand interval.
    day = day_start(now)
    minimum = policy.trending_seconds
    cursor = await db.search_snapshots.aggregate([
        {"$match": {"$and": [{"$or": [{"refresh_deferred_until": {"$exists": False}}, {"refresh_deferred_until": {"$lte": now}}]}], "observed_at": {"$lte": now - timedelta(seconds=minimum)},
                    "$or": [{"refresh_attempted_at": {"$exists": False}},
                            {"refresh_attempted_at": {"$lte": now - timedelta(seconds=minimum)}}]}},
        {"$lookup": {"from": "search_popularity", "let": {
            "q": {"$reduce": {"input": {"$regexFindAll": {"input": "$query_key", "regex": r"\S+"}}, "initialValue": "", "in": {"$concat": ["$$value", {"$cond": [{"$eq": ["$$value", ""]}, "", " "]}, "$$this.match"]}}}, "p": "$pin", "a": "$lat", "o": "$lon"},
            "pipeline": [{"$match": {"day": {"$gte": day - timedelta(days=6), "$lte": day},
                "$expr": {"$and": [{"$eq": ["$query_key", "$$q"]}, {"$eq": ["$pin", "$$p"]},
                                   {"$eq": ["$lat", "$$a"]}, {"$eq": ["$lon", "$$o"]}]}}},
                {"$group": {"_id": None, "count": {"$sum": "$search_count"}}}], "as": "demand"}},
        {"$set": {"search_count": {"$ifNull": [{"$arrayElemAt": ["$demand.count", 0]}, 0]}}},
        {"$set": {"interval": {"$switch": {"branches": [
            {"case": {"$gte": ["$search_count", policy.trending_count]}, "then": policy.trending_seconds},
            {"case": {"$gte": ["$search_count", policy.popular_count]}, "then": policy.popular_seconds},
            {"case": {"$gte": ["$search_count", policy.frequent_count]}, "then": policy.frequent_seconds},
            {"case": {"$gt": ["$search_count", 0]}, "then": policy.normal_seconds}],
            "default": policy.low_seconds}}}},
        {"$set": {"due_at": {"$add": [{"$max": ["$observed_at", {"$ifNull": ["$refresh_attempted_at", "$observed_at"]}]}, {"$multiply": ["$interval", 1000]}]}}},
        {"$match": {"due_at": {"$lte": now}}},
        {"$set": {"priority_due_at": {"$subtract": ["$due_at", {"$multiply": [1000, policy.priority_boost_seconds, {"$min": [1, {"$divide": ["$search_count", policy.trending_count]}]}]}]}}},
        {"$sort": {"priority_due_at": 1, "due_at": 1, "_id": 1}},
        {"$limit": limit},
        {"$project": {"response": 0, "demand": 0}},
    ])
    return await cursor.to_list(length=limit)
