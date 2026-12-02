import html
from typing import Any, Dict, List, Optional

from aiogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

import config
from duplicate_detector import FACTOR_NAMES, human_size

PER_PAGE = 6


def e(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def icon(ctype: str) -> str:
    return "Channel" if ctype == "channel" else "Group"


def fmt_dt(dt) -> str:
    return dt.strftime("%d %b %Y, %H:%M UTC") if dt else "Never"


def short(text: str, n: int = 30) -> str:
    text = text or "Untitled"
    return text if len(text) <= n else text[: n - 1] + "…"


def home_text(name: str) -> str:
    return (
        "<b>Duplicate Media Remover</b>\n\n"
        f"Hello {e(name)}. This bot removes duplicate photos, videos, audio and files from your "
        "channels and groups, and keeps the best quality copy of each.\n\n"
        "Add the bot to a channel or group to get started. Existing posts are cleaned "
        "automatically, and new posts are checked as they arrive."
    )


def help_text() -> str:
    return (
        "<b>Help</b>\n\n"
        "<b>Getting started</b>\n"
        "1. Tap Add to Channel or Add to Group.\n"
        "2. Confirm the admin rights.\n"
        "3. The bot cleans the chat and sends you a report.\n\n"
        "<b>Commands</b>\n"
        "/start – Main menu\n"
        "/chats – Your channels and groups\n"
        "/stats – Statistics\n"
        "/help – How the bot works\n\n"
        "<b>In groups and channels</b>\n"
        "/clean – Clean the chat history\n"
        "/clean dry – Preview without deleting\n"
        "/check – Check a media message (reply to it)\n\n"
        "<b>Duplicate detection</b>\n"
        "A post is a duplicate when it is the same file, a forward of the same post, or the same "
        "media in another resolution, size or bitrate. Different episodes, parts and languages "
        "are never matched.\n\n"
        "<b>Which copy is kept</b>\n"
        "The highest quality copy, or the oldest post if selected in the chat settings."
    )


def about_text() -> str:
    return (
        "<b>About</b>\n\n"
        "Duplicate Media Remover keeps Telegram channels and groups free of repeated media. "
        "It compares files, forwards, thumbnails and titles, and keeps the highest quality copy.\n\n"
        "Your chats are private: other users cannot see or manage them."
    )


def group_help_text() -> str:
    return (
        "<b>Duplicate Media Remover</b>\n"
        "Duplicate media in this chat is removed automatically.\n\n"
        "/clean – Clean the chat history\n"
        "/clean dry – Preview without deleting\n"
        "/check – Check a media message (reply to it)\n\n"
        "Commands are available to admins. The bot needs the Delete Messages permission."
    )


def chats_text(total: int, page: int) -> str:
    pages = max(1, -(-total // PER_PAGE))
    if total == 0:
        return "<b>My chats</b>\n\nNo chats yet. Add the bot to a channel or group to see it here."
    text = f"<b>My chats</b> ({total})\nSelect a chat to manage it."
    if pages > 1:
        text += f"\nPage {page + 1} of {pages}"
    return text


def keep_of(chat: Dict[str, Any]) -> str:
    return chat.get("keep") or config.KEEP_POLICY


def similar_of(chat: Dict[str, Any]) -> bool:
    return chat.get("similar", config.MATCH_QUALITY_VARIANTS)


def settings_lines(chat: Dict[str, Any]) -> str:
    keep = "Best quality" if keep_of(chat) == "best" else "Oldest post"
    sim = "On" if similar_of(chat) else "Off"
    return f"Keep: <b>{keep}</b>\nOther-quality copies: <b>{sim}</b>"


def panel_text(chat: Dict[str, Any], records: int) -> str:
    return (
        f"<b>{e(chat.get('title'))}</b>\n"
        f"{icon(chat.get('type'))} · <code>{chat['chat_id']}</code>\n\n"
        f"Duplicates removed: <b>{chat.get('deleted', 0)}</b>\n"
        f"Space freed: <b>{human_size(chat.get('freed', 0) or 0)}</b>\n"
        f"Last clean: {fmt_dt(chat.get('last_clean'))}\n"
        f"Remembered files: <b>{records}</b>\n\n"
        f"{settings_lines(chat)}"
    )


def confirm_text(chat: Dict[str, Any], limit: int) -> str:
    scope = f"last {limit} messages" if limit else "full history"
    kept = "The best quality copy" if keep_of(chat) == "best" else "The oldest post"
    return (
        "<b>Confirm clean</b>\n\n"
        f"Chat: <b>{e(chat.get('title'))}</b>\n"
        f"Scope: {scope}\n\n"
        f"{settings_lines(chat)}\n\n"
        f"Duplicates are deleted permanently. {kept} of each file is kept. "
        "Run a dry run first to review the result."
    )


def reset_text(chat: Dict[str, Any], records: int) -> str:
    return (
        "<b>Reset data</b>\n\n"
        f"This removes {records} remembered files for <b>{e(chat.get('title'))}</b>. "
        "No messages are deleted. Detection continues with new posts."
    )


PHASES = {
    "scan": ("1", "Reading messages", "Scanned"),
    "pictures": ("2", "Comparing thumbnails", "Checked"),
    "delete": ("3", "Deleting duplicates", "Processed"),
}


def progress_text(phase: str, done: int, total: int, media: int, found: int, dry: bool) -> str:
    pct = min(round(done / total * 100), 100) if total else 100
    filled = pct // 10
    bar = "█" * filled + "░" * (10 - filled)
    title = "Dry run in progress" if dry else "Cleaning in progress"
    step, what, unit = PHASES.get(phase, PHASES["scan"])
    text = (
        f"<b>{title}</b>\n"
        f"Step {step} of 3: {what}\n\n"
        f"<code>{bar}</code> {pct}%\n\n"
        f"{unit}: {done} of {total}\n"
        f"Media found: {media}"
    )
    if phase == "delete":
        text += f"\nDeleted: {found}"
    return text


def starting_text(dry: bool) -> str:
    return f"<b>{'Starting dry run' if dry else 'Starting clean'}</b>\nPreparing the scan."


def report_text(res: Dict[str, Any], title: str, remembered: int = 0) -> str:
    dry = res["dry_run"]
    types = res.get("type_counts", {})
    factors = res.get("factor_counts", {})
    head = "Dry run complete" if dry else ("Clean stopped" if res.get("cancelled") else "Clean complete")
    count = res["duplicates_flagged"] if dry else res["duplicates_deleted"]
    text = (
        f"<b>{head}</b>\n"
        f"{e(title)}\n\n"
        f"Messages scanned: {res['total_scanned']}\n"
        f"Media files: {res['total_media']}\n"
        f"{'To be deleted' if dry else 'Deleted'}: <b>{count}</b>\n"
        f"Replaced by a better copy: {res.get('quality_upgrades', 0)}\n"
        f"Files kept: {res['originals_kept']}\n"
        f"{'Space to free' if dry else 'Space freed'}: <b>{human_size(res.get('freed_bytes', 0))}</b>\n"
        f"Time: {res['elapsed_seconds']} s"
    )
    if types:
        text += "\n\n<b>By type</b>\n" + "\n".join(f"{k.replace('_', ' ').capitalize()}: {v}"
                                                   for k, v in types.items())
    if factors:
        text += "\n\n<b>Matched by</b>\n" + "\n".join(f"{FACTOR_NAMES.get(k, k)}: {v}"
                                                      for k, v in factors.items())
    if dry and res.get("preview"):
        sample = "\n".join(f"<code>{e(p)}</code>" for p in res["preview"][:8])
        text += f"\n\n<b>Examples</b> (deleted → kept)\n{sample}"
    if not dry and not res.get("cancelled"):
        text += (f"\n\nNew posts are now monitored. {remembered} files are remembered "
                 "to detect reposts.")
    return text


def stats_text(mine: Dict[str, Any], glob: Optional[Dict[str, Any]] = None) -> str:
    text = (
        "<b>Statistics</b>\n\n"
        f"Chats: {mine.get('chats', 0)}\n"
        f"Duplicates removed: {mine.get('deleted', 0)}\n"
        f"Space freed: {human_size(mine.get('freed', 0) or 0)}"
    )
    if glob:
        size = f"{glob['size_mb']} MB" if glob["size_mb"] >= 0 else "n/a"
        text += (
            "\n\n<b>All users</b>\n"
            f"Users: {glob['users']}\n"
            f"Chats: {glob['chats']}\n"
            f"Duplicates removed: {glob['deleted']}\n"
            f"Stored records: {glob['records']}\n"
            f"Database size: {size}"
        )
    return text


def add_channel_url(bot_username: str) -> str:
    return f"https://t.me/{bot_username}?startchannel=true&admin=delete_messages+post_messages"


def add_group_url(bot_username: str) -> str:
    return f"https://t.me/{bot_username}?startgroup=true&admin=delete_messages"


def home_kb(bot_username: str) -> Markup:
    return Markup(inline_keyboard=[
        [Btn(text="Add to Channel", url=add_channel_url(bot_username)),
         Btn(text="Add to Group", url=add_group_url(bot_username))],
        [Btn(text="My Chats", callback_data="nav:chats:0"), Btn(text="Statistics", callback_data="nav:stats")],
        [Btn(text="Help", callback_data="nav:help"), Btn(text="About", callback_data="nav:about")],
    ])


def added_text(title: str, chat_id: int = 0) -> str:
    return (
        f"<b>Added to {e(title)}</b>\n"
        f"Chat ID: <code>{chat_id}</code>\n\n"
        "Cleaning starts in a moment. Progress is shown in this message."
    )


def need_permission_text(title: str, ctype: str) -> str:
    where = "channel" if ctype == "channel" else "group"
    rights = "Delete Messages and Post Messages" if ctype == "channel" else "Delete Messages"
    return (
        f"<b>Permission required: {e(title)}</b>\n\n"
        f"The bot cannot delete messages in this {where} yet.\n\n"
        f"1. Open the {where} settings and select Administrators.\n"
        f"2. Select this bot and enable {rights}.\n"
        "3. Save.\n\n"
        "Cleaning starts automatically after you save."
    )


def error_text(kind: str, detail: str = "", ctype: str = "") -> str:
    if kind == "perm":
        body = ("The bot cannot delete messages in this chat. Grant the Delete Messages permission "
                "and tap Try again.")
    elif kind == "access":
        extra = " and Post Messages" if ctype == "channel" else ""
        body = ("The bot cannot access this chat. Make sure it is still an admin with Delete Messages"
                f"{extra}, then tap Try again.")
    else:
        body = f"An unexpected error occurred:\n<code>{e(detail[:200])}</code>\n\nTap Try again to continue."
    return f"<b>Clean failed</b>\n\n{body}"


def error_kb(chat_id: int) -> Markup:
    return Markup(inline_keyboard=[
        [Btn(text="Try again", callback_data=f"run:{chat_id}:0")],
        [Btn(text="‹ Chat settings", callback_data=f"chat:{chat_id}")],
    ])


def back_kb(target: str = "home") -> Markup:
    return Markup(inline_keyboard=[[Btn(text="‹ Back", callback_data=f"nav:{target}")]])


def chats_kb(chats: List[Dict[str, Any]], page: int, total: int) -> Markup:
    rows = [[Btn(text=short(c.get("title")), callback_data=f"chat:{c['chat_id']}")] for c in chats]
    nav = []
    if page > 0:
        nav.append(Btn(text="‹ Previous", callback_data=f"nav:chats:{page - 1}"))
    if (page + 1) * PER_PAGE < total:
        nav.append(Btn(text="Next ›", callback_data=f"nav:chats:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Btn(text="‹ Back", callback_data="nav:home")])
    return Markup(inline_keyboard=rows)


def panel_kb(chat_id: int, chat: Optional[Dict[str, Any]] = None) -> Markup:
    chat = chat or {}
    keep_btn = "Keep: Best quality" if keep_of(chat) == "best" else "Keep: Oldest post"
    sim_btn = "Other qualities: On" if similar_of(chat) else "Other qualities: Off"
    return Markup(inline_keyboard=[
        [Btn(text=keep_btn, callback_data=f"opt:{chat_id}:keep"),
         Btn(text=sim_btn, callback_data=f"opt:{chat_id}:sim")],
        [Btn(text="Dry run", callback_data=f"dry:{chat_id}:0"),
         Btn(text="Clean history", callback_data=f"ask:{chat_id}:0")],
        [Btn(text="Last 500", callback_data=f"ask:{chat_id}:500"),
         Btn(text="Last 2000", callback_data=f"ask:{chat_id}:2000")],
        [Btn(text="Reset data", callback_data=f"rst:{chat_id}"),
         Btn(text="Refresh", callback_data=f"chat:{chat_id}")],
        [Btn(text="‹ My Chats", callback_data="nav:chats:0")],
    ])


def confirm_kb(chat_id: int, limit: int) -> Markup:
    return Markup(inline_keyboard=[
        [Btn(text="Delete duplicates", callback_data=f"run:{chat_id}:{limit}")],
        [Btn(text="Dry run first", callback_data=f"dry:{chat_id}:{limit}"),
         Btn(text="Cancel", callback_data=f"chat:{chat_id}")],
    ])


def reset_kb(chat_id: int) -> Markup:
    return Markup(inline_keyboard=[
        [Btn(text="Reset", callback_data=f"rstok:{chat_id}"), Btn(text="Cancel", callback_data=f"chat:{chat_id}")],
    ])


def progress_kb(chat_id: int) -> Markup:
    return Markup(inline_keyboard=[[Btn(text="Stop", callback_data=f"stop:{chat_id}")]])


def report_kb(chat_id: int, dry: bool, limit: int, has_dups: bool) -> Markup:
    rows = []
    if dry and has_dups:
        rows.append([Btn(text="Delete these duplicates", callback_data=f"run:{chat_id}:{limit}")])
    rows.append([Btn(text="‹ Chat settings", callback_data=f"chat:{chat_id}")])
    return Markup(inline_keyboard=rows)


def open_panel_kb(bot_username: str, chat_id: int) -> Markup:
    return Markup(inline_keyboard=[[Btn(text="Open settings", url=f"https://t.me/{bot_username}?start=chats")]])
