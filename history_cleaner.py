"""
History cleaner. Runs entirely in memory: nothing is written to the database while scanning.

Three phases:
  1. scan     - read every message, describe its media (no downloads)
  2. analyse  - group identical files; fetch small thumbnails ONLY for media that have a possible
                other-quality partner, and fingerprint them
  3. clean    - in every group keep ONE copy (highest quality, or the oldest - per chat setting)
                and delete the rest. Nothing is deleted until the whole chat has been analysed,
                so the 1080p copy wins even when it was posted after the 360p one.
"""
import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from pyrogram import Client
from pyrogram.errors import FloodWait

import config
import ui
import duplicate_detector as dd

logger = logging.getLogger("DuplicateBot.HistoryCleaner")

# in_memory=True: no session file, works on hosts with ephemeral disks
pyro_client = Client(
    "duplicate_bot_reader",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
    no_updates=True,
    in_memory=True,
)

_started = False
_start_lock = asyncio.Lock()
_stop_flags: Dict[int, asyncio.Event] = {}
_picture_cache: "OrderedDict[str, Optional[int]]" = OrderedDict()   # thumbnail uid -> fingerprint


async def ensure_pyro_started():
    global _started
    async with _start_lock:
        if not _started:
            await pyro_client.start()
            _started = True
            logger.info("History reader started")


async def shutdown_pyro():
    global _started
    if _started:
        try:
            await pyro_client.stop()
        except Exception:
            pass
        _started = False


def request_stop(chat_id: int) -> bool:
    ev = _stop_flags.get(chat_id)
    if ev:
        ev.set()
        return True
    return False


async def message_exists(chat_id: int, message_id: int) -> Optional[bool]:
    """True = exists with media, False = gone, None = could not verify (caller must NOT delete)."""
    try:
        await ensure_pyro_started()
        try:
            msg = await pyro_client.get_messages(chat_id, message_id)
        except FloodWait as e:
            await asyncio.sleep(e.value)
            msg = await pyro_client.get_messages(chat_id, message_id)
        if not msg or getattr(msg, "empty", False):
            return False
        return bool(msg.media)
    except Exception as e:
        logger.warning(f"Could not verify {message_id} in {chat_id}: {e}")
        return None


async def _fetch(chat_id: int, ids: List[int]):
    for _ in range(3):
        try:
            return await pyro_client.get_messages(chat_id, ids)
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception as e:
            logger.error(f"Fetch failed for {ids[0]}-{ids[-1]}: {e}")
            return None
    return None


async def _delete(bot: Bot, chat_id: int, ids: List[int]) -> int:
    for _ in range(3):
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=ids)
            return len(ids)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except Exception:
            ok = 0
            for mid in ids:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=mid)
                    ok += 1
                except Exception:
                    pass
            return ok
    return 0


async def picture_of(file_id: str, unique_id: str) -> Optional[int]:
    """Fingerprint of a small thumbnail (a few KB). Cached by its unique id."""
    key = unique_id or file_id
    if key in _picture_cache:
        _picture_cache.move_to_end(key)
        return _picture_cache[key]
    value = None
    for _ in range(3):
        try:
            data = await pyro_client.download_media(file_id, in_memory=True)
            raw = data.getvalue() if hasattr(data, "getvalue") else (data if isinstance(data, bytes) else None)
            value = dd.picture_hash(raw) if raw else None
            break
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception as e:
            logger.debug(f"thumbnail download failed: {e}")
            break
    _picture_cache[key] = value
    while len(_picture_cache) > 50000:
        _picture_cache.popitem(last=False)
    return value


async def _fill_pictures(items: List[dd.MediaInfo], stop: asyncio.Event, on_progress) -> int:
    sem = asyncio.Semaphore(max(1, config.THUMB_WORKERS))
    done = 0

    async def one(it: dd.MediaInfo):
        nonlocal done
        if stop.is_set():
            return
        async with sem:
            if stop.is_set():
                return
            it.phash = await picture_of(it.thumb_id, it.thumb_uid)
            done += 1
            await on_progress(done)

    await asyncio.gather(*(one(it) for it in items))
    return done


