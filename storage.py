import sqlite3
import hashlib
import json
from datetime import datetime
from typing import Optional, Dict, Any, List
import logging
from config import DB_PATH, UNIVERSITY_WEBSITE

logger = logging.getLogger("automation.storage")

def compute_announcement_id(title: str, url: Optional[str] = None, pdf_url: Optional[str] = None) -> str:
    """Generate a stable unique hash identifier for an announcement."""
    normalized_title = "".join(title.lower().split())
    raw = f"{normalized_title}_{url or ''}_{pdf_url or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

class Storage:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS announcements (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    page_url TEXT,
                    pdf_url TEXT,
                    attachments_json TEXT,
                    source TEXT,
                    date_found TEXT,
                    posted_instagram INTEGER DEFAULT 0,
                    posted_instagram_at TEXT,
                    notified INTEGER DEFAULT 0,
                    notified_at TEXT,
                    instagram_post_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
            # Migrate older database if columns are missing
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(announcements)")
            existing_cols = [c[1] for c in cursor.fetchall()]
            if "posted_instagram_at" not in existing_cols:
                conn.execute("ALTER TABLE announcements ADD COLUMN posted_instagram_at TEXT")
            if "notified_at" not in existing_cols:
                conn.execute("ALTER TABLE announcements ADD COLUMN notified_at TEXT")
            if "caption" not in existing_cols:
                conn.execute("ALTER TABLE announcements ADD COLUMN caption TEXT")
            conn.commit()

    def is_seen(self, ann_id: str) -> bool:
        """Check if announcement has already been recorded."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM announcements WHERE id = ?", (ann_id,))
            return cursor.fetchone() is not None

    def is_posted(self, ann_id: str) -> bool:
        """Check if announcement has already been posted to Instagram."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT posted_instagram FROM announcements WHERE id = ?", (ann_id,))
            row = cursor.fetchone()
            return bool(row and row["posted_instagram"])

    def is_notified(self, ann_id: str) -> bool:
        """Check if notification has already been sent."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT notified FROM announcements WHERE id = ?", (ann_id,))
            row = cursor.fetchone()
            return bool(row and row["notified"])

    def save_announcement(self, data: Dict[str, Any]) -> str:
        """Insert or update announcement into database without creating title duplicates."""
        ann_id = data.get("id") or compute_announcement_id(
            data["title"], data.get("page_url"), data.get("pdf_url")
        )
        caption_val = data.get("caption") or data.get("default_caption")
        attachments_str = json.dumps(data.get("attachments", []))
        title_clean = " ".join(str(data["title"]).split()).strip()
        norm_title = "".join(title_clean.lower().split())

        with self._get_connection() as conn:
            # Deduplicate by normalized title for non-Instagram items so posted history is preserved
            if not str(ann_id).startswith("ig_") and len(norm_title) >= 12:
                cursor = conn.cursor()
                cursor.execute("SELECT id, title, attachments_json FROM announcements WHERE id NOT LIKE 'ig_%'")
                for row in cursor.fetchall():
                    existing_norm = "".join(str(row["title"]).lower().split())
                    if existing_norm == norm_title and row["id"] != ann_id:
                        ann_id = row["id"]
                        break

            conn.execute("""
                INSERT INTO announcements (
                    id, title, page_url, pdf_url, attachments_json, source, date_found, posted_instagram, notified, caption
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    date_found = excluded.date_found,
                    source = excluded.source,
                    pdf_url = COALESCE(excluded.pdf_url, announcements.pdf_url),
                    page_url = COALESCE(excluded.page_url, announcements.page_url),
                    attachments_json = CASE
                        WHEN excluded.attachments_json IS NOT NULL AND excluded.attachments_json != '[]'
                        THEN excluded.attachments_json
                        ELSE announcements.attachments_json
                    END,
                    caption = COALESCE(excluded.caption, announcements.caption)
            """, (
                ann_id,
                title_clean,
                data.get("page_url"),
                data.get("pdf_url"),
                attachments_str,
                data.get("source", UNIVERSITY_WEBSITE),
                data.get("date_found", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                1 if data.get("posted_instagram") else 0,
                1 if data.get("notified") else 0,
                caption_val
            ))
            conn.commit()
        return ann_id

    def update_caption(self, ann_id: str, caption: str):
        """Update review caption for an announcement."""
        with self._get_connection() as conn:
            conn.execute("UPDATE announcements SET caption = ? WHERE id = ?", (caption, ann_id))
            conn.commit()

    def mark_as_posted(self, ann_id: str, post_id: Optional[str] = None):
        """Mark announcement as posted to Instagram with timestamp."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE announcements
                SET posted_instagram = 1, instagram_post_id = ?, posted_instagram_at = ?
                WHERE id = ?
            """, (post_id or "posted", now_str, ann_id))
            conn.commit()

    def mark_as_notified(self, ann_id: str):
        """Mark notification sent with timestamp."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE announcements
                SET notified = 1, notified_at = ?
                WHERE id = ?
            """, (now_str, ann_id))
            conn.commit()

    def get_announcement(self, ann_id: str) -> Optional[Dict[str, Any]]:
        """Get single announcement by ID."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM announcements WHERE id = ?", (ann_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Get most recent announcements recorded, ordered by official upload date."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM announcements
                ORDER BY date_found DESC, created_at DESC
                LIMIT ?
            """, (limit,))
            return [dict(row) for row in cursor.fetchall()]
