# Duplicate Media Remover Bot

Telegram bot that removes duplicate photos, videos, audio, documents, GIFs and voice notes from channels and groups.

## Features
- Keeps the best quality copy: 360p, 480p, 720p and 1080p versions of the same video leave only the 1080p one.
- Detects exact copies, forwards, and the same media in another resolution, size or bitrate.
- Never matches different episodes, parts or languages.
- Starts cleaning automatically when added to a channel or group, then watches new posts.
- Per-chat settings: keep best quality or oldest post, other-quality matching on/off.
- Each user only sees their own chats.

## Usage
1. Open the bot, send `/start`, tap **Add to Channel** or **Add to Group**.
2. Confirm. Progress and the report are sent to you in private chat.

Commands: `/menu /chats /clean /reset /stats /help /commands /about /ping`
In groups/channels (admins): `/clean [dry] [N]`, `/reset`, `/check`, `/del`, `/purge N`, `/stats`.

## Setup
```bash
cp .env.example .env
pip install -r requirements.txt
python bot.py
```
Docker: `docker compose up -d --build`

## Configuration
See `.env.example`. Set `AUTO_CLEAN_ON_ADD=False` to review with a dry run before cleaning.

## Tests
```bash
pip install pytest mongomock-motor
python -m pytest tests
```