async def fast_clean_chat(
    bot: Bot,
    chat_id: int,
    max_id: int,
    min_id: int = 1,
    status_msg=None,
    dry_run: bool = False,
    progress_markup=None,
    keep: str = "best",
    similar: bool = True,
) -> Dict[str, Any]:
    await ensure_pyro_started()
    stop = _stop_flags[chat_id] = asyncio.Event()

    scanned = 0
    items: List[dd.MediaInfo] = []
    deleted = 0
    started = time.time()
    current = min_id
    cancelled = False
    total = max_id - min_id + 1
    ui_state = {"last": 0.0}

    async def show(text: str, force: bool = False):
        if not status_msg or (not force and time.time() - ui_state["last"] < 3.0):
            return
        try:
            await status_msg.edit_text(text, reply_markup=progress_markup)
            ui_state["last"] = time.time()
        except Exception:
            pass

    decisions: List[dd.Decision] = []
    try:
        # ---------------- 1. scan ----------------
        while current <= max_id:
            if stop.is_set():
                cancelled = True
                break
            end = min(current + 99, max_id)
            msgs = await _fetch(chat_id, list(range(current, end + 1)))
            if msgs is None:
                current = end + 1   # fetch failed -> those messages are simply not considered
                continue
            for msg in (msgs if isinstance(msgs, list) else [msgs]):
                scanned += 1
                info = dd.from_pyro(msg)
                if info:
                    items.append(info)
            await show(ui.progress_text("scan", end - min_id + 1, total, len(items), 0, dry_run))
            current = end + 1
            await asyncio.sleep(0.7)

        # ---------------- 2. analyse ----------------
        if not cancelled:
            groups = dd.exact_groups(items)
            if similar:
                need = dd.pictures_needed([g[0] for g in groups])
                if need:
                    async def prog(n: int):
                        await show(ui.progress_text("pictures", n, len(need), len(items), 0, dry_run))
                    await show(ui.progress_text("pictures", 0, len(need), len(items), 0, dry_run), force=True)
                    await _fill_pictures(need, stop, prog)
                    if stop.is_set():
                        cancelled = True
            if not cancelled:
                decisions = dd.plan(groups, keep=keep, similar=similar)

        # ---------------- 3. clean ----------------
        if decisions and not dry_run and not cancelled:
            ids = [d.delete.mid for d in decisions]
            for i in range(0, len(ids), 100):
                if stop.is_set():
                    cancelled = True
                    break
                deleted += await _delete(bot, chat_id, ids[i:i + 100])
                await show(ui.progress_text("delete", min(i + 100, len(ids)), len(ids), len(items), deleted, False))
                await asyncio.sleep(0.3)
    finally:
        _stop_flags.pop(chat_id, None)

    type_counts: Dict[str, int] = {}
    factor_counts: Dict[str, int] = {}
    preview: List[str] = []
    upgrades = 0
    for d in decisions:
        type_counts[d.delete.kind] = type_counts.get(d.delete.kind, 0) + 1
        factor_counts[d.factor] = factor_counts.get(d.factor, 0) + 1
        if d.upgrade:
            upgrades += 1
    # show quality upgrades first in the sample, they are the interesting ones
    for d in sorted(decisions, key=lambda x: (not x.upgrade, x.delete.mid))[:10]:
        preview.append(f"#{d.delete.mid} {d.delete.label} ➜ #{d.keep.mid} {d.keep.label}")

    flagged = len(decisions)
    elapsed = round(time.time() - started, 1)
    logger.info(f"clean {'(dry) ' if dry_run else ''}chat={chat_id} scanned={scanned} media={len(items)} "
                f"flagged={flagged} upgrades={upgrades} deleted={deleted} keep={keep} similar={similar} "
                f"{elapsed}s cancelled={cancelled}")
    return {
        "chat_id": chat_id,
        "dry_run": dry_run,
        "cancelled": cancelled,
        "total_scanned": scanned,
        "total_media": len(items),
        "duplicates_flagged": flagged,
        "duplicates_deleted": deleted,
        "quality_upgrades": upgrades,
        "originals_kept": len(items) - flagged,
        "elapsed_seconds": elapsed,
        "type_counts": type_counts,
        "factor_counts": factor_counts,
        "preview": preview,
        "keep": keep,
        "similar": similar,
    }
