import asyncio
import io
import logging
import re
import sys
import time
from collections import OrderedDict
from typing import Dict, List, Optional, Set, Tuple

from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllPrivateChats

import backup
import config
import keepalive
import ui
from database import db
import duplicate_detector as dd
from duplicate_detector import FACTOR_NAMES
from history_cleaner import fast_clean_chat, message_exists, picture_of, request_stop, shutdown_pyro

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logging.getLogger("pyrogram").setLevel(logging.WARNING)
logger = logging.getLogger("DuplicateBot")

bot = Bot(token=config.BOT_TOKEN or "0:invalid", default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

PRIVATE = F.chat.type == ChatType.PRIVATE
GROUPS = F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP})
MEDIA = F.photo | F.video | F.audio | F.document | F.animation | F.voice | F.video_note

BOT_USERNAME = ""
BOT_ID = 0
known_chats: Set[int] = set()
active_jobs: Set[int] = set()
chat_locks: Dict[int, asyncio.Lock] = {}
save_counter: Dict[int, int] = {}
warned_no_perm: Set[int] = set()
_admin_cache: Dict[Tuple[int, int], Tuple[float, bool]] = {}
_tasks: Set[asyncio.Task] = set()
job_sem = asyncio.Semaphore(max(1, config.MAX_PARALLEL_CLEANS))
_settings_cache: Dict[int, Tuple[float, dict]] = {}
_picture_cache: "OrderedDict[str, Optional[int]]" = OrderedDict()


def bg(coro) -> asyncio.Task:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


async def safe_delete(chat_id: int, ids: List[int]):
    ids = [i for i in dict.fromkeys(ids) if i]
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
            except Exception:
                pass
        except Exception:
            for mid in chunk:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=mid)
                except Exception:
                    pass


def vanish(chat_id: int, ids: List[int], ttl: Optional[int] = None):
    ttl = config.GROUP_REPLY_TTL if ttl is None else ttl
    if ttl <= 0:
        return

    async def _later():
        await asyncio.sleep(ttl)
        await safe_delete(chat_id, ids)

    bg(_later())


