import os
import re
import sys
import json
import hmac
import uuid
import time
import secrets
import threading
import logging
from collections import defaultdict
from functools import wraps
from urllib.parse import urlparse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Dict, Any, List
from flask import (
    Flask, render_template, jsonify, request, send_from_directory,
    session, redirect, url_for, abort, make_response
)
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

from config import (
    BASE_DIR, DATA_DIR, OUTPUT_DIR, DOWNLOADS_DIR, PORT, CHECK_INTERVAL_MINUTES,
    INSTAGRAM_ENABLED, TELEGRAM_ENABLED, USE_BUFFER,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE, SITE_DOMAIN,
    UNIVERSITY_TAGLINE, UNIVERSITY_CITY, TELEGRAM_CHANNEL,
    INSTAGRAM_USERNAME, INSTAGRAM_HASHTAGS,
    ADMIN_USERNAME, ADMIN_PASSWORD, ADMIN_PASSWORD_HASH,
    FLASK_SECRET_KEY, HAS_PERSISTENT_SECRET_KEY
)
from storage import Storage
from papers_storage import (
    PapersStorage, PAPERS_UPLOAD_DIR, SUPPORT_UPLOAD_DIR, UNCATEGORIZED_COURSE_NAME
)
from scraper import UniversityScraper
from pdf_processor import process_announcement_media
from instagram_publisher import InstagramPublisher, generate_caption
from notifier import dispatch_notification
from link_importer import UniversalLinkImporter

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("web_app")

app = Flask(__name__, template_folder="templates", static_folder="static")
# Trust 1 proxy hop (Railway / Cloudflare / Nginx) so client IP & HTTPS scheme are accurate
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = FLASK_SECRET_KEY
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB max paper upload
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("FORCE_HTTPS"))
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# ==========================================
# Security: Rate Limiting, CSRF & Headers
# ==========================================
_rate_lock = threading.Lock()
_login_failures: Dict[str, List[float]] = defaultdict(list)
_global_login_failures: List[float] = []
_upload_attempts: Dict[str, List[float]] = defaultdict(list)
_rec_attempts: Dict[str, List[float]] = defaultdict(list)

LOGIN_MAX_FAILURES = 5
GLOBAL_LOGIN_MAX_FAILURES = 15
LOGIN_WINDOW_SECONDS = 15 * 60   # 15-minute lockout window
UPLOAD_MAX_PER_HOUR = 12
UPLOAD_WINDOW_SECONDS = 60 * 60  # 1-hour upload window
REC_MAX_PER_HOUR = 5

def check_global_login_lock() -> Optional[int]:
    now = time.time()
    with _rate_lock:
        recent = [t for t in _global_login_failures if now - t < LOGIN_WINDOW_SECONDS]
        _global_login_failures[:] = recent
        if len(recent) >= GLOBAL_LOGIN_MAX_FAILURES:
            oldest = min(recent)
            return max(1, int(LOGIN_WINDOW_SECONDS - (now - oldest)))
    return None

def record_global_login_failure():
    with _rate_lock:
        _global_login_failures.append(time.time())

def get_client_ip() -> str:
    return (request.remote_addr or "unknown").strip()

def check_rate_limit(bucket: Dict[str, List[float]], ip: str, limit: int, window_sec: int) -> Optional[int]:
    """Return remaining wait seconds if rate limited, else None."""
    now = time.time()
    with _rate_lock:
        recent = [t for t in bucket[ip] if now - t < window_sec]
        bucket[ip] = recent
        if len(recent) >= limit:
            oldest = min(recent)
            return max(1, int(window_sec - (now - oldest)))
    return None

def record_rate_event(bucket: Dict[str, List[float]], ip: str):
    with _rate_lock:
        bucket[ip].append(time.time())

def clear_rate_events(bucket: Dict[str, List[float]], ip: str):
    with _rate_lock:
        bucket.pop(ip, None)

def get_csrf_token() -> str:
    tok = session.get("csrf_token")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["csrf_token"] = tok
    return tok

def is_same_origin_request() -> bool:
    """Verify Origin or Referer matches current host on state-changing admin API requests (CSRF defense)."""
    origin = request.headers.get("Origin")
    referer = request.headers.get("Referer")
    expected_host = request.host.lower()
    if origin:
        parsed = urlparse(origin)
        return (parsed.netloc or "").lower() == expected_host
    if referer:
        parsed = urlparse(referer)
        return (parsed.netloc or "").lower() == expected_host
    # Allow non-browser / direct API clients with valid session cookie only when neither header is sent
    return True

def is_safe_http_url(url: Optional[str]) -> bool:
    if not url:
        return True
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)

def get_admin_session_version() -> str:
    try:
        sv = papers_storage.get_setting("admin_session_version", "").strip()
        if not sv:
            sv = secrets.token_hex(12)
            papers_storage.set_setting("admin_session_version", sv)
        return sv
    except Exception:
        return "v1"

def rotate_admin_session_version() -> str:
    sv = secrets.token_hex(12)
    papers_storage.set_setting("admin_session_version", sv)
    return sv

def get_live_admin_username() -> str:
    try:
        db_user = (papers_storage.get_setting("admin_username", "") or "").strip()
        if db_user:
            return db_user
    except Exception:
        pass
    return (os.getenv("ADMIN_USERNAME", "") or ADMIN_USERNAME or "admin").strip()

def get_admin_password_source() -> tuple:
    """
    Returns (mode, value) where mode is one of:
      'db_hash'      - PBKDF2/scrypt salted hash saved via Admin Dashboard
      'env_hash'     - Salted hash from ADMIN_PASSWORD_HASH env variable
      'env_plain'    - Explicit plaintext ADMIN_PASSWORD env variable (disallowing default)
      'unconfigured' - No password set; login is locked for safety!
    """
    try:
        db_hash = (papers_storage.get_setting("admin_password_hash", "") or "").strip()
        if db_hash:
            return ("db_hash", db_hash)
    except Exception:
        pass

    env_hash = (os.getenv("ADMIN_PASSWORD_HASH", "") or ADMIN_PASSWORD_HASH or "").strip()
    if env_hash:
        return ("env_hash", env_hash)

    env_plain = (os.getenv("ADMIN_PASSWORD", "") or ADMIN_PASSWORD or "").strip()
    if env_plain and env_plain != "change-me-in-env":
        return ("env_plain", env_plain)

    return ("unconfigured", "")

def verify_admin_credentials(username: str, password: str) -> tuple:
    """Returns (is_valid: bool, mode: str)."""
    expected_user = get_live_admin_username()
    mode, secret_val = get_admin_password_source()
    if mode == "unconfigured":
        return (False, mode)

    user_ok = hmac.compare_digest(username, expected_user)
    if mode in ("db_hash", "env_hash"):
        try:
            pass_ok = check_password_hash(secret_val, password)
        except Exception:
            pass_ok = False
    else:
        pass_ok = hmac.compare_digest(password, secret_val)

    return (bool(user_ok and pass_ok), mode)

def validate_strong_password(pwd: str) -> Optional[str]:
    if len(pwd) < 10:
        return "New password must be at least 10 characters long."
    if len(pwd) > 128:
        return "New password must be 128 characters or fewer."
    if not any(c.isupper() for c in pwd):
        return "New password must include at least 1 uppercase letter (A-Z)."
    if not any(c.islower() for c in pwd):
        return "New password must include at least 1 lowercase letter (a-z)."
    if not any(c.isdigit() for c in pwd):
        return "New password must include at least 1 number (0-9)."
    if not any(not c.isalnum() for c in pwd):
        return "New password must include at least 1 special character (e.g. @, #, !, $)."
    return None

def is_admin_logged_in() -> bool:
    if session.get("is_admin") is not True:
        return False
    sv = session.get("sv")
    if sv and sv != get_admin_session_version():
        session.clear()
        return False
    return True

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_admin_logged_in():
            if request.path.startswith("/api/"):
                return jsonify({"success": False, "error": "Admin login required"}), 401
            return redirect(url_for("admin_login", next=request.full_path.rstrip("?")))
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not is_same_origin_request():
            logger.warning(f"Blocked cross-origin admin {request.method} {request.path} from {get_client_ip()}")
            return jsonify({"success": False, "error": "Cross-origin request blocked (CSRF protection)"}), 403
        return f(*args, **kwargs)
    return decorated

