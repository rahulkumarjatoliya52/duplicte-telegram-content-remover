import asyncio
import time
from types import SimpleNamespace

import pytest

import backup
import config
from sqlite_db import SqliteDatabase


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = str(tmp_path / "data" / "bot.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    s = SqliteDatabase(path)
    run(s.connect())
    monkeypatch.setattr(backup, "db", s)
    return s


def test_chats_and_stats(store):
    run(store.register_chat(-1, "A", "channel", 7))
    run(store.register_chat(-2, "B", "group"))
    run(store.claim_chat(-2, 7))
    run(store.register_chat(-1, "A renamed", "channel"))
    run(store.add_deleted(-1, 3, 3000))
    run(store.set_setting(-1, "keep", "oldest"))
    run(store.set_setting(-1, "similar", False))
    run(store.mark_clean(-1, 3))
    chat = run(store.get_chat(-1))
    assert chat["title"] == "A renamed" and chat["owner_id"] == 7 and chat["deleted"] == 3
    assert chat["last_clean"].year >= 2026 and chat["similar"] is False
    assert run(store.settings(-1)) == {"keep": "oldest", "similar": False}
    docs, total = run(store.chats_of_owner(7, 0, 10))
    assert total == 2 and {d["chat_id"] for d in docs} == {-1, -2}
    assert run(store.owner_stats(7)) == {"chats": 2, "deleted": 3, "freed": 3000}
    run(store.remove_chat(-2))
    assert run(store.get_chat(-2)) is None


def test_records_match_and_replace(store):
    run(store.save(-1, 10, [111, 222], {"k": "v", "d": 100, "wd": 640, "ht": 360, "s": 5, "x": "trip"}))
    run(store.save(-1, 11, [333], {"k": "p", "p": -5, "b": [1, 2, 3, 4]}))
    rec = run(store.find_match(-1, [999, 222]))
    assert rec["m"] == 10 and rec["h"] == [111, 222] and rec["x"] == "trip"
    assert run(store.find_match(-2, [222])) is None
    assert [r["m"] for r in run(store.find_variants(-1, {"k": "v", "d": 103}))] == [10]
    assert [r["m"] for r in run(store.find_variants(-1, {"k": "p", "b": [9, 4]}))] == [11]
    run(store.replace_record(rec["_id"], 20, [444], {"k": "v", "d": 100, "wd": 1920, "ht": 1080, "s": 50}))
    new = run(store.find_match(-1, [444]))
    assert new["m"] == 20 and new["wd"] == 1920 and "x" not in new and set(new["h"]) == {111, 222, 444}
    run(store.add_hashes(new["_id"], list(range(1000, 1040))))
    assert len(run(store.find_match(-1, [1039]))["h"]) == 24
    run(store.delete_records_of(-1, 20))
    assert run(store.find_match(-1, [1039])) is None


def test_seed_cap_and_existing(store, monkeypatch):
    monkeypatch.setattr(config, "MAX_RECORDS_PER_CHAT", 5)
    run(store.save(-1, 1, [1]))
    docs = [{"c": -1, "m": m, "h": [m * 10]} for m in range(1, 20)]
    assert run(store.seed(-1, docs)) == 4
    assert run(store.count_records(-1)) == 5
    assert run(store.find_match(-1, [190])) is not None
    assert run(store.find_match(-1, [20])) is None


def test_expired_records_are_removed(store, monkeypatch):
    run(store.save(-1, 1, [1]))
    store.conn.execute("UPDATE media SET t = ?", (time.time() - 40 * 86400,))
    store.conn.commit()
    run(store.enforce_limit())
    assert run(store.count_records(-1)) == 0


class FakeBot:
    def __init__(self):
        self.files = {}
        self.pinned = None
        self.deleted = []
        self.next_id = 100

    async def send_document(self, chat_id, document, caption=None, disable_notification=None):
        self.next_id += 1
        self.files[self.next_id] = document.data
        return SimpleNamespace(message_id=self.next_id)

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        self.pinned = message_id

    async def delete_message(self, chat_id, message_id):
        self.deleted.append(message_id)

    async def get_chat(self, chat_id):
        if not self.pinned:
            return SimpleNamespace(pinned_message=None)
        doc = SimpleNamespace(file_id=str(self.pinned), file_name=backup.FILE_NAME,
                              file_size=len(self.files[self.pinned]))
        return SimpleNamespace(pinned_message=SimpleNamespace(message_id=self.pinned, document=doc))

    async def download(self, file_id, destination=None):
        destination.write(self.files[int(file_id)])
        return destination


def test_backup_and_restore(store, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_CHANNEL_ID", -1009)
    bot = FakeBot()
    run(store.register_chat(-1, "Movies", "channel", 7))
    run(store.save(-1, 10, [111], {"k": "v", "d": 100}))
    assert run(backup.save(bot))
    assert not run(backup.save(bot))
    run(store.add_deleted(-1, 2, 10))
    assert run(backup.save(bot))
    assert bot.pinned == 102 and bot.deleted == [101]

    store.close()
    import os
    os.remove(config.DB_PATH)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(config.DB_PATH + suffix):
            os.remove(config.DB_PATH + suffix)
    assert run(backup.restore(bot))
    fresh = SqliteDatabase(config.DB_PATH)
    run(fresh.connect())
    assert run(fresh.get_chat(-1))["deleted"] == 2
    assert run(fresh.find_match(-1, [111]))["m"] == 10


def test_restore_skipped_when_local_file_exists(store, monkeypatch):
    monkeypatch.setattr(config, "DB_CHANNEL_ID", -1009)
    assert not run(backup.restore(FakeBot()))


def test_backup_channel_is_ignored(monkeypatch):
    monkeypatch.setattr(config, "DB_CHANNEL_ID", -1009)
    assert backup.is_backup_chat(-1009) and not backup.is_backup_chat(-1)
