import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import config

logger = logging.getLogger("DuplicateBot.DB")
MB = 1024 * 1024


class MongoDatabase:
    kind = "mongo"

    def __init__(self):
        self.client = None
        self.db = None
        self.media = None
        self.chats = None
        self.ok = False

    async def connect(self):
        from motor.motor_asyncio import AsyncIOMotorClient

        self.ok = False
        if self.client:
            self.client.close()
        self.client = AsyncIOMotorClient(config.MONGO_URI, serverSelectionTimeoutMS=10000, maxPoolSize=10)
        await self.client.admin.command("ping")
        self.db = self.client[config.DATABASE_NAME]
        self.media = self.db["media"]
        self.chats = self.db["chats"]
        await self._indexes()
        if config.DROP_LEGACY_DATA:
            await self._drop_legacy()
        self.ok = True
        logger.info("✅ Connected to MongoDB")

    async def _indexes(self):
        from pymongo.errors import OperationFailure

        await self.media.create_index([("c", 1), ("h", 1)], name="chat_hash")
        for keys, name, field in (([("c", 1), ("k", 1), ("d", 1)], "chat_kind_dur", "d"),
                                  ([("c", 1), ("b", 1)], "chat_picture", "b"),
                                  ([("c", 1), ("n", 1)], "chat_title", "n")):
            try:
                await self.media.create_index(keys, name=name, partialFilterExpression={field: {"$exists": True}})
            except OperationFailure:
                await self.media.create_index(keys, name=name, sparse=True)
        ttl = max(1, config.RECORD_TTL_DAYS) * 86400
        try:
            await self.media.create_index([("t", 1)], expireAfterSeconds=ttl, name="t_ttl")
        except OperationFailure:
            await self.db.command({"collMod": "media", "index": {"name": "t_ttl", "expireAfterSeconds": ttl}})
        await self.chats.create_index([("chat_id", 1)], unique=True, name="chat_id")
        await self.chats.create_index([("owner_id", 1)], name="owner")

    async def _drop_legacy(self):
        names = await self.db.list_collection_names()
        if "monitored_chats" in names:
            async for d in self.db["monitored_chats"].find({}):
                await self.register_chat(d.get("chat_id"), d.get("title", "Untitled"), d.get("type", "group"), 0)
        for n in ("media_hashes", "bot_stats", "deletion_log", "monitored_chats"):
            if n in names:
                await self.db.drop_collection(n)
                logger.info(f"🧹 Dropped legacy collection: {n}")

    async def register_chat(self, chat_id: int, title: str, ctype: str, owner_id: int = 0):
        sets: Dict[str, Any] = {"title": title, "type": ctype}
        on_insert: Dict[str, Any] = {"deleted": 0, "added": datetime.utcnow()}
        if owner_id:
            sets["owner_id"] = owner_id
        else:
            on_insert["owner_id"] = 0
        await self.chats.update_one({"chat_id": chat_id}, {"$set": sets, "$setOnInsert": on_insert}, upsert=True)

    async def claim_chat(self, chat_id: int, user_id: int):
        await self.chats.update_one({"chat_id": chat_id, "owner_id": 0}, {"$set": {"owner_id": user_id}})

    async def get_chat(self, chat_id: int) -> Optional[Dict[str, Any]]:
        return await self.chats.find_one({"chat_id": chat_id})

    async def chats_of_owner(self, owner_id: int, skip: int, limit: int) -> Tuple[List[Dict[str, Any]], int]:
        q = {"owner_id": owner_id}
        total = await self.chats.count_documents(q)
        docs = await self.chats.find(q).sort("added", -1).skip(skip).limit(limit).to_list(limit)
        return docs, total

    async def remove_chat(self, chat_id: int):
        await self.chats.delete_one({"chat_id": chat_id})
        await self.wipe_records(chat_id)

    async def add_deleted(self, chat_id: int, n: int, freed: int = 0):
        if n > 0:
            await self.chats.update_one({"chat_id": chat_id}, {"$inc": {"deleted": n, "freed": int(freed)}})

    async def settings(self, chat_id: int) -> Dict[str, Any]:
        doc = await self.chats.find_one({"chat_id": chat_id}, {"keep": 1, "similar": 1}) or {}
        return {
            "keep": doc.get("keep") or config.KEEP_POLICY,
            "similar": doc.get("similar", config.MATCH_QUALITY_VARIANTS),
        }

    async def set_setting(self, chat_id: int, key: str, value: Any):
        if key in ("keep", "similar"):
            await self.chats.update_one({"chat_id": chat_id}, {"$set": {key: value}})

    async def mark_clean(self, chat_id: int, deleted: int):
        await self.chats.update_one(
            {"chat_id": chat_id}, {"$set": {"last_clean": datetime.utcnow(), "last_clean_deleted": deleted}}
        )

    async def find_match(self, chat_id: int, hashes: List[int]) -> Optional[Dict[str, Any]]:
        if not hashes:
            return None
        return await self.media.find_one({"c": chat_id, "h": {"$in": hashes}})

    async def find_variants(self, chat_id: int, fields: Dict[str, Any], limit: int = 40) -> List[Dict[str, Any]]:
        k = fields.get("k")
        ors: List[Dict[str, Any]] = []
        if k in ("v", "g") and fields.get("d"):
            d = fields["d"]
            ors.append({"k": k, "d": {"$gte": d - 5, "$lte": d + 5}})
        if k == "p" and fields.get("b"):
            ors.append({"k": "p", "b": {"$in": fields["b"]}})
        if k in ("a", "d") and fields.get("n"):
            ors.append({"k": k, "n": fields["n"]})
        if not ors:
            return []
        q = {"c": chat_id, "$or": ors} if len(ors) > 1 else {"c": chat_id, **ors[0]}
        return await self.media.find(q).sort("t", -1).limit(limit).to_list(limit)

    async def save(self, chat_id: int, message_id: int, hashes: List[int], extra: Optional[Dict[str, Any]] = None):
        doc = {"c": chat_id, "m": message_id, "h": hashes, "t": datetime.utcnow()}
        if extra:
            doc.update(extra)
        await self.media.insert_one(doc)

    async def add_hashes(self, record_id, hashes: List[int]):
        if hashes:
            await self.media.update_one({"_id": record_id}, {"$addToSet": {"h": {"$each": hashes}},
                                                             "$set": {"t": datetime.utcnow()}})
            await self.media.update_one({"_id": record_id}, {"$push": {"h": {"$each": [], "$slice": -24}}})

    async def replace_record(self, record_id, message_id: int, hashes: List[int], extra: Dict[str, Any]):
        from pymongo import ReturnDocument

        old = await self.media.find_one_and_update(
            {"_id": record_id},
            {"$set": {"m": message_id, "t": datetime.utcnow(), **extra}},
            return_document=ReturnDocument.BEFORE,
        )
        stale = [f for f in ("d", "wd", "ht", "s", "p", "b", "n", "x", "tf", "tu") if old and f in old and f not in extra]
        if stale:
            await self.media.update_one({"_id": record_id}, {"$unset": {f: "" for f in stale}})
        await self.add_hashes(record_id, hashes)

    async def delete_record(self, record_id):
        await self.media.delete_one({"_id": record_id})

    async def touch(self, record_id):
        await self.media.update_one({"_id": record_id}, {"$set": {"t": datetime.utcnow()}})

    async def records_of(self, chat_id: int, message_id: int) -> List[Dict[str, Any]]:
        return await self.media.find({"c": chat_id, "m": message_id}).to_list(10)

    async def delete_records_of(self, chat_id: int, message_id: int):
        await self.media.delete_many({"c": chat_id, "m": message_id})

    async def set_picture(self, record_id, value: int, buckets: Optional[List[int]] = None):
        fields: Dict[str, Any] = {"p": value}
        if buckets:
            fields["b"] = buckets
        await self.media.update_one({"_id": record_id}, {"$set": fields, "$unset": {"tf": "", "tu": ""}})

    async def seed(self, chat_id: int, docs: List[Dict[str, Any]]) -> int:
        if not docs:
            return 0
        existing = set(await self.media.distinct("m", {"c": chat_id}))
        docs = [d for d in docs if d["m"] not in existing]
        docs.sort(key=lambda d: d["m"], reverse=True)
        docs = docs[: max(0, config.MAX_RECORDS_PER_CHAT - len(existing))]
        for i in range(0, len(docs), 1000):
            await self.media.insert_many(docs[i:i + 1000], ordered=False)
        return len(docs)

    async def wipe_records(self, chat_id: int) -> int:
        res = await self.media.delete_many({"c": chat_id})
        return res.deleted_count

    async def count_records(self, chat_id: int) -> int:
        return await self.media.count_documents({"c": chat_id})

    async def trim_chat(self, chat_id: int, keep: int):
        total = await self.count_records(chat_id)
        if total <= keep:
            return
        docs = await self.media.find({"c": chat_id}, {"_id": 1}).sort("t", 1).limit(total - keep).to_list(total - keep)
        await self.media.delete_many({"_id": {"$in": [d["_id"] for d in docs]}})

    async def owner_stats(self, owner_id: int) -> Dict[str, int]:
        cur = self.chats.aggregate([
            {"$match": {"owner_id": owner_id}},
            {"$group": {"_id": None, "chats": {"$sum": 1}, "deleted": {"$sum": "$deleted"},
                        "freed": {"$sum": "$freed"}}},
        ])
        rows = await cur.to_list(1)
        return rows[0] if rows else {"chats": 0, "deleted": 0, "freed": 0}

    async def global_stats(self) -> Dict[str, Any]:
        cur = self.chats.aggregate([{"$group": {"_id": None, "chats": {"$sum": 1}, "deleted": {"$sum": "$deleted"},
                                                "owners": {"$addToSet": "$owner_id"}}}])
        rows = await cur.to_list(1)
        r = rows[0] if rows else {"chats": 0, "deleted": 0, "owners": []}
        return {
            "chats": r["chats"],
            "deleted": r["deleted"],
            "users": len([o for o in r["owners"] if o]),
            "records": await self.media.estimated_document_count(),
            "size_mb": await self.size_mb(),
        }

    async def size_mb(self) -> float:
        try:
            s = await self.db.command("dbStats")
            return round((s.get("dataSize", 0) + s.get("indexSize", 0)) / MB, 1)
        except Exception:
            return -1.0

    async def enforce_limit(self):
        for _ in range(6):
            size = await self.size_mb()
            if size < 0 or size <= config.DB_SOFT_LIMIT_MB:
                return
            total = await self.media.estimated_document_count()
            n = max(1000, total // 5)
            docs = await self.media.find({}, {"_id": 1}).sort("t", 1).limit(n).to_list(n)
            if not docs:
                return
            await self.media.delete_many({"_id": {"$in": [d["_id"] for d in docs]}})
            logger.warning(f"DB at {size} MB (> {config.DB_SOFT_LIMIT_MB}); purged {len(docs)} oldest records")


def _create():
    if config.MONGO_URI:
        return MongoDatabase()
    from sqlite_db import SqliteDatabase
    return SqliteDatabase(config.DB_PATH)


db = _create()
