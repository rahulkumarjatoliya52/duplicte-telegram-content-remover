import logging
import os
import sqlite3
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import config

logger = logging.getLogger("DuplicateBot.DB")
MB = 1024 * 1024
FIELDS = ("k", "d", "wd", "ht", "s", "p", "n", "x", "tf", "tu")
MAX_HASHES = 24

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    chat_id INTEGER PRIMARY KEY,
    title TEXT,
    type TEXT,
    owner_id INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    freed INTEGER NOT NULL DEFAULT 0,
    added TEXT,
    last_clean TEXT,
    last_clean_deleted INTEGER,
    keep TEXT,
    similar INTEGER
);
CREATE INDEX IF NOT EXISTS chats_owner ON chats(owner_id);

CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    c INTEGER NOT NULL,
    m INTEGER NOT NULL,
    t REAL NOT NULL,
    k TEXT, d INTEGER, wd INTEGER, ht INTEGER, s INTEGER,
    p INTEGER, n INTEGER, x TEXT, tf TEXT, tu TEXT
);
CREATE INDEX IF NOT EXISTS media_cm ON media(c, m);
CREATE INDEX IF NOT EXISTS media_ckd ON media(c, k, d);
CREATE INDEX IF NOT EXISTS media_cn ON media(c, n);
CREATE INDEX IF NOT EXISTS media_t ON media(t);

CREATE TABLE IF NOT EXISTS media_hash (
    id INTEGER PRIMARY KEY,
    rid INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    c INTEGER NOT NULL,
    h INTEGER NOT NULL,
    UNIQUE (rid, h)
);
CREATE INDEX IF NOT EXISTS media_hash_ch ON media_hash(c, h);

