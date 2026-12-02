import asyncio
import datetime
from types import SimpleNamespace

import pytest
from aiogram import types
from mongomock_motor import AsyncMongoMockClient

import bot as botmod
import duplicate_detector as dd
import history_cleaner as hc
from database import MongoDatabase
from sqlite_db import SqliteDatabase
from helpers import frame, thumb_bytes

RES = {360: (640, 360), 480: (854, 480), 720: (1280, 720), 1080: (1920, 1080)}
THUMBS = {f"th{r}": thumb_bytes(frame(9), r) for r in RES}
THUMBS["other"] = thumb_bytes(frame(55), 720)


def pyro_video(mid, res, thumb=None, dur=240, uid=None):
    w, h = RES[res]
    th = SimpleNamespace(file_id=thumb or f"th{res}", file_unique_id=(thumb or f"th{res}") + "u", width=320)
    v = SimpleNamespace(file_unique_id=uid or f"u{mid}", file_size=res * 1000 * dur + mid, width=w, height=h,
                        duration=dur, file_name="", thumbs=[th])
    return SimpleNamespace(id=mid, media=True, empty=False, video=v, caption="", forward_origin=None)


def text_msg(mid):
    return SimpleNamespace(id=mid, media=None, empty=False)


@pytest.fixture
def fake_pyro(monkeypatch):
    chat = {}
    deleted = []
    downloads = []

    async def fetch(_cid, ids):
        return [chat.get(i) or SimpleNamespace(id=i, empty=True, media=None) for i in ids]

    async def delete(_bot, _cid, ids):
        deleted.extend(ids)
        return len(ids)

    async def picture_of(file_id, _uid):
        downloads.append(file_id)
        return dd.picture_hash(THUMBS[file_id])

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(hc, "_fetch", fetch)
    monkeypatch.setattr(hc, "_delete", delete)
    monkeypatch.setattr(hc, "picture_of", picture_of)
    monkeypatch.setattr(hc, "ensure_pyro_started", nothing)
    monkeypatch.setattr(hc.asyncio, "sleep", nothing)
    return chat, deleted, downloads


def test_history_keeps_1080p(fake_pyro):
    chat, deleted, downloads = fake_pyro
    chat.update({
        1: text_msg(1),
        2: pyro_video(2, 360), 3: pyro_video(3, 480), 4: text_msg(4),
        5: pyro_video(5, 720), 6: pyro_video(6, 1080),
        7: pyro_video(7, 720, thumb="other", dur=500),
        8: pyro_video(8, 360, uid="u2"),
    })
    res = asyncio.run(hc.fast_clean_chat(None, -100, 8, 1, keep="best", similar=True))
    assert sorted(deleted) == [2, 3, 5, 8]
    assert res["duplicates_deleted"] == 4 and res["quality_upgrades"] == 4
    assert "other" not in downloads
    assert res["preview"][0].endswith("#6 1080p")


def test_history_dry_run_deletes_nothing(fake_pyro):
    chat, deleted, _ = fake_pyro
    chat.update({2: pyro_video(2, 360), 3: pyro_video(3, 1080)})
    res = asyncio.run(hc.fast_clean_chat(None, -100, 3, 1, dry_run=True))
    assert deleted == [] and res["duplicates_flagged"] == 1


def test_history_oldest_policy(fake_pyro):
    chat, deleted, _ = fake_pyro
    chat.update({2: pyro_video(2, 360), 3: pyro_video(3, 1080)})
    asyncio.run(hc.fast_clean_chat(None, -100, 3, 1, keep="oldest"))
    assert deleted == [3]


CHAT = {"id": -1001, "type": "channel", "title": "Test channel"}


def tg_video(mid, res, thumb=None, dur=240, uid=None):
    w, h = RES[res]
    thumb = thumb or f"th{res}"
    return types.Message.model_validate({
        "message_id": mid, "date": datetime.datetime.now(), "chat": CHAT,
        "video": {"file_id": f"f{mid}", "file_unique_id": uid or f"u{mid}", "width": w, "height": h,
                  "duration": dur, "file_size": res * 1000 * dur + mid,
                  "thumbnail": {"file_id": thumb, "file_unique_id": thumb + "u", "width": 320, "height": 180}},
    })


