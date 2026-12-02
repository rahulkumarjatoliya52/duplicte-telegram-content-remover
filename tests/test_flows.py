"""End-to-end flows with a fake Telegram and an in-memory MongoDB."""
import asyncio
import datetime
import io
from types import SimpleNamespace

import pytest
from aiogram import types
from mongomock_motor import AsyncMongoMockClient

import bot as botmod
import duplicate_detector as dd
import history_cleaner as hc
from database import db
from helpers import frame, thumb_bytes

RES = {360: (640, 360), 480: (854, 480), 720: (1280, 720), 1080: (1920, 1080)}
THUMBS = {f"th{r}": thumb_bytes(frame(9), r) for r in RES}
THUMBS["other"] = thumb_bytes(frame(55), 720)


# ------------------------------------------------------------------ history scan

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
        7: pyro_video(7, 720, thumb="other", dur=500),        # unrelated video: no partner, no download
        8: pyro_video(8, 360, uid="u2"),                     # exact copy of #2
    })
    res = asyncio.run(hc.fast_clean_chat(None, -100, 8, 1, keep="best", similar=True))
    assert sorted(deleted) == [2, 3, 5, 8]
    assert res["duplicates_deleted"] == 4 and res["quality_upgrades"] == 4
    assert "other" not in downloads          # thumbnails only fetched when a partner exists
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


# ------------------------------------------------------------------ live detection

CHAT = {"id": -1001, "type": "channel", "title": "Test channel"}


def tg_video(mid, res, thumb=None, dur=240):
    w, h = RES[res]
    thumb = thumb or f"th{res}"
    return types.Message.model_validate({
        "message_id": mid, "date": datetime.datetime.now(), "chat": CHAT,
        "video": {"file_id": f"f{mid}", "file_unique_id": f"u{mid}", "width": w, "height": h,
                  "duration": dur, "file_size": res * 1000 * dur + mid,
                  "thumbnail": {"file_id": thumb, "file_unique_id": thumb + "u", "width": 320, "height": 180}},
    })


@pytest.fixture
def live(monkeypatch):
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

    async def setup():
        db.client = AsyncMongoMockClient()
        db.db = db.client["t"]
        db.media, db.chats = db.db["media"], db.db["chats"]
        await db._indexes()
        db.ok = True
    asyncio.run(setup())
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
    post(tg_video(11, 720))     # better: #10 goes
    post(tg_video(12, 480))     # worse than kept 720p: #12 goes
    post(tg_video(13, 1080))    # better: #11 goes
    assert deleted == [10, 12, 11] and posts == {13}


def test_live_unrelated_videos_stay(live):
    post, posts, deleted = live
    post(tg_video(10, 720))
    post(tg_video(11, 720, thumb="other"))
    assert deleted == [] and posts == {10, 11}


def test_live_oldest_policy(live):
    post, posts, deleted = live
    asyncio.run(db.register_chat(CHAT["id"], "Test", "channel"))
    asyncio.run(db.set_setting(CHAT["id"], "keep", "oldest"))
    post(tg_video(10, 360))
    post(tg_video(11, 1080))
    assert deleted == [11] and posts == {10}


def test_live_variants_off(live):
    post, posts, deleted = live
    asyncio.run(db.register_chat(CHAT["id"], "Test", "channel"))
    asyncio.run(db.set_setting(CHAT["id"], "similar", False))
    post(tg_video(10, 360))
    post(tg_video(11, 1080))
    assert deleted == []
