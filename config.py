import os
from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("true", "1", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _ids(*names: str):
    out = []
    for n in names:
        for x in os.getenv(n, "").split(","):
            x = x.strip()
            if x.lstrip("-").isdigit():
                out.append(int(x))
    return out


# Telegram
API_ID = _int("API_ID", 0)
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_IDS = _ids("OWNER_IDS", "AUTH_USERS")

# Database
MONGO_URI = os.getenv("MONGO_URI", "").strip()
DB_PATH = os.getenv("DB_PATH", "data/bot.db")
DB_CHANNEL_ID = _int("DB_CHANNEL_ID", 0)
BACKUP_INTERVAL = _int("BACKUP_INTERVAL", 300)
DATABASE_NAME = os.getenv("DATABASE_NAME", "telegram_duplicate_remover")
RECORD_TTL_DAYS = _int("RECORD_TTL_DAYS", 30)
MAX_RECORDS_PER_CHAT = _int("MAX_RECORDS_PER_CHAT", 20000)
DB_SOFT_LIMIT_MB = _int("DB_SOFT_LIMIT_MB", 380)
AUTO_WIPE_AFTER_CLEAN = _bool("AUTO_WIPE_AFTER_CLEAN", "True")
DROP_LEGACY_DATA = _bool("DROP_LEGACY_DATA", "True")

# Safety
MIN_FILE_SIZE = _int("MIN_FILE_SIZE", 20480)
VERIFY_ORIGINAL = _bool("VERIFY_ORIGINAL", "True")
DELAY = float(os.getenv("DELAY", 0))

# Duplicate matching
KEEP_POLICY = "oldest" if os.getenv("KEEP_POLICY", "best").strip().lower() == "oldest" else "best"
MATCH_QUALITY_VARIANTS = _bool("MATCH_QUALITY_VARIANTS", "True")
VIDEO_PICTURE_DISTANCE = _int("VIDEO_PICTURE_DISTANCE", 8)
PHOTO_PICTURE_DISTANCE = _int("PHOTO_PICTURE_DISTANCE", 3)
PICTURE_VETO_DISTANCE = _int("PICTURE_VETO_DISTANCE", 20)
MIN_PICTURE_CONTRAST = _float("MIN_PICTURE_CONTRAST", 6.0)
ASPECT_TOLERANCE = _float("ASPECT_TOLERANCE", 0.03)
MIN_VARIANT_SECONDS = _int("MIN_VARIANT_SECONDS", 3)
THUMB_WORKERS = _int("THUMB_WORKERS", 4)

# Chat tidiness
TIDY_EVERY_N_ACTIONS = _int("TIDY_EVERY_N_ACTIONS", 3)
GROUP_REPLY_TTL = _int("GROUP_REPLY_TTL", 60)

# Uptime
PORT = _int("PORT", 8080)
KEEPALIVE_URL = os.getenv("KEEPALIVE_URL", "").strip()
PING_INTERVAL = _int("PING_INTERVAL", 240)

# Jobs
AUTO_CLEAN_ON_ADD = _bool("AUTO_CLEAN_ON_ADD", "True")
MAX_PARALLEL_CLEANS = _int("MAX_PARALLEL_CLEANS", 2)