@app.after_request
def apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if app.config.get("SESSION_COOKIE_SECURE"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.path.startswith("/admin") or request.path.startswith("/api/admin") or (
        request.path.startswith("/api/") and not request.path.startswith("/api/public/")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response

@app.context_processor
def inject_globals():
    support_cfg = {}
    try:
        support_cfg = papers_storage.get_support_settings()
    except Exception:
        support_cfg = {}
    return {
        "UNIVERSITY_NAME": UNIVERSITY_NAME,
        "UNIVERSITY_SHORT_NAME": UNIVERSITY_SHORT_NAME,
        "UNIVERSITY_WEBSITE": UNIVERSITY_WEBSITE,
        "SITE_DOMAIN": SITE_DOMAIN,
        "UNIVERSITY_TAGLINE": UNIVERSITY_TAGLINE,
        "UNIVERSITY_CITY": UNIVERSITY_CITY,
        "TELEGRAM_CHANNEL": TELEGRAM_CHANNEL,
        "INSTAGRAM_USERNAME": INSTAGRAM_USERNAME,
        "INSTAGRAM_HASHTAGS": INSTAGRAM_HASHTAGS,
        "USE_BUFFER": USE_BUFFER,
        "TELEGRAM_ENABLED": TELEGRAM_ENABLED,
        "INSTAGRAM_ENABLED": INSTAGRAM_ENABLED,
        "IS_ADMIN": is_admin_logged_in(),
        "CSRF_TOKEN": get_csrf_token(),
        "SUPPORT_ENABLED": bool(support_cfg.get("support_page_enabled")),
        "SUPPORT_HOME_ENABLED": bool(support_cfg.get("support_page_enabled") and support_cfg.get("support_home_enabled")),
        "DONATION_BOX_ENABLED": bool(support_cfg.get("support_page_enabled") and support_cfg.get("donation_box_enabled")),
        "SUPPORT_NAV_LABEL": support_cfg.get("support_nav_label") or "Support & Events",
    }

@app.route("/api/config", methods=["GET"])
@admin_required
def api_get_config():
    return jsonify({
        "university_name": UNIVERSITY_NAME,
        "university_short_name": UNIVERSITY_SHORT_NAME,
        "university_website": UNIVERSITY_WEBSITE,
        "site_domain": SITE_DOMAIN,
        "university_tagline": UNIVERSITY_TAGLINE,
        "university_city": UNIVERSITY_CITY,
        "telegram_channel": TELEGRAM_CHANNEL,
        "instagram_username": INSTAGRAM_USERNAME,
        "instagram_hashtags": INSTAGRAM_HASHTAGS,
        "use_buffer": USE_BUFFER
    })

storage = Storage()
papers_storage = PapersStorage()
scraper = UniversityScraper()
publisher = InstagramPublisher()

# Memory cache & background auto-sync state
cached_notices = []
scrape_lock = threading.Lock()
ig_sync_lock = threading.Lock()
last_scrape_time: Optional[datetime] = None
last_ig_sync_time: Optional[datetime] = None
last_scrape_error: Optional[str] = None
is_scraping: bool = False
is_ig_syncing: bool = False
AUTO_SYNC_INTERVAL_MINUTES = min(5, max(2, CHECK_INTERVAL_MINUTES))
IG_SYNC_INTERVAL_MINUTES = max(15, int(os.getenv("IG_SYNC_INTERVAL_MINUTES", "30")))
CACHE_TTL_SECONDS = AUTO_SYNC_INTERVAL_MINUTES * 60

def run_sau_sync(reason: str = "manual") -> int:
    """Thread-safe sync of all SAU feeds into SQLite DB and memory cache."""
    global cached_notices, last_scrape_time, last_scrape_error, is_scraping
    if not scrape_lock.acquire(blocking=(reason == "manual")):
        logger.info(f"Sync ({reason}) skipped because another sync is already in progress.")
        return len(cached_notices)
    try:
        is_scraping = True
        logger.info(f"[{reason}] Scraping fresh updates from {UNIVERSITY_WEBSITE}...")
        scraped = scraper.scrape_all_latest()
        if scraped:
            for item in scraped:
                saved_id = storage.save_announcement(item)
                item["id"] = saved_id
            cached_notices = scraped
            last_scrape_time = datetime.now()
            last_scrape_error = None
            logger.info(f"[{reason}] Successfully synced {len(scraped)} updates from {UNIVERSITY_SHORT_NAME}")
            return len(scraped)
        else:
            last_scrape_time = datetime.now()
            logger.warning(f"[{reason}] Scraper returned 0 items from {UNIVERSITY_SHORT_NAME}")
            return 0
    except Exception as e:
        last_scrape_error = str(e)
        logger.error(f"[{reason}] Error scraping announcements: {e}")
        return 0
    finally:
        is_scraping = False
        scrape_lock.release()

def run_instagram_sync(account: Optional[str] = None, reason: str = "auto_background") -> int:
    """Thread-safe auto-sync of latest posts from target @southasianuniversity Instagram profile."""
    global last_ig_sync_time, is_ig_syncing
    if not ig_sync_lock.acquire(blocking=(reason == "manual")):
        logger.info(f"Instagram sync ({reason}) skipped because another IG sync is already in progress.")
        return 0
    try:
        is_ig_syncing = True
        target = (account or os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity")).strip().lstrip("@")
        logger.info(f"[{reason}] Auto-syncing latest Instagram posts from @{target}...")
        imported = ig_monitor.scan_target_account(target, limit=10)
        last_ig_sync_time = datetime.now()
        logger.info(f"[{reason}] Instagram sync finished: {len(imported)} new post(s) imported from @{target}.")
        return len(imported)
    except Exception as e:
        logger.error(f"[{reason}] Instagram auto-sync error: {e}")
        return 0
    finally:
        is_ig_syncing = False
        ig_sync_lock.release()

def _background_auto_sync_loop():
    """Daemon thread that keeps portal synced with sau.int automatically."""
    time.sleep(2)
    while True:
        try:
            run_sau_sync("auto_background")
        except Exception as e:
            logger.error(f"Background auto-sync error: {e}")
        time.sleep(AUTO_SYNC_INTERVAL_MINUTES * 60)

def _background_ig_sync_loop():
    """Daemon thread that keeps /admin/instagram synced with @southasianuniversity automatically."""
    time.sleep(25)
    while True:
        try:
            run_instagram_sync(reason="auto_background")
        except Exception as e:
            logger.error(f"Background Instagram auto-sync error: {e}")
        time.sleep(IG_SYNC_INTERVAL_MINUTES * 60)

_auto_sync_started = False
def start_background_auto_sync():
    global _auto_sync_started
    if not _auto_sync_started:
        _auto_sync_started = True
        t1 = threading.Thread(target=_background_auto_sync_loop, daemon=True, name="sau-auto-sync")
        t1.start()
        t2 = threading.Thread(target=_background_ig_sync_loop, daemon=True, name="sau-ig-auto-sync")
        t2.start()
        logger.info(
            f"Started auto-sync threads: sau.int every {AUTO_SYNC_INTERVAL_MINUTES}m, "
            f"Instagram (@southasianuniversity) every {IG_SYNC_INTERVAL_MINUTES}m."
        )

def categorize_date(date_str: str) -> str:
    """Categorize date as today, yesterday, this_week, or older."""
    if not date_str:
        return "older"
    try:
        dt = datetime.strptime(date_str.split(" ")[0], "%Y-%m-%d").date()
        today = datetime.now().date()
        diff = (today - dt).days
        if diff <= 0:
            return "today"
        elif diff == 1:
            return "yesterday"
        elif diff <= 7:
            return "this_week"
        else:
            return "older"
    except Exception:
        return "older"

def format_upload_date(date_str: str) -> Dict[str, Any]:
    """
    Format date string into clean human-readable date & relative age.
    """
    if not date_str:
        return {"full": "Date Unknown", "relative": "Earlier Notice", "badge": "📁 Notice", "days_ago": 999}
    try:
        has_time = " " in date_str and len(date_str.split(" ")[1]) >= 4
        if has_time:
            dt = datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S")
            time_part = dt.strftime("%I:%M %p")
        else:
            dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
            time_part = ""

        today = datetime.now().date()
        diff = (today - dt.date()).days

        full_str = dt.strftime("%d %b %Y") + (f", {time_part}" if time_part else "")

        if diff <= 0:
            relative = f"Today{(' • ' + time_part) if time_part else ''}"
            badge = "🟢 Uploaded Today"
        elif diff == 1:
            relative = f"Yesterday{(' • ' + time_part) if time_part else ''}"
            badge = "🔵 Yesterday"
        elif diff <= 7:
            relative = f"{diff} days ago"
            badge = f"🟣 {diff}d ago"
        elif diff <= 30:
            weeks = max(1, diff // 7)
            relative = f"{weeks} week{'s' if weeks > 1 else ''} ago"
            badge = dt.strftime("%d %b %Y")
        elif diff <= 365:
            months = max(1, diff // 30)
            relative = f"{months} month{'s' if months > 1 else ''} ago"
            badge = dt.strftime("%d %b %Y")
        else:
            years = max(1, diff // 365)
            relative = f"{years} year(s) ago"
            badge = dt.strftime("%d %b %Y")

        exact_date = dt.strftime("%d %B %Y")
        exact_time = dt.strftime("%I:%M:%S %p") if time_part else "Time Unknown"
        exact_datetime = f"{exact_date} at {exact_time}" if time_part else exact_date

        return {
            "full": full_str,
            "relative": relative,
            "badge": badge,
            "days_ago": diff,
            "exact_date": exact_date,
            "exact_time": exact_time,
            "exact_datetime": exact_datetime
        }
    except Exception:
        return {"full": date_str, "relative": "Circular", "badge": "📁 Notice", "days_ago": 999}

def get_notice_slides(ann_id: str):
    """Find all generated slide images for this notice."""
    notice_dir = OUTPUT_DIR / ann_id
    if not notice_dir.exists():
        return []
    slides = sorted([f.name for f in notice_dir.glob("*.jpg")])
    return [f"/slides/{ann_id}/{s}" for s in slides]

# ==========================================
# Public Student Portal & Admin Auth Routes
# ==========================================

@app.route("/health", methods=["GET"])
def health_check():
    """Fast lightweight healthcheck endpoint for Railway zero-downtime deploys."""
    return jsonify({
        "status": "ok",
        "service": SITE_DOMAIN,
        "sau_last_sync": last_scrape_time.isoformat() if last_scrape_time else None,
        "ig_last_sync": last_ig_sync_time.isoformat() if last_ig_sync_time else None
    }), 200

@app.route("/")
def public_home():
    tutorial_url = papers_storage.get_setting("youtube_tutorial_url", "")
    return render_template("public_home.html", youtube_tutorial_url=tutorial_url)

@app.route("/papers")
def public_papers_page():
    return render_template("public_papers.html")

@app.route("/library")
def public_library_page():
    return render_template("public_library.html")

@app.route("/support")
@app.route("/donate")
def public_support_page():
    cfg = papers_storage.get_support_settings()
    live_events = papers_storage.get_support_events(live_only=True) if cfg["support_page_enabled"] else []
    return render_template(
        "public_support.html",
        support_cfg=cfg,
        support_events=live_events
    )

@app.route("/uploads/support/<filename>")
def serve_support_asset(filename):
    safe_name = secure_filename(filename or "")
    if not safe_name or safe_name != filename:
        abort(400)
    if Path(safe_name).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        abort(400)
    resp = make_response(send_from_directory(SUPPORT_UPLOAD_DIR, safe_name))
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if is_admin_logged_in():
        return redirect(url_for("admin_dashboard"))
    error = None
    status_code = 200
    next_url = request.args.get("next") or request.form.get("next") or "/admin"
    if not next_url.startswith("/") or next_url.startswith("//"):
        next_url = "/admin"

    client_ip = get_client_ip()
    if request.method == "POST":
        ip_wait = check_rate_limit(_login_failures, client_ip, LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS)
        glob_wait = check_global_login_lock()
        wait_sec = ip_wait if ip_wait is not None else glob_wait
        if wait_sec is not None:
            mins = max(1, (wait_sec + 59) // 60)
            error = f"Too many failed login attempts. Locked for {mins} minute(s)."
            status_code = 429
            logger.warning(f"Blocked brute-force admin login from IP {client_ip} ({wait_sec}s remaining)")
            return render_template("admin_login.html", error=error, next_url=next_url), status_code

        # Validate CSRF token
        submitted_csrf = request.form.get("csrf_token") or ""
        expected_csrf = session.get("csrf_token") or ""
        if not expected_csrf or not hmac.compare_digest(submitted_csrf, expected_csrf):
            error = "Session expired or invalid form token. Please refresh and try again."
            status_code = 400
            logger.warning(f"CSRF mismatch on admin login from IP {client_ip}")
            return render_template("admin_login.html", error=error, next_url=next_url), status_code

        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        valid, mode = verify_admin_credentials(username, password)
        if mode == "unconfigured":
            error = "Admin login is locked for security. Please set ADMIN_PASSWORD_HASH (or ADMIN_PASSWORD) in Railway Variables."
            status_code = 503
            logger.error("Blocked admin login because ADMIN_PASSWORD / ADMIN_PASSWORD_HASH is not configured!")
            return render_template("admin_login.html", error=error, next_url=next_url), status_code

        if valid:
            clear_rate_events(_login_failures, client_ip)
            session.clear()  # Prevent session fixation
            session.permanent = True
            session["is_admin"] = True
            session["admin_user"] = username
            session["sv"] = get_admin_session_version()
            session["csrf_token"] = secrets.token_urlsafe(32)
            logger.info(f"Admin login succeeded for '{username}' from IP {client_ip} (auth={mode})")
            return redirect(next_url)
        else:
            record_rate_event(_login_failures, client_ip)
            record_global_login_failure()
            if not app.config.get("TESTING"):
                time.sleep(1.0)  # Slow down online brute-force attempts
            error = "Invalid username or password."
            status_code = 401
            logger.warning(f"Failed admin login attempt for '{username}' from IP {client_ip}")

    return render_template("admin_login.html", error=error, next_url=next_url), status_code

@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("public_home"))

@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_template("index.html")

@app.route("/admin/papers")
@admin_required
def admin_papers_page():
    return render_template("admin_papers.html")

@app.route("/admin/support")
@admin_required
def admin_support_page():
    return render_template("admin_support.html")

@app.route("/slides/<ann_id>/<filename>")
@admin_required
def serve_slide(ann_id, filename):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ann_id or ""):
        abort(400)
    folder = OUTPUT_DIR / ann_id
    return send_from_directory(folder, filename)

def get_notice_by_id(ann_id: str) -> Optional[dict]:
    """Retrieve notice by ID from memory cache or database fallback."""
    target = next((n for n in cached_notices if n["id"] == ann_id), None)
    if not target:
        db_item = storage.get_announcement(ann_id)
        if db_item:
            target = dict(db_item)
            try:
                target["attachments"] = json.loads(db_item.get("attachments_json") or "[]")
            except Exception:
                target["attachments"] = []
    else:
        # If in cached_notices, make sure latest DB fields like caption/posted_instagram are merged
        db_item = storage.get_announcement(ann_id)
        if db_item:
            target["caption"] = db_item.get("caption") or target.get("caption")
            target["posted_instagram"] = db_item.get("posted_instagram")
            target["notified"] = db_item.get("notified")
    return target

@app.route("/api/notices", methods=["GET"])
@admin_required
def api_get_notices():
    global cached_notices
    force_refresh = request.args.get("refresh", "false").lower() == "true"

    cache_stale = (
        last_scrape_time is None
        or (datetime.now() - last_scrape_time).total_seconds() > CACHE_TTL_SECONDS
    )

    if force_refresh:
        run_sau_sync("manual")
    elif cache_stale and not is_scraping:
        # Trigger fresh background sync so page renders instantly and updates live
        threading.Thread(target=run_sau_sync, args=("auto_ttl",), daemon=True).start()

    # Always fetch complete records from DB as ultimate source of truth
    db_items = storage.get_recent(150)
    
    # Merge DB items with memory cache items (in case of fresh unsaved metadata)
    items_map = {}
    for item in db_items:
        items_map[item["id"]] = dict(item)

    for item in cached_notices:
        if item["id"] in items_map:
            items_map[item["id"]].update({k: v for k, v in item.items() if v is not None})
        else:
            items_map[item["id"]] = item

    enriched = []
    for ann_id, item in items_map.items():
        title = item["title"]
        page_url = item.get("page_url", UNIVERSITY_WEBSITE)
        pdf_url = item.get("pdf_url")

        is_posted = bool(item.get("posted_instagram"))
        posted_instagram_at = item.get("posted_instagram_at")
        instagram_post_id = item.get("instagram_post_id")

        is_notified = bool(item.get("notified"))
        notified_at = item.get("notified_at")
        
        date_found = item.get("date_found") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        date_meta = format_upload_date(date_found)
        date_formatted = date_meta["full"]
        relative_time = date_meta["relative"]
        date_badge = date_meta["badge"]
        days_ago = date_meta["days_ago"]
        cat = categorize_date(date_found)

        slides = get_notice_slides(ann_id)

        # Telegram text preview with upload date
        tg_preview = (
            f"🎓 <b>New {UNIVERSITY_SHORT_NAME} Announcement!</b>\n\n"
            f"📌 <b>{title}</b>\n\n"
            f"📅 <b>Website Upload Date:</b> {date_formatted}\n"
            f"🔗 <a href='{page_url}'>View Announcement</a>\n"
        )
        if pdf_url:
            tg_preview += f"📄 <a href='{pdf_url}'>Direct PDF Link</a>\n"

        pdf_filename = Path(pdf_url).name if pdf_url else None

        enriched.append({
            "id": ann_id,
            "title": title,
            "page_url": page_url,
            "pdf_url": pdf_url,
            "pdf_filename": pdf_filename,
            "source": item.get("source", UNIVERSITY_SHORT_NAME),
            "date_found": date_found,
            "date_formatted": date_formatted,
            "relative_time": relative_time,
            "date_badge": date_badge,
            "days_ago": days_ago,
            "category": cat,
            "posted_instagram": is_posted,
            "posted_instagram_at": posted_instagram_at,
            "instagram_post_id": instagram_post_id,
            "notified": is_notified,
            "notified_at": notified_at,
            "slides": slides,
            "default_caption": generate_caption(item),
            "telegram_preview": tg_preview
        })

    # Sort all notices descending by real upload date (newest first)
    enriched.sort(key=lambda x: x.get("date_found", ""), reverse=True)

    return jsonify({
        "notices": enriched,
        "last_sync_at": last_scrape_time.strftime("%I:%M %p") if last_scrape_time else None,
        "is_scraping": is_scraping,
        "auto_sync_minutes": AUTO_SYNC_INTERVAL_MINUTES
    })

@app.route("/api/generate-slides", methods=["POST"])
@admin_required
def api_generate_slides():
    data = request.json or {}
    ann_id = data.get("id")
    target = get_notice_by_id(ann_id)
    if not target:
        return jsonify({"success": False, "error": "Notice not found"}), 404

    try:
        images, pdf_path = process_announcement_media(target)
        slides = get_notice_slides(ann_id)
        return jsonify({"success": True, "slides": slides, "count": len(slides)})
    except Exception as e:
        logger.error(f"Error generating slides for {ann_id}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/post-instagram", methods=["POST"])
@admin_required
def api_post_instagram():
    data = request.json or {}
    ann_id = data.get("id")
    custom_caption = data.get("caption")

    target = get_notice_by_id(ann_id)
    if not target:
        return jsonify({"success": False, "error": "Notice not found"}), 404

    try:
        # Ensure slides exist
        images, _ = process_announcement_media(target)
        if not images:
            return jsonify({"success": False, "error": "Could not generate slides for posting"}), 500

        # Upload
        logger.info(f"Posting {len(images)} slides to Instagram for notice '{target['title']}'...")
        str_paths = [str(p) for p in images]
        
        caption = custom_caption or target.get("caption") or generate_caption(target)

        if USE_BUFFER:
            from buffer_publisher import BufferPublisher
            bp = BufferPublisher()
            post_id = bp.publish_carousel(images, caption)
        else:
            cl = publisher._init_instagrapi_client()
            if len(str_paths) == 1:
                media = cl.photo_upload(str_paths[0], caption=caption)
            else:
                media = cl.album_upload(str_paths, caption=caption)
            post_id = str(media.pk)

        storage.mark_as_posted(ann_id, post_id or "posted")
        logger.info(f"Successfully posted to Instagram! Media/Post ID: {post_id}")

        return jsonify({"success": True, "post_id": post_id})
    except Exception as e:
        logger.error(f"Instagram posting error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/send-telegram", methods=["POST"])
@admin_required
def api_send_telegram():
    data = request.json or {}
    ann_id = data.get("id")

    target = get_notice_by_id(ann_id)
    if not target:
        return jsonify({"success": False, "error": "Notice not found"}), 404

    try:
        images, pdf_path = process_announcement_media(target)
        success = dispatch_notification(target, local_pdf=pdf_path, local_images=images)
        if success:
            storage.mark_as_notified(ann_id)
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "Telegram notification failed to send"}), 500
    except Exception as e:
        logger.error(f"Telegram dispatch error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

def parse_instagram_cookies(raw_input: str) -> dict:
    """Parse raw cookies in JSON array, JSON object, header string, or raw sessionid format."""
    raw_input = raw_input.strip()
    cookies = {}

    # 1. Try JSON (Array of objects or dict)
    if raw_input.startswith("[") or raw_input.startswith("{"):
        try:
            parsed = json.loads(raw_input)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and "name" in item and "value" in item:
                        cookies[item["name"]] = item["value"]
            elif isinstance(parsed, dict):
                cookies = parsed
        except Exception as e:
            logger.warning(f"JSON cookie parse warning: {e}")

    # 2. Try Cookie Header format ('key=val; key2=val2')
    if not cookies and "=" in raw_input:
        pairs = raw_input.split(";")
        for p in pairs:
            if "=" in p:
                k, v = p.strip().split("=", 1)
                cookies[k.strip()] = v.strip()

    # 3. If raw string contains sessionid pattern
    if not cookies.get("sessionid"):
        if "%3A" in raw_input or len(raw_input) > 25:
            cookies["sessionid"] = raw_input

    # Extract ds_user_id from sessionid if missing
    if cookies.get("sessionid") and not cookies.get("ds_user_id"):
        parts = cookies["sessionid"].split("%3A")
        if parts and parts[0].isdigit():
            cookies["ds_user_id"] = parts[0]

    return cookies

@app.route("/api/settings/status", methods=["GET"])
@admin_required
def api_settings_status():
    session_file = DATA_DIR / "session.json"
    has_session = session_file.exists()
    status_info = {
        "authenticated": False,
        "username": None,
        "user_id": None,
        "session_age": None
    }
    if has_session:
        try:
            with open(session_file) as f:
                data = json.load(f)
            status_info["user_id"] = data.get("user_id")
            status_info["authenticated"] = bool(data.get("user_id"))
            status_info["username"] = data.get("username", INSTAGRAM_USERNAME or "instagram_user")
            mtime = datetime.fromtimestamp(session_file.stat().st_mtime)
            status_info["session_age"] = mtime.strftime("%Y-%m-%d %H:%M:%S")
        except Exception as e:
            logger.warning(f"Error reading session.json: {e}")

    return jsonify(status_info)

@app.route("/api/settings/cookies", methods=["POST"])
@admin_required
def api_save_cookies():
    data = request.json or {}
    raw_cookies = data.get("cookies", "")
    if not raw_cookies:
        return jsonify({"success": False, "error": "Please paste your Instagram cookies"}), 400

    parsed = parse_instagram_cookies(raw_cookies)
    sessionid = parsed.get("sessionid")
    if not sessionid:
        return jsonify({"success": False, "error": "No 'sessionid' found in the pasted cookies. Please make sure you are logged in."}), 400

    try:
        from instagrapi import Client
        cl = Client()
        cl.set_settings({})  # reset any stale session

        logger.info(f"Authenticating with fresh sessionid: {sessionid[:12]}...")
        cl.login_by_sessionid(sessionid)

        # Merge additional browser cookies if present
        session_file = DATA_DIR / "session.json"
        if session_file.exists():
            with open(session_file) as f:
                s_data = json.load(f)
        else:
            s_data = {"cookies": {}}

        s_data.setdefault("cookies", {})
        s_data["cookies"].update(parsed)
        s_data["user_id"] = cl.user_id or parsed.get("ds_user_id")

        with open(session_file, "w") as f:
            json.dump(s_data, f, indent=2)

        # Update running publisher instance
        publisher.client = cl

        # Update .env
        env_path = BASE_DIR / ".env"
        if env_path.exists():
            content = env_path.read_text(encoding="utf-8")
            import re
            content = re.sub(r"INSTAGRAM_SESSION_ID=.*", f"INSTAGRAM_SESSION_ID={sessionid}", content)
            env_path.write_text(content, encoding="utf-8")

        username = INSTAGRAM_USERNAME or "instagram_user"
        followers = None
        try:
            info = cl.user_info(cl.user_id)
            username = info.username
            followers = info.follower_count
        except Exception:
            pass

        return jsonify({
            "success": True,
            "username": username,
            "user_id": cl.user_id,
            "followers": followers,
            "message": f"Successfully authenticated as @{username}!"
        })
    except Exception as e:
        logger.error(f"Error during cookie authentication: {e}")
        return jsonify({"success": False, "error": f"Authentication failed: {str(e)}"}), 500

# ==========================================
# Instagram Source Monitoring & Reposting API
# ==========================================
from instagram_source_monitor import InstagramSourceMonitor
ig_monitor = InstagramSourceMonitor(storage)
link_importer = UniversalLinkImporter(storage)

@app.route("/api/import-link", methods=["POST"])
@admin_required
def api_import_any_link():
    """
    Universal Link Importer: Paste any PDF URL, SAU Event link,
    or Instagram post link to generate a ready-to-post notice with slides!
    """
    data = request.json or {}
    url = data.get("url", "").strip()
    custom_title = data.get("title", "").strip() or None
    if not url:
        return jsonify({"success": False, "error": "Please provide a valid URL"}), 400

    try:
        logger.info(f"API Universal Import requested for: {url}")
        res = link_importer.import_any_link(url, custom_title=custom_title)
        return jsonify(res)
    except Exception as e:
        logger.error(f"Error in universal link import for {url}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/instagram-source/config", methods=["GET", "POST"])
@admin_required
def api_instagram_source_config():
    if request.method == "POST":
        data = request.json or {}
        new_account = data.get("account", "").strip().lstrip("@")
        if not new_account:
            return jsonify({"success": False, "error": "Account username cannot be empty"}), 400
        
        env_path = BASE_DIR / ".env"
        if env_path.exists():
            import re
            content = env_path.read_text(encoding="utf-8")
            if "SOURCE_INSTAGRAM_ACCOUNT=" in content:
                content = re.sub(r"SOURCE_INSTAGRAM_ACCOUNT=.*", f"SOURCE_INSTAGRAM_ACCOUNT={new_account}", content)
            else:
                content += f"\nSOURCE_INSTAGRAM_ACCOUNT={new_account}\n"
            env_path.write_text(content, encoding="utf-8")
        os.environ["SOURCE_INSTAGRAM_ACCOUNT"] = new_account
        return jsonify({"success": True, "account": new_account})
    
    current_account = os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity").strip()
    return jsonify({"account": current_account})

@app.route("/api/instagram-source/scan", methods=["POST"])
@admin_required
def api_instagram_source_scan():
    try:
        data = request.json or {}
        account = data.get("account") or os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity").strip().lstrip("@")
        logger.info(f"Scanning target Instagram account @{account}...")
        imported = ig_monitor.scan_target_account(account, limit=8)
        return jsonify({
            "success": True,
            "account": account,
            "count": len(imported),
            "message": f"Scan complete! {len(imported)} new posts imported from @{account}."
        })
    except Exception as e:
        logger.error(f"Error during Instagram source scan: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/instagram-source/import", methods=["POST"])
@admin_required
def api_instagram_source_import():
    data = request.json or {}
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"success": False, "error": "Please provide an Instagram post URL or shortcode"}), 400
    
    account = data.get("account") or os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity").strip().lstrip("@")
    try:
        logger.info(f"Importing specific Instagram post: {url}")
        res = ig_monitor.import_post_to_dashboard(url, source_account=account)
        if res:
            return jsonify({
                "success": True,
                "notice": res,
                "message": "Post imported successfully with full carousel slides!"
            })
        else:
            return jsonify({"success": False, "error": "Could not extract media or images from this post link."}), 400
    except Exception as e:
        logger.error(f"Error importing Instagram post {url}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/instagram")
def instagram_legacy_redirect():
    return redirect(url_for("instagram_page"))

@app.route("/admin/instagram")
@admin_required
def instagram_page():
    target_account = os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity").strip().lstrip("@")
    return render_template(
        "instagram.html",
        target_account=target_account,
        target_account_url=f"https://www.instagram.com/{target_account}?xtok=NHQ5ODlxcmh4bncw"
    )

@app.route("/api/instagram/posts", methods=["GET"])
@admin_required
def api_get_instagram_posts():
    target_account = os.getenv("SOURCE_INSTAGRAM_ACCOUNT", "southasianuniversity").strip().lstrip("@")
    db_items = storage.get_recent(200)
    ig_posts = []
    
    for item in db_items:
        ann_id = item["id"]
        source = item.get("source") or ""
        if not (ann_id.startswith("ig_") or "instagram" in source.lower()):
            continue
            
        slides = get_notice_slides(ann_id)
        date_info = format_upload_date(item.get("date_found", ""))
        
        caption = item.get("caption") or ""
        if not caption:
            caption = item.get("title", "")
            
        ig_posts.append({
            "id": ann_id,
            "title": item.get("title", ""),
            "caption": caption,
            "page_url": item.get("page_url", f"https://www.instagram.com/{target_account}"),
            "source": source,
            "slides": slides,
            "slide_count": len(slides),
            "date_found": item.get("date_found", ""),
            "date_formatted": date_info["full"],
            "relative_time": date_info["relative"],
            "date_badge": date_info["badge"],
            "exact_date": date_info.get("exact_date", ""),
            "exact_time": date_info.get("exact_time", ""),
            "exact_datetime": date_info.get("exact_datetime", date_info["full"]),
            "posted_instagram": bool(item.get("posted_instagram")),
            "posted_instagram_at": item.get("posted_instagram_at"),
            "notified": bool(item.get("notified")),
            "notified_at": item.get("notified_at")
        })
        
    return jsonify({
        "success": True,
        "count": len(ig_posts),
        "posts": ig_posts
    })

@app.route("/api/instagram/update-caption", methods=["POST"])
@admin_required
def api_update_instagram_caption():
    data = request.json or {}
    ann_id = data.get("id")
    caption = data.get("caption", "").strip()
    if not ann_id or not caption:
        return jsonify({"success": False, "error": "Missing id or caption"}), 400
        
    storage.update_caption(ann_id, caption)
    return jsonify({"success": True, "message": "Caption updated successfully!"})

@app.route("/api/instagram/scan", methods=["POST"])
@admin_required
def api_instagram_scan_alias():
    return api_instagram_source_scan()

@app.route("/api/instagram/import", methods=["POST"])
@admin_required
def api_instagram_import_alias():
    return api_instagram_source_import()

# ==========================================
# Public Student Portal APIs (southasianuni.com)
# ==========================================

ALLOWED_PAPER_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}

@app.route("/api/public/overview", methods=["GET"])
def api_public_overview():
    stats = papers_storage.get_stats()
    contributors = papers_storage.get_top_contributors(limit=8)
    return jsonify({
        "success": True,
        "site_domain": SITE_DOMAIN,
        "university_name": UNIVERSITY_NAME,
        "university_website": UNIVERSITY_WEBSITE,
        "youtube_tutorial_url": papers_storage.get_setting("youtube_tutorial_url", ""),
        "stats": stats,
        "contributors": contributors,
        "last_sync_at": last_scrape_time.strftime("%I:%M %p") if last_scrape_time else None,
        "is_admin": is_admin_logged_in()
    })

@app.route("/api/public/notices", methods=["GET"])
def api_public_notices():
    """Public read-only feed of official sau.int notices, announcements, and events."""
    cache_stale = (
        last_scrape_time is None
        or (datetime.now() - last_scrape_time).total_seconds() > CACHE_TTL_SECONDS
    )
    if cache_stale and not is_scraping:
        threading.Thread(target=run_sau_sync, args=("public_auto_ttl",), daemon=True).start()

    db_items = storage.get_recent(120)
    public_items = []
    for item in db_items:
        ann_id = str(item["id"])
        source = item.get("source") or ""
        # Keep only official university notices/announcements/events/PDFs (exclude internal IG reposts)
        if ann_id.startswith("ig_") or "instagram" in source.lower():
            continue
        date_found = item.get("date_found") or ""
        date_meta = format_upload_date(date_found)
        public_items.append({
            "id": ann_id,
            "title": item["title"],
            "page_url": item.get("page_url") or UNIVERSITY_WEBSITE,
            "pdf_url": item.get("pdf_url"),
            "source": source or "SAU Official",
            "date_found": date_found,
            "date_formatted": date_meta["full"],
            "relative_time": date_meta["relative"],
            "date_badge": date_meta["badge"],
            "category": categorize_date(date_found)
        })

    public_items.sort(key=lambda x: x.get("date_found", ""), reverse=True)
    return jsonify({
        "success": True,
        "count": len(public_items),
        "last_sync_at": last_scrape_time.strftime("%I:%M %p") if last_scrape_time else None,
        "notices": public_items
    })

@app.route("/api/public/courses", methods=["GET"])
def api_public_courses():
    courses = papers_storage.get_all_courses(include_pending=False)
    return jsonify({"success": True, "courses": courses})

@app.route("/api/public/categories", methods=["GET"])
def api_public_categories():
    return jsonify({"success": True, "categories": papers_storage.get_paper_categories()})

@app.route("/api/public/courses/<int:course_id>/subjects", methods=["GET"])
def api_public_course_subjects(course_id):
    course = papers_storage.get_course_by_id(course_id)
    if not course or not int(course.get("is_approved") or 0):
        return jsonify({"success": False, "error": "Course not found"}), 404
    subjects = papers_storage.get_subjects_for_course(course_id, include_pending=False)
    return jsonify({"success": True, "course": course, "subjects": subjects})

@app.route("/api/public/papers", methods=["GET"])
def api_public_papers():
    course_id = request.args.get("course_id", type=int)
    subject = request.args.get("subject", "").strip() or None
    paper_type = request.args.get("paper_type", "").strip() or None
    search = request.args.get("search", "").strip() or None
    papers = papers_storage.get_papers(
        course_id=course_id,
        subject_name=subject,
        status="approved",
        paper_type=paper_type,
        search=search
    )
    return jsonify({"success": True, "count": len(papers), "papers": papers})

@app.route("/api/public/upload-paper", methods=["POST"])
def api_public_upload_paper():
    """
    Allow any SAU student to upload a previous year exam paper or assignment.
    Accepts either a single verified PDF file OR one/multiple images (auto-converted to a clean PDF).
    Protected by per-IP rate limiting, magic-byte + PyMuPDF validation, and input length caps.
    """
    client_ip = get_client_ip()
    wait_sec = check_rate_limit(_upload_attempts, client_ip, UPLOAD_MAX_PER_HOUR, UPLOAD_WINDOW_SECONDS)
    if wait_sec is not None:
        mins = max(1, (wait_sec + 59) // 60)
        return jsonify({
            "success": False,
            "error": f"Upload limit reached. Please wait {mins} minute(s) before uploading more papers."
        }), 429

    course_id_raw = (request.form.get("course_id") or "").strip()[:32]
    custom_course = (request.form.get("custom_course") or "").strip()[:100]
    subject_name = (request.form.get("subject_name") or "").strip()[:120]
    semester = (request.form.get("semester") or "").strip()[:32]
    exam_year = (request.form.get("exam_year") or "").strip()[:16]
    paper_type = (request.form.get("paper_type") or "Other").strip()[:60] or "Other"
    title = (request.form.get("title") or "").strip()[:160]
    description = (request.form.get("description") or "").strip()[:400]
    uploader_note = (request.form.get("uploader_note") or "").strip()[:500]
    uploader_name = (request.form.get("uploader_name") or "SAU Student").strip()[:60] or "SAU Student"

    if not subject_name or len(subject_name) < 2:
        if course_id_raw == "other":
            subject_name = "Other / Needs Categorization"
        else:
            return jsonify({"success": False, "error": "Please enter a valid Subject Name (or choose Other / Not Sure)."}), 400

    # Resolve course — student-submitted "Other" custom courses stay HIDDEN (is_approved=0)
    # until Admin reviews and approves the paper! Prevents spam names like "xxyxxy" showing publicly.
    course = None
    if course_id_raw == "other" or (not course_id_raw and custom_course):
        target_name = custom_course if (custom_course and len(custom_course) >= 2) else UNCATEGORIZED_COURSE_NAME
        course = papers_storage.get_or_create_course(target_name, is_approved=0)
    elif course_id_raw.isdigit():
        course = papers_storage.get_course_by_id(int(course_id_raw))
        if course and not int(course.get("is_approved") or 0):
            course = None

    if not course:
        return jsonify({"success": False, "error": "Please select a valid Course."}), 400

    # Uploaded files
    files = request.files.getlist("files")
    if not files or all(not f.filename for f in files):
        single = request.files.get("file")
        if single and single.filename:
            files = [single]
        else:
            return jsonify({"success": False, "error": "Please attach a PDF or photo(s) of the paper."}), 400

    valid_files = [f for f in files if f and f.filename]
    exts = [Path(secure_filename(f.filename)).suffix.lower() for f in valid_files]
    for ext in exts:
        if ext not in ALLOWED_PAPER_EXTENSIONS:
            return jsonify({
                "success": False,
                "error": f"Unsupported file format '{ext}'. Please upload PDF or JPG/PNG images."
            }), 400

    # Auto-generate clean title if omitted
    if not title:
        year_part = f" ({exam_year})" if exam_year else ""
        sem_part = f" - {semester}" if semester else ""
        title = f"{subject_name} - {paper_type}{year_part}{sem_part}"[:160]

    unique_prefix = uuid.uuid4().hex[:12]
    safe_base = secure_filename(f"{course['slug']}_{subject_name}_{exam_year or 'paper'}")[:60] or "paper"
    save_path = PAPERS_UPLOAD_DIR / f"{unique_prefix}_{safe_base}.pdf"

    try:
        # Case 1: Single PDF upload — validate magic header + PyMuPDF parse
        if len(valid_files) == 1 and exts[0] == ".pdf":
            stored_name = save_path.name
            valid_files[0].save(str(save_path))
            with open(save_path, "rb") as fh:
                magic = fh.read(5)
            if magic != b"%PDF-":
                save_path.unlink(missing_ok=True)
                return jsonify({"success": False, "error": "Invalid PDF file. Please upload a genuine PDF document."}), 400
            import fitz
            try:
                with fitz.open(str(save_path)) as doc:
                    if doc.page_count < 1 or doc.page_count > 300:
                        save_path.unlink(missing_ok=True)
                        return jsonify({"success": False, "error": "PDF must contain between 1 and 300 pages."}), 400
            except Exception:
                save_path.unlink(missing_ok=True)
                return jsonify({"success": False, "error": "Corrupted or invalid PDF file."}), 400
            orig_name = secure_filename(valid_files[0].filename) or stored_name
        else:
            # Case 2: One or more images -> merge into a single clean PDF!
            if any(e == ".pdf" for e in exts):
                return jsonify({
                    "success": False,
                    "error": "Please upload either a single PDF file OR photo images (JPG/PNG), not mixed together."
                }), 400
            from PIL import Image, ImageOps
            Image.MAX_IMAGE_PIXELS = 40_000_000  # Protect against decompression bomb images
            pil_images = []
            for f in valid_files[:20]:
                im = Image.open(f.stream)
                im = ImageOps.exif_transpose(im).convert("RGB")
                if im.width > 1800:
                    ratio = 1800 / im.width
                    im = im.resize((1800, int(im.height * ratio)), Image.Resampling.LANCZOS)
                pil_images.append(im)
            if not pil_images:
                return jsonify({"success": False, "error": "Could not read uploaded images."}), 400
            stored_name = save_path.name
            pil_images[0].save(
                str(save_path),
                "PDF",
                resolution=150.0,
                save_all=True,
                append_images=pil_images[1:]
            )
            orig_name = f"{safe_base}.pdf"

        record_rate_event(_upload_attempts, client_ip)
        file_size = save_path.stat().st_size if save_path.exists() else 0

        # Upload directly to 5TB Google Drive if configured (saves 100% of Railway disk!)
        storage_type = "local"
        gdrive_file_id = None
        gdrive_view_url = None
        gdrive_download_url = None

        from gdrive_storage import is_gdrive_configured, upload_pdf_to_gdrive
        if is_gdrive_configured():
            auto_approve_now = papers_storage.get_setting("auto_approve_papers", "false").lower() == "true"
            drive_filename = f"{exam_year or 'SAU'}_{secure_filename(paper_type)}_{orig_name}"[:120]
            if not drive_filename.lower().endswith(".pdf"):
                drive_filename += ".pdf"
            gd_res = upload_pdf_to_gdrive(
                save_path,
                course_name=course["name"],
                subject_name=subject_name,
                filename=drive_filename,
                make_public=auto_approve_now
            )
            if gd_res.get("success") and gd_res.get("file_id"):
                storage_type = "gdrive"
                gdrive_file_id = gd_res["file_id"]
                gdrive_view_url = gd_res.get("view_url") or f"https://drive.google.com/file/d/{gdrive_file_id}/preview"
                gdrive_download_url = gd_res.get("download_url") or f"https://drive.google.com/uc?export=download&id={gdrive_file_id}"
                # Remove temporary local file from Railway disk!
                save_path.unlink(missing_ok=True)
                stored_name = f"gdrive:{gdrive_file_id}"
                logger.info(f"Uploaded student PDF to 5TB Google Drive: file_id={gdrive_file_id}")
            else:
                logger.warning(f"Google Drive upload failed ({gd_res.get('error')}); keeping local copy as fallback.")

        record = papers_storage.create_paper({
            "course_id": course["id"],
            "course_name": course["name"],
            "subject_name": subject_name,
            "semester": semester,
            "exam_year": exam_year,
            "paper_type": paper_type,
            "title": title,
            "description": description,
            "file_path": stored_name,
            "original_filename": orig_name,
            "file_size": file_size,
            "uploader_name": uploader_name,
            "uploader_note": uploader_note,
            "storage_type": storage_type,
            "gdrive_file_id": gdrive_file_id,
            "gdrive_view_url": gdrive_view_url,
            "gdrive_download_url": gdrive_download_url
        })

        if record["status"] == "approved":
            msg = "🎉 Thank you! Your paper is now LIVE on southasianuni.com!"
        else:
            msg = "🎉 Thank you for contributing! Your paper has been submitted and will appear live as soon as Admin approves it."

        logger.info(f"Student paper uploaded from {client_ip}: #{record['id']} '{record['title']}' by {uploader_name} (status={record['status']}, storage={storage_type})")
        return jsonify({
            "success": True,
            "paper": record,
            "message": msg
        })
    except Exception as e:
        save_path.unlink(missing_ok=True)
        logger.error(f"Paper upload error from {client_ip}: {e}")
        return jsonify({"success": False, "error": "Could not process the uploaded file. Please try a valid PDF or image."}), 400

@app.route("/papers/view/<int:paper_id>")
def view_paper_file(paper_id):
    paper = papers_storage.get_paper_by_id(paper_id)
    if not paper:
        abort(404)
    if paper["status"] != "approved" and not is_admin_logged_in():
        abort(403)
    if paper.get("storage_type") == "gdrive" and paper.get("gdrive_file_id"):
        view_url = paper.get("gdrive_view_url") or f"https://drive.google.com/file/d/{paper['gdrive_file_id']}/preview"
        return redirect(view_url)
    resp = make_response(send_from_directory(
        PAPERS_UPLOAD_DIR,
        paper["file_path"],
        as_attachment=False,
        mimetype="application/pdf"
    ))
    resp.headers["Content-Security-Policy"] = "sandbox"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp

@app.route("/papers/download/<int:paper_id>")
def download_paper_file(paper_id):
    paper = papers_storage.get_paper_by_id(paper_id)
    if not paper:
        abort(404)
    if paper["status"] != "approved" and not is_admin_logged_in():
        abort(403)
    papers_storage.increment_downloads(paper_id)
    if paper.get("storage_type") == "gdrive" and paper.get("gdrive_file_id"):
        dl_url = paper.get("gdrive_download_url") or f"https://drive.google.com/uc?export=download&id={paper['gdrive_file_id']}"
        return redirect(dl_url)
    return send_from_directory(
        PAPERS_UPLOAD_DIR,
        paper["file_path"],
        as_attachment=True,
        download_name=paper["original_filename"]
    )

# ==========================================
# Admin Paper Moderation & Portal Settings APIs
# ==========================================

@app.route("/api/admin/papers", methods=["GET"])
@admin_required
def api_admin_get_papers():
    status = request.args.get("status", "all")
    search = request.args.get("search", "").strip() or None
    papers = papers_storage.get_papers(status=status, search=search, limit=300, include_private_notes=True)
    stats = papers_storage.get_stats()
    categories = papers_storage.get_paper_categories()
    return jsonify({"success": True, "papers": papers, "stats": stats, "categories": categories})

@app.route("/api/admin/categories", methods=["GET", "POST"])
@admin_required
def api_admin_categories():
    if request.method == "POST":
        data = request.json or {}
        name = (data.get("name") or "").strip()[:60]
        if len(name) < 2:
            return jsonify({"success": False, "error": "Category name must be at least 2 characters."}), 400
        saved = papers_storage.add_paper_category(name)
        return jsonify({"success": True, "category": saved, "categories": papers_storage.get_paper_categories()})
    return jsonify({"success": True, "categories": papers_storage.get_paper_categories()})

@app.route("/api/admin/papers/<int:paper_id>/status", methods=["POST"])
@admin_required
def api_admin_update_paper_status(paper_id):
    data = request.json or {}
    new_status = (data.get("status") or "").strip().lower()
    if new_status not in ("approved", "pending", "rejected"):
        return jsonify({"success": False, "error": "Invalid status"}), 400
    paper = papers_storage.get_paper_by_id(paper_id)
    if not paper:
        return jsonify({"success": False, "error": "Paper not found"}), 404

    # Sync Google Drive public/private sharing permission automatically!
    if paper.get("storage_type") == "gdrive" and paper.get("gdrive_file_id"):
        from gdrive_storage import set_gdrive_file_public
        gd_perm = set_gdrive_file_public(paper["gdrive_file_id"], is_public=(new_status == "approved"))
        if not gd_perm.get("success"):
            logger.warning(f"Could not update Google Drive sharing for paper #{paper_id}: {gd_perm.get('error')}")

    papers_storage.update_paper_status(paper_id, new_status)
    return jsonify({"success": True, "status": new_status, "message": f"Paper marked as {new_status}!"})

@app.route("/api/admin/papers/<int:paper_id>/edit", methods=["POST"])
@admin_required
def api_admin_edit_paper(paper_id):
    """Allow Admin to edit/re-categorize a paper's Course, Subject, Category, Year, Semester, Title before (or after) approving."""
    data = request.json or {}
    paper = papers_storage.get_paper_by_id(paper_id)
    if not paper:
        return jsonify({"success": False, "error": "Paper not found"}), 404

    course_id_val = data.get("course_id")
    course_id_int = int(course_id_val) if str(course_id_val or "").isdigit() else None
    custom_course = (data.get("custom_course") or "").strip()[:100]
    subject_name = (data.get("subject_name") or "").strip()[:120]
    custom_category = (data.get("custom_category") or "").strip()[:60]
    paper_type = custom_category or (data.get("paper_type") or "").strip()[:60]
    exam_year = (data.get("exam_year") or "").strip()[:16]
    semester = (data.get("semester") or "").strip()[:32]
    title = (data.get("title") or "").strip()[:160]
    also_approve = bool(data.get("approve"))

    updated = papers_storage.update_paper_details(
        paper_id=paper_id,
        course_id=course_id_int,
        custom_course=custom_course,
        subject_name=subject_name or None,
        paper_type=paper_type or None,
        exam_year=exam_year,
        semester=semester,
        title=title,
        approve_course=also_approve
    )
    if not updated:
        return jsonify({"success": False, "error": "Could not update paper"}), 400

    if also_approve:
        if updated.get("storage_type") == "gdrive" and updated.get("gdrive_file_id"):
            from gdrive_storage import set_gdrive_file_public
            gd_perm = set_gdrive_file_public(updated["gdrive_file_id"], is_public=True)
            if not gd_perm.get("success"):
                logger.warning(f"Could not update Google Drive sharing for paper #{paper_id}: {gd_perm.get('error')}")
        papers_storage.update_paper_status(paper_id, "approved")
        updated = papers_storage.get_paper_by_id(paper_id)
        return jsonify({"success": True, "paper": updated, "message": "✅ Paper updated & approved LIVE!"})

    return jsonify({"success": True, "paper": updated, "message": "✅ Paper details updated!"})

@app.route("/api/admin/papers/<int:paper_id>", methods=["DELETE"])
@admin_required
def api_admin_delete_paper(paper_id):
    ok = papers_storage.delete_paper(paper_id)
    if not ok:
        return jsonify({"success": False, "error": "Paper not found"}), 404
    return jsonify({"success": True, "message": "Paper deleted permanently."})

@app.route("/api/admin/courses", methods=["GET", "POST"])
@admin_required
def api_admin_courses():
    if request.method == "POST":
        data = request.json or {}
        name = (data.get("name") or "").strip()
        faculty = (data.get("faculty") or "Other Programmes").strip()
        level = (data.get("level") or "Postgraduate").strip()
        if not name:
            return jsonify({"success": False, "error": "Course name is required"}), 400
        course = papers_storage.get_or_create_course(name, faculty=faculty, level=level)
        return jsonify({"success": True, "course": course})
    return jsonify({"success": True, "courses": papers_storage.get_all_courses(include_pending=True)})

@app.route("/api/admin/site-settings", methods=["GET", "POST"])
@admin_required
def api_admin_site_settings():
    if request.method == "POST":
        data = request.json or {}
        if "youtube_tutorial_url" in data:
            yt_url = (data.get("youtube_tutorial_url") or "").strip()
            if yt_url and not is_safe_http_url(yt_url):
                return jsonify({"success": False, "error": "Invalid URL. Must start with https://"}), 400
            papers_storage.set_setting("youtube_tutorial_url", yt_url)
        if "auto_approve_papers" in data:
            val = "true" if str(data.get("auto_approve_papers")).lower() in ("true", "1", "yes") else "false"
            papers_storage.set_setting("auto_approve_papers", val)
        return jsonify({"success": True, "message": "Portal settings updated!"})

    return jsonify({
        "success": True,
        "youtube_tutorial_url": papers_storage.get_setting("youtube_tutorial_url", ""),
        "auto_approve_papers": papers_storage.get_setting("auto_approve_papers", "false") == "true"
    })

@app.route("/api/admin/buffer-config", methods=["GET", "POST"])
@admin_required
def api_admin_buffer_config():
    """View (masked) or update & live-verify Buffer API Key and Channel ID from Admin Dashboard."""
    from buffer_publisher import get_live_buffer_credentials, verify_buffer_token

    if request.method == "POST":
        data = request.json or {}
        new_token = (data.get("access_token") or "").strip()
        new_channel = (data.get("channel_id") or "").strip()

        if not new_token:
            return jsonify({"success": False, "error": "Please paste your Buffer API key."}), 400

        # Live verify against Buffer GraphQL API before saving
        check = verify_buffer_token(new_token)
        if not check.get("valid"):
            return jsonify({
                "success": False,
                "error": f"Buffer API key verification failed: {check.get('error', 'Invalid token')}"
            }), 400

        # Auto-fill Instagram channel ID if admin left it blank
        if not new_channel and check.get("primary_channel_id"):
            new_channel = check["primary_channel_id"]

        # Persist in SQLite site_settings (survives Railway redeploys via DATA_DIR volume!)
        papers_storage.set_setting("buffer_access_token", new_token)
        if new_channel:
            papers_storage.set_setting("buffer_channel_id", new_channel)

        # Update live runtime env
        os.environ["BUFFER_ACCESS_TOKEN"] = new_token
        if new_channel:
            os.environ["BUFFER_CHANNEL_ID"] = new_channel

        # Also sync to local .env if present (local dev convenience)
        env_path = BASE_DIR / ".env"
        if env_path.exists():
            try:
                content = env_path.read_text(encoding="utf-8")
                if "BUFFER_ACCESS_TOKEN=" in content:
                    content = re.sub(r"BUFFER_ACCESS_TOKEN=.*", f"BUFFER_ACCESS_TOKEN={new_token}", content)
                else:
                    content += f"\nBUFFER_ACCESS_TOKEN={new_token}\n"
                if new_channel:
                    if "BUFFER_CHANNEL_ID=" in content:
                        content = re.sub(r"BUFFER_CHANNEL_ID=.*", f"BUFFER_CHANNEL_ID={new_channel}", content)
                    else:
                        content += f"BUFFER_CHANNEL_ID={new_channel}\n"
                env_path.write_text(content, encoding="utf-8")
            except Exception as e:
                logger.warning(f"Could not sync Buffer key to local .env: {e}")

        masked = f"{new_token[:4]}...{new_token[-4:]}" if len(new_token) > 10 else "****"
        ch_name = check.get("primary_channel_name") or ""
        logger.info(f"Admin updated Buffer API key ({masked}) -> channel '{ch_name}' ({new_channel})")
        return jsonify({
            "success": True,
            "masked_token": masked,
            "channel_id": new_channel,
            "channel_name": ch_name,
            "message": f"✅ Buffer API key verified & saved! Connected to @{ch_name or 'Instagram'} ({new_channel})."
        })

    # GET: return masked preview only (never expose plaintext token)
    live_token, live_channel = get_live_buffer_credentials()
    db_token = (papers_storage.get_setting("buffer_access_token", "") or "").strip()
    masked = f"{live_token[:4]}...{live_token[-4:]}" if len(live_token) > 10 else ("****" if live_token else "")
    return jsonify({
        "success": True,
        "configured": bool(live_token),
        "masked_token": masked,
        "channel_id": live_channel,
        "source": "admin_db" if db_token else ("env" if live_token else "none")
    })

@app.route("/api/admin/gdrive-config", methods=["GET", "POST"])
@admin_required
def api_admin_gdrive_config():
    """View (masked) or update & live-verify 5TB Google Drive Apps Script Bridge."""
    from gdrive_storage import get_live_gdrive_config, test_gdrive_connection, is_gdrive_configured

    if request.method == "POST":
        data = request.json or {}
        script_url = (data.get("script_url") or "").strip()
        secret = (data.get("secret") or "").strip()

        if not script_url or not secret:
            return jsonify({"success": False, "error": "Please enter both Google Apps Script Web App URL and Secret Key."}), 400

        # Live test against the Google Apps Script Web App
        check = test_gdrive_connection(script_url, secret)
        if not check.get("success"):
            return jsonify({
                "success": False,
                "error": f"Google Drive connection failed: {check.get('error', 'Unknown error')}"
            }), 400

        papers_storage.set_setting("gdrive_script_url", script_url)
        papers_storage.set_setting("gdrive_webhook_secret", secret)
        os.environ["GDRIVE_SCRIPT_URL"] = script_url
        os.environ["GDRIVE_WEBHOOK_SECRET"] = secret

        logger.info(f"Admin configured 5TB Google Drive bridge -> folder '{check.get('root_folder', 'SAU_Papers')}'")
        return jsonify({
            "success": True,
            "root_folder": check.get("root_folder", "SAU_Papers"),
            "message": f"✅ 5TB Google Drive Connected! All new student uploads will save into '{check.get('root_folder', 'SAU_Papers')}'."
        })

    url, secret = get_live_gdrive_config()
    masked_secret = f"{secret[:3]}...{secret[-3:]}" if len(secret) > 8 else ("****" if secret else "")
    return jsonify({
        "success": True,
        "configured": is_gdrive_configured(),
        "script_url": url,
        "masked_secret": masked_secret
    })

# ==========================================
# Support / Donations & Campus Events APIs (100% Admin-Controlled)
# ==========================================

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

def _save_support_image(file_storage, prefix: str = "img") -> str:
    """Validate and save an uploaded QR or event poster image into SUPPORT_UPLOAD_DIR."""
    if not file_storage or not file_storage.filename:
        return ""
    ext = Path(secure_filename(file_storage.filename)).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Only JPG, PNG, or WEBP images are allowed.")
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 40_000_000
    im = Image.open(file_storage.stream)
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGB")
    if im.width > 1600:
        ratio = 1600 / im.width
        im = im.resize((1600, max(1, int(im.height * ratio))), Image.Resampling.LANCZOS)
    fname = f"{prefix}_{uuid.uuid4().hex[:10]}.png" if im.mode == "RGBA" else f"{prefix}_{uuid.uuid4().hex[:10]}.jpg"
    dest = SUPPORT_UPLOAD_DIR / fname
    if fname.endswith(".png"):
        im.save(str(dest), "PNG", optimize=True)
    else:
        im.save(str(dest), "JPEG", quality=88, optimize=True)
    return fname

@app.route("/api/public/support", methods=["GET"])
def api_public_support():
    """Return active Support/Donation config and LIVE events ONLY when enabled by Admin."""
    cfg = papers_storage.get_support_settings()
    if not cfg["support_page_enabled"]:
        return jsonify({
            "success": True,
            "enabled": False,
            "home_enabled": False,
            "donation_enabled": False,
            "events": []
        })
    live_events = papers_storage.get_support_events(live_only=True)
    return jsonify({
        "success": True,
        "enabled": True,
        "home_enabled": cfg["support_home_enabled"],
        "donation_enabled": cfg["donation_box_enabled"],
        "settings": {
            "nav_label": cfg["support_nav_label"],
            "headline": cfg["support_headline"],
            "subtext": cfg["support_subtext"],
            "upi_id": cfg["donation_upi_id"] if cfg["donation_box_enabled"] else "",
            "upi_name": cfg["donation_upi_name"],
            "qr_url": f"/uploads/support/{cfg['donation_qr_path']}" if (cfg["donation_box_enabled"] and cfg["donation_qr_path"]) else "",
            "payment_url": cfg["donation_payment_url"] if cfg["donation_box_enabled"] else "",
            "note": cfg["donation_note"],
            "goal": cfg["donation_goal"],
            "raised": cfg["donation_raised"],
        },
        "events": live_events
    })

@app.route("/api/admin/support/settings", methods=["GET", "POST"])
@admin_required
def api_admin_support_settings():
    if request.method == "POST":
        if request.content_type and "multipart/form-data" in request.content_type:
            src = request.form
        else:
            src = request.json or {}

        bool_keys = ["support_page_enabled", "support_home_enabled", "donation_box_enabled"]
        for k in bool_keys:
            if k in src:
                val = "true" if str(src.get(k)).lower() in ("true", "1", "yes", "on") else "false"
                papers_storage.set_setting(k, val)

        text_limits = {
            "support_nav_label": 40,
            "support_headline": 140,
            "support_subtext": 400,
            "donation_upi_id": 100,
            "donation_upi_name": 100,
            "donation_payment_url": 300,
            "donation_note": 400,
        }
        for k, maxlen in text_limits.items():
            if k in src:
                v = (src.get(k) or "").strip()[:maxlen]
                if k == "donation_payment_url" and v and not is_safe_http_url(v):
                    return jsonify({"success": False, "error": "Payment URL must start with https:// or http://"}), 400
                papers_storage.set_setting(k, v)

        for nk in ("donation_goal", "donation_raised"):
            if nk in src:
                try:
                    n = max(0, int(float(src.get(nk) or 0)))
                except Exception:
                    n = 0
                papers_storage.set_setting(nk, str(n))

        # Remove QR if requested
        if str(src.get("remove_qr", "")).lower() in ("true", "1", "yes"):
            old_qr = papers_storage.get_setting("donation_qr_path", "")
            if old_qr:
                (SUPPORT_UPLOAD_DIR / Path(old_qr).name).unlink(missing_ok=True)
            papers_storage.set_setting("donation_qr_path", "")

        # Upload new QR image if provided
        qr_file = request.files.get("qr_image")
        if qr_file and qr_file.filename:
            try:
                old_qr = papers_storage.get_setting("donation_qr_path", "")
                new_qr = _save_support_image(qr_file, prefix="upi_qr")
                if old_qr:
                    (SUPPORT_UPLOAD_DIR / Path(old_qr).name).unlink(missing_ok=True)
                papers_storage.set_setting("donation_qr_path", new_qr)
            except Exception as e:
                return jsonify({"success": False, "error": f"Invalid QR image: {e}"}), 400

        return jsonify({
            "success": True,
            "settings": papers_storage.get_support_settings(),
            "message": "✅ Support & Events visibility & settings saved!"
        })

    return jsonify({
        "success": True,
        "settings": papers_storage.get_support_settings()
    })

@app.route("/api/admin/support/events", methods=["GET", "POST"])
@admin_required
def api_admin_support_events():
    if request.method == "POST":
        if request.content_type and "multipart/form-data" in request.content_type:
            src = request.form
        else:
            src = request.json or {}

        title = (src.get("title") or "").strip()[:160]
        if not title or len(title) < 2:
            return jsonify({"success": False, "error": "Event / Campaign title is required."}), 400

        action_url = (src.get("action_url") or "").strip()[:300]
        payment_url = (src.get("payment_url") or "").strip()[:300]
        if action_url and not is_safe_http_url(action_url):
            return jsonify({"success": False, "error": "Action / Registration URL must start with https://"}), 400
        if payment_url and not is_safe_http_url(payment_url):
            return jsonify({"success": False, "error": "Payment URL must start with https://"}), 400

        poster_path = ""
        poster_file = request.files.get("poster")
        if poster_file and poster_file.filename:
            try:
                poster_path = _save_support_image(poster_file, prefix="event")
            except Exception as e:
                return jsonify({"success": False, "error": f"Invalid poster image: {e}"}), 400

        def _parse_int(v):
            try:
                return max(0, int(float(v or 0)))
            except Exception:
                return 0

        ev = papers_storage.create_support_event({
            "title": title,
            "category": (src.get("category") or "Campus Event").strip()[:50],
            "description": (src.get("description") or "").strip()[:1200],
            "event_date": (src.get("event_date") or "").strip()[:80],
            "venue": (src.get("venue") or "").strip()[:120],
            "poster_path": poster_path,
            "action_label": (src.get("action_label") or "").strip()[:50],
            "action_url": action_url,
            "upi_id": (src.get("upi_id") or "").strip()[:100],
            "payment_url": payment_url,
            "goal_amount": _parse_int(src.get("goal_amount")),
            "raised_amount": _parse_int(src.get("raised_amount")),
            "is_live": str(src.get("is_live", "false")).lower() in ("true", "1", "yes", "on"),
            "is_featured": str(src.get("is_featured", "false")).lower() in ("true", "1", "yes", "on"),
        })
        return jsonify({"success": True, "event": ev, "message": "✅ Event / Campaign created!"})

    return jsonify({
        "success": True,
        "events": papers_storage.get_support_events(live_only=False)
    })

@app.route("/api/admin/support/events/<int:event_id>", methods=["POST", "DELETE"])
@admin_required
def api_admin_support_event_item(event_id):
    if request.method == "DELETE":
        ok = papers_storage.delete_support_event(event_id)
        if not ok:
            return jsonify({"success": False, "error": "Event not found"}), 404
        return jsonify({"success": True, "message": "Event deleted permanently."})

    existing = papers_storage.get_support_event_by_id(event_id)
    if not existing:
        return jsonify({"success": False, "error": "Event not found"}), 404

    if request.content_type and "multipart/form-data" in request.content_type:
        src = request.form
    else:
        src = request.json or {}

    action_url = (src.get("action_url") if "action_url" in src else existing["action_url"] or "").strip()[:300]
    payment_url = (src.get("payment_url") if "payment_url" in src else existing["payment_url"] or "").strip()[:300]
    if action_url and not is_safe_http_url(action_url):
        return jsonify({"success": False, "error": "Action URL must start with https://"}), 400
    if payment_url and not is_safe_http_url(payment_url):
        return jsonify({"success": False, "error": "Payment URL must start with https://"}), 400

    poster_path = existing.get("poster_path") or ""
    if str(src.get("remove_poster", "")).lower() in ("true", "1", "yes") and poster_path:
        (SUPPORT_UPLOAD_DIR / Path(poster_path).name).unlink(missing_ok=True)
        poster_path = ""

    poster_file = request.files.get("poster")
    if poster_file and poster_file.filename:
        try:
            new_poster = _save_support_image(poster_file, prefix="event")
            if poster_path:
                (SUPPORT_UPLOAD_DIR / Path(poster_path).name).unlink(missing_ok=True)
            poster_path = new_poster
        except Exception as e:
            return jsonify({"success": False, "error": f"Invalid poster image: {e}"}), 400

    def _parse_int(v, fallback):
        if v is None or v == "":
            return fallback
        try:
            return max(0, int(float(v)))
        except Exception:
            return fallback

    update_payload = {
        "title": (src.get("title") if "title" in src else existing["title"]).strip()[:160],
        "category": (src.get("category") if "category" in src else existing["category"]).strip()[:50],
        "description": (src.get("description") if "description" in src else existing["description"]).strip()[:1200],
        "event_date": (src.get("event_date") if "event_date" in src else existing["event_date"]).strip()[:80],
        "venue": (src.get("venue") if "venue" in src else existing["venue"]).strip()[:120],
        "poster_path": poster_path,
        "action_label": (src.get("action_label") if "action_label" in src else existing["action_label"]).strip()[:50],
        "action_url": action_url,
        "upi_id": (src.get("upi_id") if "upi_id" in src else existing["upi_id"]).strip()[:100],
        "payment_url": payment_url,
        "goal_amount": _parse_int(src.get("goal_amount"), existing["goal_amount"]),
        "raised_amount": _parse_int(src.get("raised_amount"), existing["raised_amount"]),
    }
    if "is_live" in src:
        update_payload["is_live"] = str(src.get("is_live")).lower() in ("true", "1", "yes", "on")
    if "is_featured" in src:
        update_payload["is_featured"] = str(src.get("is_featured")).lower() in ("true", "1", "yes", "on")

    ev = papers_storage.update_support_event(event_id, update_payload)
    return jsonify({"success": True, "event": ev, "message": "✅ Event updated!"})

@app.route("/api/admin/support/events/<int:event_id>/toggle", methods=["POST"])
@admin_required
def api_admin_toggle_support_event(event_id):
    data = request.json or {}
    is_live = data.get("is_live") if "is_live" in data else None
    ev = papers_storage.toggle_support_event_live(event_id, is_live=is_live)
    if not ev:
        return jsonify({"success": False, "error": "Event not found"}), 404
    state = "LIVE on website" if ev["is_live"] else "HIDDEN (Draft)"
    return jsonify({"success": True, "event": ev, "message": f"Event is now {state}!"})

# ==========================================
# Student Recommendations APIs (Strictly Admin-Approved Only!)
# ==========================================

@app.route("/api/public/recommendations", methods=["GET", "POST"])
def api_public_recommendations():
    if request.method == "POST":
        client_ip = get_client_ip()
        wait_sec = check_rate_limit(_rec_attempts, client_ip, REC_MAX_PER_HOUR, UPLOAD_WINDOW_SECONDS)
        if wait_sec is not None:
            mins = max(1, (wait_sec + 59) // 60)
            return jsonify({
                "success": False,
                "error": f"Too many submissions. Please wait {mins} minute(s) before submitting again."
            }), 429

        data = request.json or request.form or {}
        student_name = (data.get("student_name") or "").strip()[:60]
        course_batch = (data.get("course_batch") or "").strip()[:80]
        category = (data.get("category") or "Recommendation").strip()[:40] or "Recommendation"
        message = (data.get("message") or "").strip()[:500]
        try:
            rating = max(1, min(5, int(data.get("rating") or 5)))
        except Exception:
            rating = 5

        if len(student_name) < 2:
            return jsonify({"success": False, "error": "Please enter your name (at least 2 characters)."}), 400
        if len(message) < 5:
            return jsonify({"success": False, "error": "Please write a short recommendation or suggestion (at least 5 characters)."}), 400

        record_rate_event(_rec_attempts, client_ip)
        rec = papers_storage.create_recommendation({
            "student_name": student_name,
            "course_batch": course_batch,
            "category": category,
            "message": message,
            "rating": rating
        })
        logger.info(f"Student recommendation #{rec['id']} submitted by '{student_name}' from {client_ip} (status=pending)")
        return jsonify({
            "success": True,
            "message": "🙏 Thank you! Your recommendation has been submitted and will appear live on the website after Admin approval."
        })

    # GET: strictly approved recommendations ONLY
    recs = papers_storage.get_recommendations(status="approved", limit=50)
    return jsonify({"success": True, "count": len(recs), "recommendations": recs})

@app.route("/api/admin/recommendations", methods=["GET"])
@admin_required
def api_admin_get_recommendations():
    status = request.args.get("status", "pending")
    recs = papers_storage.get_recommendations(status=status, limit=200)
    stats = papers_storage.get_recommendation_stats()
    return jsonify({"success": True, "recommendations": recs, "stats": stats})

@app.route("/api/admin/recommendations/<int:rec_id>/status", methods=["POST"])
@admin_required
def api_admin_update_recommendation_status(rec_id):
    data = request.json or {}
    new_status = (data.get("status") or "").strip().lower()
    if new_status not in ("approved", "pending", "rejected"):
        return jsonify({"success": False, "error": "Invalid status"}), 400
    admin_reply = data.get("admin_reply")
    if admin_reply is not None:
        admin_reply = str(admin_reply).strip()[:300]
    ok = papers_storage.update_recommendation_status(rec_id, new_status, admin_reply=admin_reply)
    if not ok:
        return jsonify({"success": False, "error": "Recommendation not found"}), 404
    return jsonify({"success": True, "status": new_status, "message": f"Recommendation marked as {new_status}!"})

@app.route("/api/admin/recommendations/<int:rec_id>", methods=["DELETE"])
@admin_required
def api_admin_delete_recommendation(rec_id):
    ok = papers_storage.delete_recommendation(rec_id)
    if not ok:
        return jsonify({"success": False, "error": "Recommendation not found"}), 404
    return jsonify({"success": True, "message": "Recommendation deleted permanently."})

# ==========================================
# Admin Password & Security Management APIs
# ==========================================

@app.route("/api/admin/security/password", methods=["GET", "POST"])
@admin_required
def api_admin_password_security():
    """Check Admin password security status or update password with a 600k-round salted PBKDF2-SHA256 hash."""
    if request.method == "POST":
        data = request.json or {}
        current_password = data.get("current_password") or ""
        new_password = data.get("new_password") or ""
        confirm_password = data.get("confirm_password") or ""
        new_username = (data.get("new_username") or "").strip()[:40]

        current_user = get_live_admin_username()
        valid, _ = verify_admin_credentials(current_user, current_password)
        if not valid:
            return jsonify({"success": False, "error": "Current password is incorrect."}), 400

        if new_password != confirm_password:
            return jsonify({"success": False, "error": "New password and Confirm password do not match."}), 400

        strength_err = validate_strong_password(new_password)
        if strength_err:
            return jsonify({"success": False, "error": strength_err}), 400

        if new_username and not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", new_username):
            return jsonify({"success": False, "error": "Username must be 3-40 letters, numbers, dots, underscores, or hyphens."}), 400

        # Generate strong 600,000-round salted PBKDF2-SHA256 hash (NEVER store plaintext!)
        pw_hash = generate_password_hash(new_password, method="pbkdf2:sha256:600000")
        papers_storage.set_setting("admin_password_hash", pw_hash)
        final_user = new_username or current_user
        if new_username:
            papers_storage.set_setting("admin_username", final_user)
            os.environ["ADMIN_USERNAME"] = final_user
        os.environ["ADMIN_PASSWORD_HASH"] = pw_hash

        # Sync salted hash to local .env if present (and remove plaintext ADMIN_PASSWORD!)
        env_path = BASE_DIR / ".env"
        if env_path.exists():
            try:
                lines = env_path.read_text(encoding="utf-8").splitlines()
                out_lines = []
                replaced_hash = False
                replaced_user = False
                for line in lines:
                    if line.startswith("ADMIN_PASSWORD="):
                        continue  # Remove plaintext password from local .env!
                    elif line.startswith("ADMIN_PASSWORD_HASH="):
                        out_lines.append(f"ADMIN_PASSWORD_HASH={pw_hash}")
                        replaced_hash = True
                    elif line.startswith("ADMIN_USERNAME="):
                        out_lines.append(f"ADMIN_USERNAME={final_user}")
                        replaced_user = True
                    else:
                        out_lines.append(line)
                if not replaced_user:
                    out_lines.append(f"ADMIN_USERNAME={final_user}")
                if not replaced_hash:
                    out_lines.append(f"ADMIN_PASSWORD_HASH={pw_hash}")
                env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
            except Exception as e:
                logger.warning(f"Could not sync hashed password to local .env: {e}")

        # Rotate session version to instantly kick out any other browsers/devices!
        new_sv = rotate_admin_session_version()
        session["sv"] = new_sv
        session["admin_user"] = final_user
        logger.info(f"Admin updated password to PBKDF2-SHA256 salted hash & rotated all other sessions (user='{final_user}')")
        return jsonify({
            "success": True,
            "username": final_user,
            "railway_hash": pw_hash,
            "message": "✅ Password secured with salted PBKDF2-SHA256 hash & all other devices logged out!"
        })

    mode, _ = get_admin_password_source()
    return jsonify({
        "success": True,
        "username": get_live_admin_username(),
        "auth_mode": mode,
        "is_hashed": mode in ("db_hash", "env_hash"),
        "has_persistent_secret_key": HAS_PERSISTENT_SECRET_KEY
    })

@app.route("/api/admin/security/logout-all", methods=["POST"])
@admin_required
def api_admin_logout_all():
    """Revoke every active Admin session across all browsers/devices."""
    new_sv = rotate_admin_session_version()
    session["sv"] = new_sv
    return jsonify({"success": True, "message": "✅ All other Admin devices have been logged out!"})

# Start background sau.int auto-sync automatically even when served via Gunicorn on Railway
if os.getenv("DISABLE_AUTO_SYNC", "false").lower() != "true":
    start_background_auto_sync()

if __name__ == "__main__":
    start_background_auto_sync()
    port = PORT
    print(f"\n🌐 {UNIVERSITY_SHORT_NAME} Dashboard running at: http://localhost:{port}")
    print(f"🔄 Auto-Sync enabled: Checking {UNIVERSITY_WEBSITE} every {AUTO_SYNC_INTERVAL_MINUTES} minutes!")
    print(f"👉 Open this in your browser to manage notices and post with 1 click!\n")
    app.run(host="0.0.0.0", port=port, debug=False)