def make_store(kind, tmp_path):
    async def setup():
        if kind == "sqlite":
            store = SqliteDatabase(str(tmp_path / "bot.db"))
            await store.connect()
            return store
        store = MongoDatabase()
        store.client = AsyncMongoMockClient()
        store.db = store.client["t"]
        store.media, store.chats = store.db["media"], store.db["chats"]
        await store._indexes()
        store.ok = True
        return store
    return asyncio.run(setup())


@pytest.fixture(params=["sqlite", "mongo"])
def live(request, monkeypatch, tmp_path):
    posts = set()
    deleted = []

    async def delete_message(chat_id, message_id):
        deleted.append(message_id)
        posts.discard(message_id)
        return True

    async def download(file_id, destination=None):
        destination.write(THUMBS[file_id])
        return destination

    async def exists(_cid, mid):
        return mid in posts

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(botmod, "bot", SimpleNamespace(delete_message=delete_message, download=download))
    monkeypatch.setattr(botmod, "message_exists", exists)
    monkeypatch.setattr(botmod, "notify_owner", nothing)

    monkeypatch.setattr(botmod, "db", make_store(request.param, tmp_path))
    botmod._settings_cache.clear()
    botmod._picture_cache.clear()
    botmod.known_chats.clear()

    def post(msg):
        posts.add(msg.message_id)
        asyncio.run(botmod.process_media_message(msg))

    return post, posts, deleted


def test_live_lower_quality_after_better_is_deleted(live):
    post, posts, deleted = live
    post(tg_video(10, 1080))
    post(tg_video(11, 480))
    assert deleted == [11] and posts == {10}


def test_live_better_quality_replaces_older(live):
    post, posts, deleted = live
    post(tg_video(10, 360))
    post(tg_video(11, 720))
    post(tg_video(12, 480))
    post(tg_video(13, 1080))
    assert deleted == [10, 12, 11] and posts == {13}


def test_live_unrelated_videos_stay(live):
    post, posts, deleted = live
    post(tg_video(10, 720))
    post(tg_video(11, 720, thumb="other"))
    assert deleted == [] and posts == {10, 11}


def test_live_oldest_policy(live):
    post, posts, deleted = live
    asyncio.run(botmod.db.register_chat(CHAT["id"], "Test", "channel"))
    asyncio.run(botmod.db.set_setting(CHAT["id"], "keep", "oldest"))
    post(tg_video(10, 360))
    post(tg_video(11, 1080))
    assert deleted == [11] and posts == {10}


def test_live_variants_off(live):
    post, posts, deleted = live
    asyncio.run(botmod.db.register_chat(CHAT["id"], "Test", "channel"))
    asyncio.run(botmod.db.set_setting(CHAT["id"], "similar", False))
    post(tg_video(10, 360))
    post(tg_video(11, 1080))
    assert deleted == []


def member_update(old, new, can_delete=True, old_can_delete=False):
    def member(status, can_del):
        d = {"status": status, "user": {"id": 999, "is_bot": True, "first_name": "Bot"}}
        if status == "administrator":
            d.update({"can_be_edited": False, "is_anonymous": False, "can_manage_chat": True,
                      "can_delete_messages": can_del, "can_manage_video_chats": False,
                      "can_restrict_members": False, "can_promote_members": False, "can_change_info": False,
                      "can_invite_users": False, "can_post_stories": False, "can_edit_stories": False,
                      "can_delete_stories": False, "can_post_messages": True,
                      "can_send_welcome_messages": False})
        return d
    return types.ChatMemberUpdated.model_validate({
        "chat": CHAT, "date": datetime.datetime.now(),
        "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
        "old_chat_member": member(old, old_can_delete), "new_chat_member": member(new, can_delete),
    })