CREATE TABLE IF NOT EXISTS media_bucket (
    rid INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    c INTEGER NOT NULL,
    b INTEGER NOT NULL,
    PRIMARY KEY (rid, b)
);
CREATE INDEX IF NOT EXISTS media_bucket_cb ON media_bucket(c, b);
"""


def _ts(dt: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(dt) if dt else None


def _qs(n: int) -> str:
    return ",".join("?" * n)


class SqliteDatabase:
    kind = "sqlite"

    def __init__(self, path: str):
        self.path = path
        self.conn: Optional[sqlite3.Connection] = None
        self.ok = False

    async def connect(self):
        self.ok = False
        if self.conn:
            self.conn.close()
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._expire()
        self.ok = True
        logger.info(f"✅ Using SQLite database {self.path}")

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
        self.ok = False

    def changes(self) -> int:
        return self.conn.total_changes if self.conn else 0

    def dump(self) -> bytes:
        tmp = f"{self.path}.snapshot"
        if os.path.exists(tmp):
            os.remove(tmp)
        dest = sqlite3.connect(tmp)
        try:
            self.conn.backup(dest)
        finally:
            dest.close()
        with open(tmp, "rb") as f:
            data = f.read()
        os.remove(tmp)
        return data

    def _x(self, sql: str, args: Iterable = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, tuple(args))

    def _expire(self):
        cutoff = time.time() - max(1, config.RECORD_TTL_DAYS) * 86400
        with self.conn:
            self._x("DELETE FROM media WHERE t < ?", (cutoff,))

    # chats

    def _chat(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        doc = dict(row)
        doc["added"] = _ts(doc.get("added"))
        doc["last_clean"] = _ts(doc.get("last_clean"))
        for key in ("last_clean", "last_clean_deleted", "keep", "similar"):
            if doc.get(key) is None:
                doc.pop(key, None)
        if "similar" in doc:
            doc["similar"] = bool(doc["similar"])
        return doc

    async def register_chat(self, chat_id: int, title: str, ctype: str, owner_id: int = 0):
        with self.conn:
            self._x("INSERT INTO chats (chat_id, title, type, owner_id, added) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title, type = excluded.type",
                    (chat_id, title, ctype, owner_id, datetime.utcnow().isoformat()))
            if owner_id:
                self._x("UPDATE chats SET owner_id = ? WHERE chat_id = ?", (owner_id, chat_id))

    async def claim_chat(self, chat_id: int, user_id: int):
        with self.conn:
            self._x("UPDATE chats SET owner_id = ? WHERE chat_id = ? AND owner_id = 0", (user_id, chat_id))

    async def get_chat(self, chat_id: int) -> Optional[Dict[str, Any]]:
        return self._chat(self._x("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone())

    async def chats_of_owner(self, owner_id: int, skip: int, limit: int) -> Tuple[List[Dict[str, Any]], int]:
        total = self._x("SELECT COUNT(*) FROM chats WHERE owner_id = ?", (owner_id,)).fetchone()[0]
        rows = self._x("SELECT * FROM chats WHERE owner_id = ? ORDER BY added DESC LIMIT ? OFFSET ?",
                       (owner_id, limit, skip)).fetchall()
        return [self._chat(r) for r in rows], total

    async def remove_chat(self, chat_id: int):
        with self.conn:
            self._x("DELETE FROM chats WHERE chat_id = ?", (chat_id,))
        await self.wipe_records(chat_id)

    async def add_deleted(self, chat_id: int, n: int, freed: int = 0):
        if n > 0:
            with self.conn:
                self._x("UPDATE chats SET deleted = deleted + ?, freed = freed + ? WHERE chat_id = ?",
                        (n, int(freed), chat_id))

    async def settings(self, chat_id: int) -> Dict[str, Any]:
        doc = await self.get_chat(chat_id) or {}
        return {
            "keep": doc.get("keep") or config.KEEP_POLICY,
            "similar": doc.get("similar", config.MATCH_QUALITY_VARIANTS),
        }

    async def set_setting(self, chat_id: int, key: str, value: Any):
        if key == "keep":
            with self.conn:
                self._x("UPDATE chats SET keep = ? WHERE chat_id = ?", (value, chat_id))
        elif key == "similar":
            with self.conn:
                self._x("UPDATE chats SET similar = ? WHERE chat_id = ?", (int(bool(value)), chat_id))

    async def mark_clean(self, chat_id: int, deleted: int):
        with self.conn:
            self._x("UPDATE chats SET last_clean = ?, last_clean_deleted = ? WHERE chat_id = ?",
                    (datetime.utcnow().isoformat(), deleted, chat_id))

    # media records

    def _load(self, ids: List[int], limit: int = 0) -> List[Dict[str, Any]]:
        if not ids:
            return []
        sql = f"SELECT * FROM media WHERE id IN ({_qs(len(ids))}) ORDER BY t DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        docs = []
        for row in self._x(sql, ids).fetchall():
            doc = {"_id": row["id"], "c": row["c"], "m": row["m"], "t": row["t"]}
            for f in FIELDS:
                if row[f] is not None:
                    doc[f] = row[f]
            doc["h"] = [r[0] for r in self._x("SELECT h FROM media_hash WHERE rid = ? ORDER BY id", (row["id"],))]
            buckets = [r[0] for r in self._x("SELECT b FROM media_bucket WHERE rid = ?", (row["id"],))]
            if buckets:
                doc["b"] = buckets
            docs.append(doc)
        return docs

    def _insert(self, doc: Dict[str, Any]) -> int:
        cols = ["c", "m", "t"] + [f for f in FIELDS if doc.get(f) is not None]
        vals = [doc["c"], doc["m"], time.time()] + [doc[f] for f in cols[3:]]
        rid = self._x(f"INSERT INTO media ({','.join(cols)}) VALUES ({_qs(len(cols))})", vals).lastrowid
        self._add_hashes(rid, doc["c"], doc.get("h") or [])
        for b in doc.get("b") or []:
            self._x("INSERT OR IGNORE INTO media_bucket (rid, c, b) VALUES (?, ?, ?)", (rid, doc["c"], b))
        return rid

    def _add_hashes(self, rid: int, chat_id: int, hashes: List[int]):
        for h in hashes:
            self._x("INSERT OR IGNORE INTO media_hash (rid, c, h) VALUES (?, ?, ?)", (rid, chat_id, h))
        self._x("DELETE FROM media_hash WHERE rid = ? AND id NOT IN "
                "(SELECT id FROM media_hash WHERE rid = ? ORDER BY id DESC LIMIT ?)", (rid, rid, MAX_HASHES))

    async def find_match(self, chat_id: int, hashes: List[int]) -> Optional[Dict[str, Any]]:
        if not hashes:
            return None
        row = self._x(f"SELECT rid FROM media_hash WHERE c = ? AND h IN ({_qs(len(hashes))}) LIMIT 1",
                      [chat_id, *hashes]).fetchone()
        docs = self._load([row[0]]) if row else []
        return docs[0] if docs else None

    async def find_variants(self, chat_id: int, fields: Dict[str, Any], limit: int = 40) -> List[Dict[str, Any]]:
        k = fields.get("k")
        ids: set = set()
        if k in ("v", "g") and fields.get("d"):
            d = fields["d"]
            ids |= {r[0] for r in self._x("SELECT id FROM media WHERE c = ? AND k = ? AND d BETWEEN ? AND ?",
                                          (chat_id, k, d - 5, d + 5))}
        if k == "p" and fields.get("b"):
            b = fields["b"]
            ids |= {r[0] for r in self._x(
                f"SELECT DISTINCT rid FROM media_bucket WHERE c = ? AND b IN ({_qs(len(b))})", [chat_id, *b])}
        if k in ("a", "d") and fields.get("n"):
            ids |= {r[0] for r in self._x("SELECT id FROM media WHERE c = ? AND k = ? AND n = ?",
                                          (chat_id, k, fields["n"]))}
        return self._load(sorted(ids), limit)

    async def save(self, chat_id: int, message_id: int, hashes: List[int], extra: Optional[Dict[str, Any]] = None):
        with self.conn:
            self._insert({"c": chat_id, "m": message_id, "h": hashes, **(extra or {})})

    async def add_hashes(self, record_id, hashes: List[int]):
        if not hashes:
            return
        row = self._x("SELECT c FROM media WHERE id = ?", (record_id,)).fetchone()
        if not row:
            return
        with self.conn:
            self._x("UPDATE media SET t = ? WHERE id = ?", (time.time(), record_id))
            self._add_hashes(record_id, row[0], hashes)

    async def replace_record(self, record_id, message_id: int, hashes: List[int], extra: Dict[str, Any]):
        values = [extra.get(f) for f in FIELDS]
        with self.conn:
            self._x(f"UPDATE media SET m = ?, t = ?, {', '.join(f + ' = ?' for f in FIELDS)} WHERE id = ?",
                    [message_id, time.time(), *values, record_id])
            self._x("DELETE FROM media_bucket WHERE rid = ?", (record_id,))
            row = self._x("SELECT c FROM media WHERE id = ?", (record_id,)).fetchone()
            if row:
                for b in extra.get("b") or []:
                    self._x("INSERT OR IGNORE INTO media_bucket (rid, c, b) VALUES (?, ?, ?)", (record_id, row[0], b))
        await self.add_hashes(record_id, hashes)

    async def delete_record(self, record_id):
        with self.conn:
            self._x("DELETE FROM media WHERE id = ?", (record_id,))

    async def touch(self, record_id):
        with self.conn:
            self._x("UPDATE media SET t = ? WHERE id = ?", (time.time(), record_id))

    async def records_of(self, chat_id: int, message_id: int) -> List[Dict[str, Any]]:
        ids = [r[0] for r in self._x("SELECT id FROM media WHERE c = ? AND m = ? LIMIT 10", (chat_id, message_id))]
        return self._load(ids)

    async def delete_records_of(self, chat_id: int, message_id: int):
        with self.conn:
            self._x("DELETE FROM media WHERE c = ? AND m = ?", (chat_id, message_id))

    async def set_picture(self, record_id, value: int, buckets: Optional[List[int]] = None):
        with self.conn:
            self._x("UPDATE media SET p = ?, tf = NULL, tu = NULL WHERE id = ?", (value, record_id))
            row = self._x("SELECT c FROM media WHERE id = ?", (record_id,)).fetchone()
            if row:
                for b in buckets or []:
                    self._x("INSERT OR IGNORE INTO media_bucket (rid, c, b) VALUES (?, ?, ?)", (record_id, row[0], b))

    async def seed(self, chat_id: int, docs: List[Dict[str, Any]]) -> int:
        if not docs:
            return 0
        existing = {r[0] for r in self._x("SELECT DISTINCT m FROM media WHERE c = ?", (chat_id,))}
        docs = sorted((d for d in docs if d["m"] not in existing), key=lambda d: d["m"], reverse=True)
        docs = docs[: max(0, config.MAX_RECORDS_PER_CHAT - len(existing))]
        with self.conn:
            for d in docs:
                self._insert(d)
        return len(docs)

    async def wipe_records(self, chat_id: int) -> int:
        with self.conn:
            return self._x("DELETE FROM media WHERE c = ?", (chat_id,)).rowcount

    async def count_records(self, chat_id: int) -> int:
        return self._x("SELECT COUNT(*) FROM media WHERE c = ?", (chat_id,)).fetchone()[0]

    async def trim_chat(self, chat_id: int, keep: int):
        with self.conn:
            self._x("DELETE FROM media WHERE c = ? AND id NOT IN "
                    "(SELECT id FROM media WHERE c = ? ORDER BY t DESC LIMIT ?)", (chat_id, chat_id, keep))

    # stats / space

    async def owner_stats(self, owner_id: int) -> Dict[str, int]:
        row = self._x("SELECT COUNT(*), COALESCE(SUM(deleted), 0), COALESCE(SUM(freed), 0) "
                      "FROM chats WHERE owner_id = ?", (owner_id,)).fetchone()
        return {"chats": row[0], "deleted": row[1], "freed": row[2]}

    async def global_stats(self) -> Dict[str, Any]:
        row = self._x("SELECT COUNT(*), COALESCE(SUM(deleted), 0), "
                      "COUNT(DISTINCT CASE WHEN owner_id != 0 THEN owner_id END) FROM chats").fetchone()
        return {
            "chats": row[0],
            "deleted": row[1],
            "users": row[2],
            "records": self._x("SELECT COUNT(*) FROM media").fetchone()[0],
            "size_mb": await self.size_mb(),
        }

    async def size_mb(self) -> float:
        total = 0
        for suffix in ("", "-wal"):
            try:
                total += os.path.getsize(self.path + suffix)
            except OSError:
                pass
        return round(total / MB, 1)

    async def enforce_limit(self):
        self._expire()
        purged = False
        for _ in range(6):
            size = await self.size_mb()
            if size <= config.DB_SOFT_LIMIT_MB:
                break
            total = self._x("SELECT COUNT(*) FROM media").fetchone()[0]
            if not total:
                break
            n = max(1000, total // 5)
            with self.conn:
                self._x("DELETE FROM media WHERE id IN (SELECT id FROM media ORDER BY t LIMIT ?)", (n,))
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.conn.execute("VACUUM")
            purged = True
            logger.warning(f"DB at {size} MB (> {config.DB_SOFT_LIMIT_MB}); purged {n} oldest records")
        if not purged:
            self.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
