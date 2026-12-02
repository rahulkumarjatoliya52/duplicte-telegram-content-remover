# 🧹 Duplicate Media Remover Bot

Telegram bot that removes duplicate **photos, videos, audio, documents, GIFs and voice notes** from channels and groups, and never deletes the original.

## Highlights
- **Keeps the best quality:** the same video posted in 360p, 480p, 720p and 1080p? The 1080p copy stays and the rest are deleted, whatever order they were posted in. Works for photos (other size), audio (other bitrate) and files (`Movie.720p.mkv` / `Movie.1080p.mkv`) too. Per chat you can switch to "keep the oldest post" or "exact copies only".
- **Multi-factor detection:** exact copies by Telegram file ID, exact size + resolution + duration, or the same forwarded post. Other-quality copies by length + shape + a picture fingerprint of the thumbnail, or the title with quality words (720p, x265, WEB-DL...) removed.
- **Safety vetoes:** different episode/part numbers, different languages, clearly different pictures, or blank/black thumbnails never match. History cleans decide only after the whole chat is analysed, and a Dry Run shows `#12 360p ➜ #40 1080p` before anything is deleted.
- **Original check:** before a live delete, the bot verifies the original message still exists. Any doubt means the file is kept.
- **Private per user:** each user only sees chats they added/own. Others can never see or clean them.
- **Tiny database (512 MB friendly):** history scans run in memory and store nothing. Live-detection records are small integers that expire (TTL), are capped per chat, wiped after every clean, and removed when the bot leaves a chat. A global size guard purges the oldest data above `DB_SOFT_LIMIT_MB`.
- **Clean chats:** in private chat, every 3rd action deletes older messages above the newest one. In groups/channels, bot replies and command messages auto-disappear.
- **24/7 uptime:** built-in web server (`/health`), self-ping, auto-restart supervisor with backoff, Docker healthcheck.
- **Professional UI:** inline menus, chat panels, progress bar with ⏹ Stop, dry-run reports with a one-tap "Delete these duplicates", confirmation before any destructive action.

## Using it (zero setup)
1. Open the bot ➜ `/start` ➜ tap **➕ Add to Channel** or **➕ Add to Group** and confirm.
2. That's it. You get "✅ Added", the same message turns into a live progress bar, then the report
   (or an error with the exact fix and a **🔄 Try again** button). New posts are watched 24/7.
   Added without the *Delete Messages* right? The bot tells you how to fix it and starts by itself once you save.

Want to review first? Set `AUTO_CLEAN_ON_ADD=False` and use **My Chats ➜ Dry Run ➜ Delete these duplicates**.

Commands: `/menu /chats /clean /reset /stats /help /commands /about /ping`
In groups/channels (admins): `/clean [dry] [N]`, `/reset`, `/check`, `/del`, `/purge N`, `/stats`.

## Setup
```bash
cp .env.example .env     # fill API_ID, API_HASH, BOT_TOKEN, MONGO_URI, OWNER_IDS
pip install -r requirements.txt
python bot.py
```
Docker: `docker compose up -d --build`

## Keeping the bot awake on free hosts
The bot opens `PORT` and pings its own public URL every `PING_INTERVAL` seconds. On Render, Koyeb, Railway, Fly and Heroku the URL is detected automatically; elsewhere set `KEEPALIVE_URL`. For extra safety add a free external monitor (UptimeRobot or cron-job.org) hitting `https://YOUR-URL/health` every 5 minutes.

## Configuration
See `.env.example`. Important values: `RECORD_TTL_DAYS` (7), `MAX_RECORDS_PER_CHAT` (20000), `DB_SOFT_LIMIT_MB` (380), `AUTO_WIPE_AFTER_CLEAN` (True), `TIDY_EVERY_N_ACTIONS` (3), `GROUP_REPLY_TTL` (60).

Quality variants: `KEEP_POLICY` (`best` or `oldest`), `MATCH_QUALITY_VARIANTS` (True), `VIDEO_PICTURE_DISTANCE` (8), `PHOTO_PICTURE_DISTANCE` (3), `PICTURE_VETO_DISTANCE` (20), `ASPECT_TOLERANCE` (0.03), `MIN_VARIANT_SECONDS` (3). These are defaults; each chat changes Keep / Other qualities from its panel.

## Tests
```bash
pip install -r requirements.txt pytest mongomock-motor
python -m pytest tests
```

> ⚠️ Never share your `.env`. If it was shared, rotate the bot token and database password.