async def edit(msg: types.Message, text: str, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def safe_edit(msg: types.Message, text: str, kb=None):
    try:
        await edit(msg, text, kb)
    except Exception as e:
        logger.debug(f"edit failed: {e}")


class Tidy:
    def __init__(self):
        self.ids: Dict[int, List[int]] = {}
        self.count: Dict[int, int] = {}

    def track(self, chat_id: int, *ids: int):
        lst = self.ids.setdefault(chat_id, [])
        lst.extend(i for i in ids if i)
        del lst[:-300]

    async def done(self, chat_id: int, keep: Set[int]):
        n = config.TIDY_EVERY_N_ACTIONS
        if n <= 0:
            return
        self.track(chat_id, *keep)
        self.count[chat_id] = self.count.get(chat_id, 0) + 1
        if self.count[chat_id] < n:
            return
        self.count[chat_id] = 0
        tracked = self.ids.get(chat_id, [])
        old = [i for i in dict.fromkeys(tracked) if i not in keep]
        self.ids[chat_id] = [i for i in dict.fromkeys(tracked) if i in keep]
        if old:
            await safe_delete(chat_id, old)


tidy = Tidy()


async def dm_reply(m: types.Message, text: str, kb=None) -> types.Message:
    r = await m.answer(text, reply_markup=kb)
    tidy.track(m.chat.id, m.message_id, r.message_id)
    await tidy.done(m.chat.id, {r.message_id})
    return r


async def grp_reply(m: types.Message, text: str, kb=None, ttl: Optional[int] = None) -> types.Message:
    r = await m.reply(text, reply_markup=kb)
    vanish(m.chat.id, [m.message_id, r.message_id], ttl)
    return r


async def can_manage(chat_id: int, user_id: int) -> bool:
    if user_id in config.OWNER_IDS:
        return True
    key = (chat_id, user_id)
    hit = _admin_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        ok = member.status in ("creator", "administrator")
    except Exception:
        ok = False
    _admin_cache[key] = (time.time(), ok)
    return ok


async def msg_admin(m: types.Message) -> bool:
    if m.chat.type == ChatType.CHANNEL:
        return True
    if m.sender_chat and m.sender_chat.id == m.chat.id:
        return True
    return bool(m.from_user) and await can_manage(m.chat.id, m.from_user.id)


async def ensure_registered(chat: types.Chat, owner_id: int = 0):
    if chat.id in known_chats and not owner_id:
        return
    ctype = "channel" if chat.type == ChatType.CHANNEL else "group"
    await db.register_chat(chat.id, chat.title or "Untitled", ctype, owner_id)
    known_chats.add(chat.id)


async def prepare_chat(chat_id: int, user_id: int) -> Optional[dict]:
    doc = await db.get_chat(chat_id)
    if not doc:
        try:
            chat = await bot.get_chat(chat_id)
        except Exception:
            return None
        await ensure_registered(chat)
    await db.claim_chat(chat_id, user_id)
    return await db.get_chat(chat_id)


async def bot_can_delete(chat_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, BOT_ID)
    except Exception:
        return False
    return member.status == "administrator" and bool(getattr(member, "can_delete_messages", False))


async def notify_owner(chat_id: int, text: str):
    doc = await db.get_chat(chat_id)
    if doc and doc.get("owner_id"):
        try:
            await bot.send_message(doc["owner_id"], text)
        except Exception:
            pass


async def chat_settings(chat_id: int) -> dict:
    hit = _settings_cache.get(chat_id)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        st = await db.settings(chat_id)
    except Exception:
        st = {"keep": config.KEEP_POLICY, "similar": config.MATCH_QUALITY_VARIANTS}
    _settings_cache[chat_id] = (time.time(), st)
    return st


async def fill_picture(info: dd.MediaInfo):
    if info.phash is not None or not info.thumb_id or info.vkind not in dd.NEEDS_PICTURE:
        return
    key = info.thumb_uid or info.thumb_id
    if key in _picture_cache:
        info.phash = _picture_cache[key]
        return
    try:
        buf = io.BytesIO()
        await bot.download(info.thumb_id, destination=buf)
        info.phash = dd.picture_hash(buf.getvalue())
    except Exception as e:
        logger.debug(f"thumbnail download failed: {e}")
        return
    _picture_cache[key] = info.phash
    while len(_picture_cache) > 20000:
        _picture_cache.popitem(last=False)


DRY_WORDS = {"dry", "dryrun", "test", "preview"}


def parse_args(text: Optional[str]) -> Tuple[bool, Optional[int], int]:
    dry, chat_id, limit = False, None, 0
    for tok in (text or "").lower().split():
        if tok in DRY_WORDS:
            dry = True
        elif re.fullmatch(r"-\d{5,}", tok):
            chat_id = int(tok)
        elif tok.isdigit():
            limit = int(tok)
    return dry, chat_id, limit


async def chats_view(user_id: int, page: int):
    docs, total = await db.chats_of_owner(user_id, page * ui.PER_PAGE, ui.PER_PAGE)
    return ui.chats_text(total, page), ui.chats_kb(docs, page, total)


@dp.message(Command("start"), PRIVATE)
async def cmd_start(m: types.Message, command: CommandObject):
    arg = (command.args or "").strip().lower()
    if arg == "help":
        await dm_reply(m, ui.help_text(), ui.back_kb())
    elif arg == "chats":
        text, kb = await chats_view(m.from_user.id, 0)
        await dm_reply(m, text, kb)
    else:
        await dm_reply(m, ui.home_text(m.from_user.first_name), ui.home_kb(BOT_USERNAME))


@dp.message(Command("start"), GROUPS)
async def cmd_start_group(m: types.Message):
    await grp_reply(m, ui.group_help_text())


@dp.message(Command("help"))
async def cmd_help(m: types.Message):
    if m.chat.type == ChatType.PRIVATE:
        await dm_reply(m, ui.help_text(), ui.back_kb())
    else:
        await grp_reply(m, ui.group_help_text())


@dp.message(Command("chats"), PRIVATE)
async def cmd_chats(m: types.Message):
    text, kb = await chats_view(m.from_user.id, 0)
    await dm_reply(m, text, kb)


@dp.message(Command("stats"), PRIVATE)
async def cmd_stats(m: types.Message):
    mine = await db.owner_stats(m.from_user.id)
    glob = await db.global_stats() if m.from_user.id in config.OWNER_IDS else None
    await dm_reply(m, ui.stats_text(mine, glob), ui.back_kb())


@dp.message(Command("clean"))
async def cmd_clean(m: types.Message, command: CommandObject):
    dry, cid, limit = parse_args(command.args)

    if m.chat.type == ChatType.PRIVATE:
        if cid is None:
            text, kb = await chats_view(m.from_user.id, 0)
            await dm_reply(m, text, kb)
            return
        if not await can_manage(cid, m.from_user.id) or not await prepare_chat(cid, m.from_user.id):
            await dm_reply(m, "You need to be an admin of that chat, and the bot needs to be a member of it.")
            return
        status = await dm_reply(m, ui.starting_text(dry))
        launch_clean(cid, status, dry, limit, m.from_user.id, private=True)
        return

    if m.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not await msg_admin(m):
            await grp_reply(m, "This command is available to admins only.", ttl=15)
            return
        uid = m.from_user.id if m.from_user else 0
        await ensure_registered(m.chat)
        if uid:
            await db.claim_chat(m.chat.id, uid)
        status = await m.reply(ui.starting_text(dry))
        vanish(m.chat.id, [m.message_id], 5)
        doc = await db.get_chat(m.chat.id) or {}
        launch_clean(m.chat.id, status, dry, limit, uid or doc.get("owner_id", 0), private=False)


@dp.channel_post(Command("clean"))
async def channel_clean(m: types.Message, command: CommandObject):
    if backup.is_backup_chat(m.chat.id):
        return
    dry, _cid, limit = parse_args(command.args)
    await ensure_registered(m.chat)
    try:
        await m.delete()
    except Exception:
        pass
    status = await bot.send_message(m.chat.id, ui.starting_text(dry))
    doc = await db.get_chat(m.chat.id) or {}
    launch_clean(m.chat.id, status, dry, limit, doc.get("owner_id", 0), private=False)


@dp.message(Command("check"), GROUPS)
async def cmd_check(m: types.Message):
    if not await msg_admin(m):
        await grp_reply(m, "This command is available to admins only.", ttl=15)
        return
    target = m.reply_to_message
    info = dd.from_aiogram(target) if target else None
    if not info:
        await grp_reply(m, "Reply to a photo, video, audio or file with /check.", ttl=15)
        return
    st = await chat_settings(m.chat.id)
    doc = await db.find_match(m.chat.id, info.hashes)
    if doc and doc["m"] != target.message_id:
        factor = next((f for h, f in info.fingerprints() if h in doc.get("h", [])), "u2")
        await grp_reply(m, f"<b>Duplicate</b> of message <code>{doc['m']}</code>\n"
                           f"Matched by: {FACTOR_NAMES.get(factor, factor)}")
        return
    if st["similar"] and info.vkind:
        await fill_picture(info)
        match = await find_variant(m.chat.id, info, exclude=target.message_id)
        if match:
            rec, other, factor = match
            keep_new = st["keep"] == "best" and dd.better(info, other)
            await grp_reply(m, f"<b>Same media in another quality</b> as message <code>{other.mid}</code>\n"
                               f"This copy: {ui.e(info.label)}\n"
                               f"Stored copy: {ui.e(other.label)}\n"
                               f"Matched by: {FACTOR_NAMES.get(factor, factor)}\n"
                               f"Kept copy: {'this one' if keep_new else 'the stored one'}")
            return
    await grp_reply(m, f"<b>No duplicate found</b>\nQuality: {ui.e(info.label)}")


def launch_clean(target: int, status: types.Message, dry: bool, limit: int, requester: int, private: bool):
    bg(run_clean_job(target, status, dry, limit, requester, private))


async def latest_message_id(target: int, status: types.Message) -> Optional[int]:
    if status.chat.id == target:
        return status.message_id
    try:
        probe = await bot.send_message(target, "…")
        mid = probe.message_id
        await probe.delete()
        return mid
    except Exception:
        return None


async def run_clean_job(target: int, status: types.Message, dry: bool, limit: int, requester: int, private: bool):
    back = ui.back_kb("chats") if private else None
    if target in active_jobs:
        await safe_edit(status, "A clean is already running for this chat.", ui.progress_kb(target) if private else None)
        return
    active_jobs.add(target)
    try:
        fail_kb = ui.error_kb(target) if private else None
        ctype = (await db.get_chat(target) or {}).get("type", "")
        if not dry and not await bot_can_delete(target):
            await safe_edit(status, ui.error_text("perm"), fail_kb)
            return
        if job_sem.locked():
            await safe_edit(status, "<b>Queued</b>\nThe clean starts when the current jobs finish.")
        async with job_sem:
            await safe_edit(status, ui.starting_text(dry), ui.progress_kb(target))
            latest = await latest_message_id(target, status)
            if not latest:
                await safe_edit(status, ui.error_text("access", ctype=ctype), fail_kb)
                return
            min_id = max(1, latest - limit) if limit else 1
            st = await chat_settings(target)
            res = await fast_clean_chat(bot, target, latest, min_id, status, dry, ui.progress_kb(target),
                                        keep=st["keep"], similar=st["similar"])

        remembered = 0
        if not dry:
            await db.add_deleted(target, res["duplicates_deleted"], res["freed_bytes"])
            await db.mark_clean(target, res["duplicates_deleted"])
            if not res["cancelled"]:
                if config.AUTO_WIPE_AFTER_CLEAN:
                    await db.wipe_records(target)
                remembered = await db.seed(target, res["records"])
        doc = await db.get_chat(target) or {}
        report = ui.report_text(res, doc.get("title") or str(target), remembered)

        if private:
            await safe_edit(status, report, ui.report_kb(target, dry, limit, res["duplicates_flagged"] > 0))
        elif status.chat.type == ChatType.CHANNEL:
            sent = False
            if requester:
                try:
                    await bot.send_message(requester, report)
                    sent = True
                except Exception:
                    pass
            if sent:
                await safe_delete(status.chat.id, [status.message_id])
            else:
                await safe_edit(status, report)
                vanish(status.chat.id, [status.message_id], config.GROUP_REPLY_TTL * 3)
        else:
            await safe_edit(status, report)
            vanish(status.chat.id, [status.message_id], config.GROUP_REPLY_TTL * 3)
    except Exception as e:
        logger.exception("clean job failed")
        await safe_edit(status, ui.error_text("other", str(e)), ui.error_kb(target) if private else back)
    finally:
        active_jobs.discard(target)


async def show_panel(msg: types.Message, cid: int, uid: int):
    doc = await db.get_chat(cid) or await prepare_chat(cid, uid)
    if not doc:
        await edit(msg, "Chat not found. Make sure the bot is still a member.", ui.back_kb("chats"))
        return
    await edit(msg, ui.panel_text(doc, await db.count_records(cid)), ui.panel_kb(cid, doc))


@dp.callback_query()
async def on_callback(q: types.CallbackQuery):
    msg = q.message
    if not msg or msg.chat.type != ChatType.PRIVATE:
        await q.answer()
        return
    uid = q.from_user.id
    parts = (q.data or "").split(":")
    act = parts[0]
    tidy.track(msg.chat.id, msg.message_id)
    note = None
    try:
        if act == "nav":
            where = parts[1]
            if where == "home":
                await edit(msg, ui.home_text(q.from_user.first_name), ui.home_kb(BOT_USERNAME))
            elif where == "chats":
                text, kb = await chats_view(uid, int(parts[2]) if len(parts) > 2 else 0)
                await edit(msg, text, kb)
            elif where == "stats":
                mine = await db.owner_stats(uid)
                glob = await db.global_stats() if uid in config.OWNER_IDS else None
                await edit(msg, ui.stats_text(mine, glob), ui.back_kb())
            elif where == "help":
                await edit(msg, ui.help_text(), ui.back_kb())
            elif where == "about":
                await edit(msg, ui.about_text(), ui.back_kb())

        elif act in ("chat", "dry", "ask", "run", "rst", "rstok", "stop", "opt"):
            cid = int(parts[1])
            if not await can_manage(cid, uid):
                await q.answer("You are not an admin of this chat.", show_alert=True)
                return
            if act == "opt":
                doc = await db.get_chat(cid) or await prepare_chat(cid, uid) or {}
                if parts[2] == "keep":
                    new = "oldest" if ui.keep_of(doc) == "best" else "best"
                    await db.set_setting(cid, "keep", new)
                    note = "Keeping the best quality copy" if new == "best" else "Keeping the oldest post"
                else:
                    new = not ui.similar_of(doc)
                    await db.set_setting(cid, "similar", new)
                    note = "Other-quality matching enabled" if new else "Other-quality matching disabled"
                _settings_cache.pop(cid, None)
                await show_panel(msg, cid, uid)
                await q.answer(note)
                await tidy.done(msg.chat.id, {msg.message_id})
                return
            limit = int(parts[2]) if len(parts) > 2 else 0
            if act == "chat":
                await show_panel(msg, cid, uid)
            elif act == "dry":
                launch_clean(cid, msg, True, limit, uid, private=True)
            elif act == "run":
                launch_clean(cid, msg, False, limit, uid, private=True)
            elif act == "ask":
                doc = await db.get_chat(cid) or await prepare_chat(cid, uid) or {}
                await edit(msg, ui.confirm_text(doc, limit), ui.confirm_kb(cid, limit))
            elif act == "rst":
                doc = await db.get_chat(cid) or {}
                await edit(msg, ui.reset_text(doc, await db.count_records(cid)), ui.reset_kb(cid))
            elif act == "rstok":
                n = await db.wipe_records(cid)
                note = f"Removed {n} records"
                await show_panel(msg, cid, uid)
            elif act == "stop":
                note = "Stopping…" if request_stop(cid) else "No clean is running."
    except Exception:
        logger.exception("callback failed")
        note = "Something went wrong. Try again."
    await q.answer(note)
    await tidy.done(msg.chat.id, {msg.message_id})


async def find_variant(cid: int, info: dd.MediaInfo, exclude: int = 0):
    fields = info.record_fields()
    if not fields:
        return None
    best = None
    for rec in await db.find_variants(cid, fields):
        if rec.get("m") == exclude:
            continue
        other = dd.from_record(rec)
        if not other:
            continue
        if other.phash is None and rec.get("tf") and info.phash is not None:
            try:
                other.phash = await picture_of(rec["tf"], rec.get("tu", ""))
            except Exception:
                other.phash = None
            if other.phash is not None:
                await db.set_picture(rec["_id"], dd.to_signed64(other.phash))
        m = dd.variant_match(info, other)
        if m and (best is None or (m[1] or 0) < best[3]):
            best = (rec, other, m[0], m[1] or 0)
    return best[:3] if best else None


async def delete_one(cid: int, mid: int, chat_title: str, size: int = 0) -> bool:
    for _ in range(2):
        try:
            await bot.delete_message(chat_id=cid, message_id=mid)
            await db.add_deleted(cid, 1, size)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            if "not found" not in str(e).lower() and cid not in warned_no_perm:
                warned_no_perm.add(cid)
                await notify_owner(cid, f"The bot cannot delete messages in <b>{ui.e(chat_title)}</b>. "
                                        f"Grant the Delete Messages permission.")
            logger.warning(f"cannot delete {mid} in {cid}: {e}")
            return False
        except Exception as e:
            logger.error(f"delete error: {e}")
            return False
    return False


async def process_media_message(message: types.Message, edited: bool = False):
    if backup.is_backup_chat(message.chat.id):
        return
    info = dd.from_aiogram(message)
    if not info:
        return
    chat = message.chat
    cid = chat.id
    st = await chat_settings(cid)
    if st["similar"] and info.vkind in dd.NEEDS_PICTURE:
        await fill_picture(info)
    hashes = info.hashes
    victim, kept, factor = 0, 0, ""
    try:
        await ensure_registered(chat)
        lock = chat_locks.setdefault(cid, asyncio.Lock())
        async with lock:
            if edited:
                own = await db.records_of(cid, message.message_id)
                if any(set(r.get("h", [])) & set(hashes) for r in own):
                    return
                if own:
                    await db.delete_records_of(cid, message.message_id)
            doc = await db.find_match(cid, hashes)
            if doc and doc["m"] == message.message_id:
                return
            if doc and config.VERIFY_ORIGINAL:
                exists = await message_exists(cid, doc["m"])
                if exists is None:
                    return
                if exists is False:
                    await db.delete_record(doc["_id"])
                    doc = None
            if doc:
                factor = next((f for h, f in info.fingerprints() if h in doc.get("h", [])), "u2")
                victim, kept = message.message_id, doc["m"]
                await db.touch(doc["_id"])
            elif st["similar"] and info.vkind:
                match = await find_variant(cid, info, exclude=message.message_id)
                if match and config.VERIFY_ORIGINAL:
                    exists = await message_exists(cid, match[0]["m"])
                    if exists is None:
                        return
                    if exists is False:
                        await db.delete_record(match[0]["_id"])
                        match = None
                if match:
                    rec, other, factor = match
                    if st["keep"] == "best" and dd.better(info, other):
                        victim, kept = other.mid, message.message_id
                        if await delete_one(cid, victim, chat.title, other.size):
                            logger.info(f"quality upgrade chat={cid} deleted={victim} ({other.label}) "
                                        f"kept={kept} ({info.label}) via={factor}")
                        else:
                            logger.info(f"quality upgrade chat={cid}: could not delete {victim}, keeping both")
                        await db.replace_record(rec["_id"], message.message_id, hashes, info.record_fields())
                        return
                    victim, kept = message.message_id, other.mid
                    await db.add_hashes(rec["_id"], hashes)
            if not victim:
                await db.save(cid, message.message_id, hashes, info.record_fields() if st["similar"] else None)
                save_counter[cid] = save_counter.get(cid, 0) + 1
                if save_counter[cid] % 300 == 0:
                    await db.trim_chat(cid, config.MAX_RECORDS_PER_CHAT)
                return
    except Exception as e:
        logger.error(f"live check failed (message kept): {e}")
        return

    logger.info(f"duplicate chat={cid} msg={victim} ({info.label}) of={kept} via={factor} type={info.kind}")
    if config.DELAY > 0:
        await asyncio.sleep(config.DELAY)
    await delete_one(cid, victim, chat.title, info.size)


@dp.channel_post(MEDIA)
async def on_channel_media(m: types.Message):
    await process_media_message(m)


@dp.message(GROUPS, MEDIA)
async def on_group_media(m: types.Message):
    await process_media_message(m)


@dp.edited_channel_post(MEDIA)
async def on_channel_media_edit(m: types.Message):
    await process_media_message(m, edited=True)


@dp.edited_message(GROUPS, MEDIA)
async def on_group_media_edit(m: types.Message):
    await process_media_message(m, edited=True)


@dp.my_chat_member()
async def on_bot_membership(ev: types.ChatMemberUpdated):
    chat = ev.chat
    if chat.type == ChatType.PRIVATE or backup.is_backup_chat(chat.id):
        return
    status = ev.new_chat_member.status
    if status in ("left", "kicked"):
        await db.remove_chat(chat.id)
        known_chats.discard(chat.id)
        warned_no_perm.discard(chat.id)
        return
    if status not in ("administrator", "member"):
        return
    owner = ev.from_user.id if ev.from_user and not ev.from_user.is_bot else 0
    await ensure_registered(chat, owner)
    can_del = _can_delete(ev.new_chat_member)
    could_del = _can_delete(ev.old_chat_member)
    was_in = ev.old_chat_member.status in ("administrator", "member", "creator")
    ctype = "channel" if chat.type == ChatType.CHANNEL else "group"
    warned_no_perm.discard(chat.id)
    if owner:
        try:
            if can_del and not could_del:
                status_msg = await bot.send_message(owner, ui.added_text(chat.title, chat.id))
                if config.AUTO_CLEAN_ON_ADD:
                    bg(_auto_clean(chat.id, status_msg, owner))
                else:
                    await safe_edit(status_msg, f"<b>Added to {ui.e(chat.title)}</b>\n\n"
                                                f"New posts are checked automatically. Open the "
                                                f"settings to clean existing posts.",
                                    ui.open_panel_kb(BOT_USERNAME, chat.id))
            elif not can_del and (not was_in or could_del):
                await bot.send_message(owner, ui.need_permission_text(chat.title, ctype))
        except Exception as e:
            logger.info(f"could not message {owner}: {e}")
    if was_in:
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        try:
            r = await bot.send_message(chat.id, ui.group_help_text())
            vanish(chat.id, [r.message_id], max(config.GROUP_REPLY_TTL * 2, 0))
        except Exception:
            pass


def _can_delete(member) -> bool:
    if member is None:
        return False
    if member.status == "creator":
        return True
    return member.status == "administrator" and bool(getattr(member, "can_delete_messages", False))


async def _auto_clean(chat_id: int, status_msg: types.Message, owner: int):
    await asyncio.sleep(2)
    await run_clean_job(chat_id, status_msg, False, 0, owner, private=True)


@dp.errors()
async def on_error(event: types.ErrorEvent):
    logger.error(f"Unhandled error: {event.exception!r}", exc_info=event.exception)
    return True


async def set_commands():
    private = [
        BotCommand(command="start", description="Main menu"),
        BotCommand(command="chats", description="Your channels and groups"),
        BotCommand(command="stats", description="Statistics"),
        BotCommand(command="help", description="How the bot works"),
    ]
    admins = [
        BotCommand(command="clean", description="Clean the chat history"),
        BotCommand(command="check", description="Check a media message"),
    ]
    await bot.set_my_commands(private, scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(admins, scope=BotCommandScopeAllChatAdministrators())


async def maintenance_loop():
    while True:
        await asyncio.sleep(1800)
        try:
            if db.ok:
                await db.enforce_limit()
            cutoff = time.time() - 300
            for k in [k for k, v in _admin_cache.items() if v[0] < cutoff]:
                _admin_cache.pop(k, None)
        except Exception as e:
            logger.warning(f"maintenance error: {e}")


async def main():
    global BOT_USERNAME, BOT_ID
    missing = [n for n, v in (("BOT_TOKEN", config.BOT_TOKEN), ("API_ID", config.API_ID),
                              ("API_HASH", config.API_HASH)) if not v]
    if missing:
        logger.error(f"Missing configuration: {', '.join(missing)}")
        sys.exit(1)
    if db.kind == "sqlite" and not config.DB_CHANNEL_ID:
        logger.warning("DB_CHANNEL_ID is not set: the SQLite database is not backed up and is lost "
                       "if the host wipes its disk on restart")

    keepalive.set_db_check(lambda: db.ok)
    runner = await keepalive.start_web_server()
    bg(keepalive.self_ping_loop())
    bg(maintenance_loop())

    backoff = 2
    backups_started = False
    try:
        while True:
            try:
                if not db.ok:
                    if backup.enabled():
                        await backup.restore(bot)
                    await db.connect()
                    backup.mark_saved()
                if backup.enabled() and not backups_started:
                    backups_started = True
                    bg(backup.loop(bot))
                me = await bot.get_me()
                BOT_USERNAME, BOT_ID = me.username, me.id
                await set_commands()
                logger.info(f"Running as @{BOT_USERNAME}")
                backoff = 2
                await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
                break
            except (KeyboardInterrupt, asyncio.CancelledError):
                break
            except Exception as e:
                db.ok = False
                logger.error(f"Crashed: {e!r}. Restarting in {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
    finally:
        try:
            await backup.save(bot)
        except Exception as e:
            logger.warning(f"final backup failed: {e}")
        await runner.cleanup()
        await shutdown_pyro()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