@pytest.fixture
def adding(monkeypatch):
    sent, jobs = [], []

    async def send_message(chat_id, text, reply_markup=None):
        sent.append((chat_id, text))
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=len(sent))

    async def ensure_registered(*_a, **_k):
        return None

    async def fake_auto(chat_id, status_msg, owner):
        jobs.append((chat_id, owner))

    monkeypatch.setattr(botmod, "bot", SimpleNamespace(send_message=send_message))
    monkeypatch.setattr(botmod, "ensure_registered", ensure_registered)
    monkeypatch.setattr(botmod, "_auto_clean", fake_auto)

    def fire(ev):
        async def go():
            await botmod.on_bot_membership(ev)
            await asyncio.sleep(0)
        asyncio.run(go())
    return fire, sent, jobs


def test_added_as_admin_starts_cleaning(adding):
    fire, sent, jobs = adding
    fire(member_update("left", "administrator"))
    assert jobs == [(CHAT["id"], 42)]
    assert sent[0][0] == 42 and "Added to" in sent[0][1]


def test_added_without_permission_asks_then_starts(adding):
    fire, sent, jobs = adding
    fire(member_update("left", "administrator", can_delete=False))
    assert jobs == [] and "Delete Messages" in sent[-1][1]
    fire(member_update("administrator", "administrator", can_delete=True))
    assert jobs == [(CHAT["id"], 42)]


def test_other_permission_change_does_not_restart(adding):
    fire, sent, jobs = adding
    fire(member_update("administrator", "administrator", can_delete=True, old_can_delete=True))
    assert jobs == [] and sent == []


def test_history_returns_records_for_kept_files(fake_pyro):
    chat, deleted, _ = fake_pyro
    chat.update({2: pyro_video(2, 360), 3: pyro_video(3, 1080), 4: pyro_video(4, 720, thumb="other", dur=900)})
    res = asyncio.run(hc.fast_clean_chat(None, -100, 4, 1))
    recs = {r["m"]: r for r in res["records"]}
    assert set(recs) == {3, 4}
    assert set(dd.from_pyro(chat[2]).hashes) <= set(recs[3]["h"])
    assert recs[4]["tf"] == "other" and "p" not in recs[4]
    assert res["freed_bytes"] == chat[2].video.file_size


def test_live_remembers_files_kept_by_history(live, monkeypatch):
    post, posts, deleted = live
    old = dd.from_aiogram(tg_video(5, 1080))
    rec = {"c": CHAT["id"], "m": 5, "h": old.hashes, "t": datetime.datetime.utcnow(), **old.record_fields()}
    rec.pop("p", None)
    rec["tf"], rec["tu"] = "th1080", "th1080u"
    asyncio.run(botmod.db.seed(CHAT["id"], [rec]))
    posts.add(5)

    async def picture_of(file_id, _uid):
        return dd.picture_hash(THUMBS[file_id])
    monkeypatch.setattr(botmod, "picture_of", picture_of)

    post(tg_video(20, 480))
    assert deleted == [20] and posts == {5}


def test_live_edit_caption_keeps_post(live):
    post, posts, deleted = live
    post(tg_video(10, 720))
    msg = tg_video(10, 720)
    asyncio.run(botmod.process_media_message(msg, edited=True))
    assert deleted == [] and posts == {10}


def test_live_edit_to_duplicate_media_is_deleted(live):
    post, posts, deleted = live
    post(tg_video(10, 1080))
    post(tg_video(11, 720, thumb="other", dur=999))
    edited = tg_video(11, 480, uid="replaced")
    asyncio.run(botmod.process_media_message(edited, edited=True))
    assert deleted == [11]


def test_space_freed_is_counted(live):
    post, posts, deleted = live
    asyncio.run(botmod.db.register_chat(CHAT["id"], "Test", "channel"))
    post(tg_video(10, 1080))
    post(tg_video(11, 360))
    doc = asyncio.run(botmod.db.get_chat(CHAT["id"]))
    assert doc["deleted"] == 1 and doc["freed"] == 360 * 1000 * 240 + 11
