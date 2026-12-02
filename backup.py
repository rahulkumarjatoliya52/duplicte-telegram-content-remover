import asyncio
import gzip
import io
import logging
import os
import sqlite3
from datetime import datetime

from aiogram import Bot
from aiogram.types import BufferedInputFile

import config
from database import db

logger = logging.getLogger("DuplicateBot.Backup")
FILE_NAME = "duplicate_bot_db.sqlite.gz"
BOT_API_DOWNLOAD_LIMIT = 20 * 1024 * 1024
UPLOAD_LIMIT = 49 * 1024 * 1024
_state = {"message_id": 0, "saved_changes": -1}
_lock = asyncio.Lock()


def enabled() -> bool:
    return getattr(db, "kind", "") == "sqlite" and bool(config.DB_CHANNEL_ID)


def is_backup_chat(chat_id: int) -> bool:
    return bool(config.DB_CHANNEL_ID) and chat_id == config.DB_CHANNEL_ID


async def _download(bot: Bot, file_id: str, size: int) -> bytes:
    if size and size > BOT_API_DOWNLOAD_LIMIT:
        from history_cleaner import ensure_pyro_started, pyro_client
        await ensure_pyro_started()
        data = await pyro_client.download_media(file_id, in_memory=True)
        return data.getvalue()
    buf = io.BytesIO()
    await bot.download(file_id, destination=buf)
    return buf.getvalue()


def _valid(raw: bytes) -> bool:
    tmp = f"{config.DB_PATH}.restore"
    with open(tmp, "wb") as f:
        f.write(raw)
    try:
        conn = sqlite3.connect(tmp)
        ok = conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        conn.execute("SELECT COUNT(*) FROM chats").fetchone()
        conn.close()
        return ok
    except sqlite3.DatabaseError:
        return False


async def restore(bot: Bot) -> bool:
    if not enabled() or os.path.exists(config.DB_PATH):
        return False
    try:
        chat = await bot.get_chat(config.DB_CHANNEL_ID)
    except Exception as e:
        logger.error(f"Backup channel {config.DB_CHANNEL_ID} not reachable: {e}")
        return False
    pin = chat.pinned_message
    doc = pin.document if pin else None
    if not doc or doc.file_name != FILE_NAME:
        logger.info("No backup found in the backup channel, starting with an empty database")
        return False
    try:
        raw = gzip.decompress(await _download(bot, doc.file_id, doc.file_size or 0))
    except Exception as e:
        logger.error(f"Backup download failed: {e}")
        return False
    folder = os.path.dirname(config.DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    if not _valid(raw):
        logger.error("Backup file is damaged, starting with an empty database")
        os.remove(f"{config.DB_PATH}.restore")
        return False
    os.replace(f"{config.DB_PATH}.restore", config.DB_PATH)
    _state["message_id"] = pin.message_id
    logger.info(f"✅ Database restored from backup ({len(raw) / 1048576:.1f} MB)")
    return True


async def save(bot: Bot, force: bool = False) -> bool:
    if not enabled() or not db.ok:
        return False
    async with _lock:
        changes = db.changes()
        if not force and changes == _state["saved_changes"]:
            return False
        data = gzip.compress(db.dump(), 6)
        if len(data) > UPLOAD_LIMIT:
            logger.error(f"Backup is {len(data) / 1048576:.1f} MB, above the upload limit; lower MAX_RECORDS_PER_CHAT")
            return False
        try:
            msg = await bot.send_document(
                config.DB_CHANNEL_ID,
                BufferedInputFile(data, FILE_NAME),
                caption=f"Backup {datetime.utcnow():%Y-%m-%d %H:%M} UTC",
                disable_notification=True,
            )
        except Exception as e:
            logger.error(f"Backup upload failed: {e}")
            return False
        try:
            await bot.pin_chat_message(config.DB_CHANNEL_ID, msg.message_id, disable_notification=True)
        except Exception as e:
            logger.warning(f"Could not pin the backup: {e}")
        old = _state["message_id"]
        if old and old != msg.message_id:
            try:
                await bot.delete_message(config.DB_CHANNEL_ID, old)
            except Exception:
                pass
        _state.update(message_id=msg.message_id, saved_changes=changes)
        return True


def mark_saved():
    _state["saved_changes"] = db.changes()


async def loop(bot: Bot):
    while True:
        await asyncio.sleep(max(60, config.BACKUP_INTERVAL))
        try:
            await save(bot)
        except Exception as e:
            logger.warning(f"backup error: {e}")
