# Duplicate Media Remover

![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![aiogram](https://img.shields.io/badge/aiogram-3.x-blue)
![Database](https://img.shields.io/badge/database-SQLite%20%7C%20MongoDB-green)
![Docker](https://img.shields.io/badge/docker-ready-blue)

A Telegram bot that removes duplicate media from channels and groups and keeps the best quality copy.

## Features
- Removes duplicate photos, videos, GIFs, audio, voice notes and documents
- Keeps the highest quality version when the same media is posted in several resolutions or bitrates
- Cleans the full history of a chat when the bot is added, then monitors new and edited posts
- Shows live progress and a report in private chat, with a dry-run mode for review
- Per-chat settings: keep the best quality or the oldest post, and enable or disable quality matching
- Each user manages only the chats they added
- Works without an external database: SQLite with automatic backups to a Telegram channel, or MongoDB

## How it works
A post is treated as a duplicate when it matches another post by one of the following:

| Match | Criteria |
|---|---|
| Same file | Telegram file ID, or identical size, resolution and duration |
| Same forward | Forwarded from the same original post |
| Video in another quality | Same duration and aspect ratio, plus a matching thumbnail or title |
| Photo in another size | Matching image fingerprint and aspect ratio |
| Audio in another bitrate | Same title and duration |
| Document in another quality | Same file name after removing quality tags (`720p`, `x265`, `WEB-DL`) |

Posts with different episode or part numbers, different languages, or clearly different thumbnails are never matched. When duplicates are found, the copy with the highest resolution, then bitrate, then file size is kept.

## Requirements
- Python 3.11+
- A private Telegram channel for database backups (recommended), or MongoDB
- A bot token from [@BotFather](https://t.me/BotFather)
- `API_ID` and `API_HASH` from [my.telegram.org](https://my.telegram.org)

## Getting started

### Configuration
Copy `.env.example` to `.env` and fill in the required values.

| Parameter | Description | Default |
|---|---|---|
| `BOT_TOKEN` | Bot token from BotFather | required |
| `API_ID` | Telegram API ID | required |
| `API_HASH` | Telegram API hash | required |
| `DB_CHANNEL_ID` | Private channel used to store database backups | none |
| `OWNER_IDS` | Comma-separated user IDs with access to global statistics | none |

### Optional configuration

| Parameter | Description | Default |
|---|---|---|
| `MONGO_URI` | MongoDB connection string; when set, MongoDB is used instead of SQLite | none |
| `DATABASE_NAME` | MongoDB database name | `telegram_duplicate_remover` |
| `DB_PATH` | SQLite database file | `data/bot.db` |
| `BACKUP_INTERVAL` | Seconds between backups when data has changed | `300` |
| `AUTO_CLEAN_ON_ADD` | Clean the history automatically when the bot is added | `True` |
| `KEEP_POLICY` | Copy to keep: `best` or `oldest` | `best` |
| `MATCH_QUALITY_VARIANTS` | Treat other-quality copies as duplicates | `True` |
| `VERIFY_ORIGINAL` | Confirm the kept post still exists before deleting a copy | `True` |
| `MIN_FILE_SIZE` | Minimum size in bytes for size-based matching | `20480` |
| `VIDEO_PICTURE_DISTANCE` | Maximum thumbnail difference for videos (0-64) | `8` |
| `PHOTO_PICTURE_DISTANCE` | Maximum image difference for photos (0-64) | `3` |
| `RECORD_TTL_DAYS` | Days a stored record is kept without activity | `30` |
| `MAX_RECORDS_PER_CHAT` | Maximum stored records per chat | `20000` |
| `DB_SOFT_LIMIT_MB` | Database size at which the oldest records are removed | `380` |
| `MAX_PARALLEL_CLEANS` | Number of chats cleaned at the same time | `2` |
| `GROUP_REPLY_TTL` | Seconds before bot replies in groups are deleted (0 keeps them) | `60` |
| `PORT` | Port of the health check server | `8080` |
| `KEEPALIVE_URL` | Public URL pinged to keep free hosts awake | auto-detected |

### Database
By default the bot stores its data in SQLite. Hosts with temporary disks, such as Render, wipe this file on every restart, so the bot keeps a backup in a private Telegram channel:

1. Create a private channel and add the bot as an admin with **Post Messages**, **Edit Messages** and **Delete Messages**.
2. Copy the channel ID shown in the bot's confirmation message (it starts with `-100`) into `DB_CHANNEL_ID`.
3. Restart the bot.

The bot uploads the database to the channel when data changes and on shutdown, and pins the latest copy. On startup, if the local file is missing, it restores the pinned backup. To use MongoDB instead, set `MONGO_URI`.

### Installing

#### From source
```bash
git clone https://github.com/rahulkumarjatoliya52/duplicte-telegram-content-remover.git
cd duplicte-telegram-content-remover
cp .env.example .env
pip install -r requirements.txt
python bot.py
```

#### Docker Compose
```bash
docker compose up -d --build
```

## Usage
1. Send `/start` to the bot and tap **Add to Channel** or **Add to Group**.
2. Confirm the admin rights. The bot needs **Delete Messages**, and **Post Messages** in channels.
3. Cleaning starts automatically. Progress and the final report are sent in private chat.

### Commands

| Command | Where | Description |
|---|---|---|
| `/start` | Private | Main menu |
| `/chats` | Private | Manage your channels and groups |
| `/stats` | Private | Duplicates removed and space freed |
| `/help` | Private | How the bot works |
| `/clean [dry] [N]` | Group, channel | Clean the history, or the last `N` messages; `dry` shows a report without deleting |
| `/check` | Group | Reply to a media message to see whether it is a duplicate |

## Project structure
```
bot.py                 Handlers, live detection and clean jobs
duplicate_detector.py  Matching rules and quality ranking
history_cleaner.py     Full history scan
database.py            Storage selection and MongoDB backend
sqlite_db.py           SQLite backend
backup.py              Database backups to a Telegram channel
ui.py                  Messages and keyboards
keepalive.py           Health check server
tests/                 Test suite
```

## Testing
```bash
pip install pytest mongomock-motor
python -m pytest tests
```
