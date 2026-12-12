import os
from pathlib import Path
from dotenv import load_dotenv

# Base Directory
BASE_DIR = Path(__file__).resolve().parent

# Load .env file
load_dotenv(dotenv_path=BASE_DIR / ".env")

def get_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key, "").strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off"):
        return False
    return default

# General
DRY_RUN = get_bool("DRY_RUN", True)
PORT = int(os.getenv("PORT", "5050"))
CHECK_INTERVAL_MINUTES = int(os.getenv("CHECK_INTERVAL_MINUTES", "15"))
MAX_CAROUSEL_PAGES = int(os.getenv("MAX_CAROUSEL_PAGES", "10"))

# University Branding & Settings
UNIVERSITY_NAME = os.getenv("UNIVERSITY_NAME", "South Asian University").strip()
UNIVERSITY_SHORT_NAME = os.getenv("UNIVERSITY_SHORT_NAME", "SAU").strip()
UNIVERSITY_WEBSITE = os.getenv("UNIVERSITY_WEBSITE", "https://sau.int").strip()
SITE_DOMAIN = os.getenv("SITE_DOMAIN", "southasianuni.com").strip()
UNIVERSITY_TAGLINE = os.getenv(
    "UNIVERSITY_TAGLINE",
    "Automated Instagram & Telegram Notice Control Center"
).strip()
UNIVERSITY_CITY = os.getenv("UNIVERSITY_CITY", "New Delhi").strip()

# Admin Security & Session Auth (NEVER commit real passwords or hashes to GitHub!)
# Set ADMIN_PASSWORD_HASH (recommended, PBKDF2 salted hash) or ADMIN_PASSWORD in .env / Railway Variables.
import secrets as _secrets
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()
ADMIN_PASSWORD_HASH = os.getenv("ADMIN_PASSWORD_HASH", "").strip()
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "").strip() or _secrets.token_hex(32)
HAS_PERSISTENT_SECRET_KEY = bool(os.getenv("FLASK_SECRET_KEY", "").strip())

# Instagram
INSTAGRAM_ENABLED = get_bool("INSTAGRAM_ENABLED", False)
INSTAGRAM_USERNAME = os.getenv("INSTAGRAM_USERNAME", "").strip()
INSTAGRAM_PASSWORD = os.getenv("INSTAGRAM_PASSWORD", "").strip()
INSTAGRAM_SESSION_ID = os.getenv("INSTAGRAM_SESSION_ID", "").strip()
USE_GRAPH_API = get_bool("USE_GRAPH_API", False)
INSTAGRAM_ACCOUNT_ID = os.getenv("INSTAGRAM_ACCOUNT_ID", "").strip()
FACEBOOK_ACCESS_TOKEN = os.getenv("FACEBOOK_ACCESS_TOKEN", "").strip()
INSTAGRAM_HASHTAGS = os.getenv(
    "INSTAGRAM_HASHTAGS",
    "#University #Notice #CollegeUpdate #HigherEducation #Admissions"
).strip()

# Buffer
USE_BUFFER = get_bool("USE_BUFFER", True)
BUFFER_ACCESS_TOKEN = os.getenv("BUFFER_ACCESS_TOKEN", "").strip()
BUFFER_CHANNEL_ID = os.getenv("BUFFER_CHANNEL_ID", "").strip()

# Telegram
TELEGRAM_ENABLED = get_bool("TELEGRAM_ENABLED", False)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_CHANNEL = os.getenv("TELEGRAM_CHANNEL", "").strip()
if not TELEGRAM_CHANNEL and TELEGRAM_CHAT_ID:
    for part in TELEGRAM_CHAT_ID.split(","):
        p = part.strip()
        if p.startswith("@"):
            TELEGRAM_CHANNEL = p
            break
if not TELEGRAM_CHANNEL:
    TELEGRAM_CHANNEL = f"@{INSTAGRAM_USERNAME}" if INSTAGRAM_USERNAME else "@channel"

# Discord
DISCORD_ENABLED = get_bool("DISCORD_ENABLED", False)
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

# Directories & Database (supports optional DATA_DIR volume on Railway, e.g. DATA_DIR=/data)
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOADS_DIR = DATA_DIR / "downloads"
OUTPUT_DIR = DATA_DIR / "output"
UPLOADS_DIR = DATA_DIR / "uploads"
DB_FILENAME = os.getenv(
    "DB_FILENAME",
    "sau_announcements.db"
).strip()
DB_PATH = DATA_DIR / DB_FILENAME

DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
