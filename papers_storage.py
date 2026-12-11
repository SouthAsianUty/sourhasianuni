import sqlite3
import re
import logging
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional

from config import DB_PATH, UPLOADS_DIR

logger = logging.getLogger("sau_automation.papers")

PAPERS_UPLOAD_DIR = UPLOADS_DIR / "papers"
PAPERS_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_SAU_COURSES = [
    # Computer Science, AI & Engineering
    ("B.Tech Computer Science & Engineering", "btech-cse", "Engineering & Computer Science", "Undergraduate"),
    ("B.Tech Mathematics & Computing", "btech-math-computing", "Engineering & Computer Science", "Undergraduate"),
    ("BCA (Bachelor of Computer Applications)", "bca", "Engineering & Computer Science", "Undergraduate"),
    ("M.Sc. Computer Science", "msc-cs", "Engineering & Computer Science", "Postgraduate"),
    ("M.Tech. Computer Science", "mtech-cs", "Engineering & Computer Science", "Postgraduate"),
    ("Integrated M.Sc. - M.Tech. Computer Science", "integrated-msc-mtech-cs", "Engineering & Computer Science", "Integrated"),
    ("MCA (Master of Computer Applications)", "mca", "Engineering & Computer Science", "Postgraduate"),
    ("M.S. Data Science & AI", "ms-data-science-ai", "Engineering & Computer Science", "Postgraduate"),
    ("M.Sc. Applied Mathematics", "msc-applied-math", "Engineering & Computer Science", "Postgraduate"),
    # Management & Business
    ("BBA (Bachelor of Business Administration)", "bba", "Management & Business", "Undergraduate"),
    ("MBA (Master of Business Administration)", "mba", "Management & Business", "Postgraduate"),
    ("Integrated BBA - MBA", "integrated-bba-mba", "Management & Business", "Integrated"),
    ("Executive MBA", "executive-mba", "Management & Business", "Postgraduate"),
    # Life & Physical Sciences
    ("M.Sc. Biotechnology", "msc-biotechnology", "Life & Physical Sciences", "Postgraduate"),
    ("M.Sc. Physics", "msc-physics", "Life & Physical Sciences", "Postgraduate"),
    ("M.S. Climate Change & Sustainability", "ms-climate-change", "Life & Physical Sciences", "Postgraduate"),
    # Social Sciences & Economics
    ("M.A. Economics", "ma-economics", "Economics & Social Sciences", "Postgraduate"),
    ("M.A. International Relations", "ma-international-relations", "Economics & Social Sciences", "Postgraduate"),
    ("M.A. Sociology", "ma-sociology", "Economics & Social Sciences", "Postgraduate"),
    # Legal Studies
    ("LL.M. (Master of Laws)", "llm", "Legal Studies", "Postgraduate"),
    # Media, Arts & Design
    ("Communication Design & Graphics", "communication-design-graphics", "Media, Arts & Design", "Undergraduate"),
    ("Fashion Design, Modelling & Styling", "fashion-design", "Media, Arts & Design", "Undergraduate"),
    ("Vocal Music & Art of Singing", "vocal-music", "Media, Arts & Design", "Undergraduate"),
    # Doctoral
    ("Ph.D. / Executive Ph.D. Programmes", "phd-programmes", "Doctoral & Research", "Doctoral"),
]


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return s or "course"


class PapersStorage:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS courses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    slug TEXT NOT NULL UNIQUE,
                    faculty TEXT NOT NULL DEFAULT 'General',
                    level TEXT NOT NULL DEFAULT 'Postgraduate',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS papers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    course_id INTEGER NOT NULL,
                    course_name TEXT NOT NULL,
                    subject_name TEXT NOT NULL,
                    semester TEXT DEFAULT '',
                    exam_year TEXT DEFAULT '',
                    paper_type TEXT NOT NULL DEFAULT 'Exam Paper',
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    file_path TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    file_size INTEGER DEFAULT 0,
                    uploader_name TEXT DEFAULT 'SAU Student',
                    status TEXT NOT NULL DEFAULT 'pending',
                    downloads INTEGER DEFAULT 0,
                    storage_type TEXT DEFAULT 'local',
                    gdrive_file_id TEXT,
                    gdrive_view_url TEXT,
                    gdrive_download_url TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    approved_at TEXT,
                    FOREIGN KEY (course_id) REFERENCES courses(id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS site_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            conn.commit()

            # Auto-migrate existing papers table with Google Drive columns if missing
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(papers)")
            paper_cols = [c[1] for c in cur.fetchall()]
            for col_name, col_def in [
                ("storage_type", "TEXT DEFAULT 'local'"),
                ("gdrive_file_id", "TEXT"),
                ("gdrive_view_url", "TEXT"),
                ("gdrive_download_url", "TEXT"),
            ]:
                if col_name not in paper_cols:
                    conn.execute(f"ALTER TABLE papers ADD COLUMN {col_name} {col_def}")
            conn.commit()

            # Seed default SAU courses if table is empty
            cur.execute("SELECT COUNT(*) FROM courses")
            if cur.fetchone()[0] == 0:
                for name, slug, faculty, level in DEFAULT_SAU_COURSES:
                    conn.execute(
                        "INSERT OR IGNORE INTO courses (name, slug, faculty, level) VALUES (?, ?, ?, ?)",
                        (name, slug, faculty, level)
                    )
                conn.commit()

            # Default site settings
            defaults = {
                "youtube_tutorial_url": "",
                "auto_approve_papers": "false"
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO site_settings (key, value) VALUES (?, ?)",
                    (k, v)
                )
            conn.commit()

    # ---------- Settings ----------
    def get_setting(self, key: str, default: str = "") -> str:
        with self._get_connection() as conn:
            row = conn.execute("SELECT value FROM site_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row and row["value"] is not None else default

    def set_setting(self, key: str, value: str):
        with self._get_connection() as conn:
            conn.execute(
                "INSERT INTO site_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value)
            )
            conn.commit()

    # ---------- Courses ----------
    def get_all_courses(self, include_pending: bool = False) -> List[Dict[str, Any]]:
        status_filter = "" if include_pending else "AND p.status = 'approved'"
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT
                    c.id, c.name, c.slug, c.faculty, c.level,
                    COUNT(p.id) AS paper_count,
                    COUNT(DISTINCT LOWER(TRIM(p.subject_name))) AS subject_count
                FROM courses c
                LEFT JOIN papers p ON p.course_id = c.id {status_filter}
                GROUP BY c.id
                ORDER BY paper_count DESC, c.faculty ASC, c.name ASC
            """).fetchall()
            return [dict(r) for r in rows]

    def get_course_by_id(self, course_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
            return dict(row) if row else None

    def get_or_create_course(self, name: str, faculty: str = "Other Programmes", level: str = "Postgraduate") -> Dict[str, Any]:
        clean_name = " ".join(name.split()).strip()
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM courses WHERE LOWER(name) = LOWER(?)", (clean_name,)).fetchone()
            if row:
                return dict(row)
            base_slug = slugify(clean_name)
            slug = base_slug
            idx = 2
            while conn.execute("SELECT 1 FROM courses WHERE slug = ?", (slug,)).fetchone():
                slug = f"{base_slug}-{idx}"
                idx += 1
            cur = conn.execute(
                "INSERT INTO courses (name, slug, faculty, level) VALUES (?, ?, ?, ?)",
                (clean_name, slug, faculty, level)
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM courses WHERE id = ?", (cur.lastrowid,)).fetchone())

    # ---------- Subjects ----------
    def get_subjects_for_course(self, course_id: int, include_pending: bool = False) -> List[Dict[str, Any]]:
        status_clause = "" if include_pending else "AND status = 'approved'"
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT
                    TRIM(subject_name) AS subject_name,
                    COUNT(*) AS paper_count,
                    MAX(exam_year) AS latest_year,
                    GROUP_CONCAT(DISTINCT paper_type) AS types
                FROM papers
                WHERE course_id = ? {status_clause}
                GROUP BY LOWER(TRIM(subject_name))
                ORDER BY paper_count DESC, subject_name ASC
            """, (course_id,)).fetchall()
            return [dict(r) for r in rows]

    # ---------- Papers ----------
    def create_paper(self, data: Dict[str, Any]) -> Dict[str, Any]:
        auto_approve = self.get_setting("auto_approve_papers", "false").lower() == "true"
        status = data.get("status") or ("approved" if auto_approve else "pending")
        approved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status == "approved" else None
        with self._get_connection() as conn:
            cur = conn.execute("""
                INSERT INTO papers (
                    course_id, course_name, subject_name, semester, exam_year,
                    paper_type, title, description, file_path, original_filename,
                    file_size, uploader_name, status, approved_at,
                    storage_type, gdrive_file_id, gdrive_view_url, gdrive_download_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                data["course_id"],
                data["course_name"],
                data["subject_name"].strip(),
                (data.get("semester") or "").strip(),
                (data.get("exam_year") or "").strip(),
                (data.get("paper_type") or "Exam Paper").strip(),
                data["title"].strip(),
                (data.get("description") or "").strip(),
                data["file_path"],
                data["original_filename"],
                int(data.get("file_size") or 0),
                (data.get("uploader_name") or "SAU Student").strip() or "SAU Student",
                status,
                approved_at,
                data.get("storage_type") or "local",
                data.get("gdrive_file_id"),
                data.get("gdrive_view_url"),
                data.get("gdrive_download_url")
            ))
            conn.commit()
            return dict(conn.execute("SELECT * FROM papers WHERE id = ?", (cur.lastrowid,)).fetchone())

    def get_papers(
        self,
        course_id: Optional[int] = None,
        subject_name: Optional[str] = None,
        status: Optional[str] = "approved",
        paper_type: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 200
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if course_id:
            clauses.append("course_id = ?")
            params.append(course_id)
        if subject_name:
            clauses.append("LOWER(TRIM(subject_name)) = LOWER(TRIM(?))")
            params.append(subject_name)
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if paper_type and paper_type != "all":
            clauses.append("LOWER(paper_type) = LOWER(?)")
            params.append(paper_type)
        if search:
            clauses.append("(LOWER(title) LIKE ? OR LOWER(subject_name) LIKE ? OR LOWER(course_name) LIKE ? OR LOWER(exam_year) LIKE ?)")
            q = f"%{search.lower().strip()}%"
            params.extend([q, q, q, q])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT * FROM papers
                {where}
                ORDER BY
                    CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
                    exam_year DESC,
                    created_at DESC
                LIMIT ?
            """, params).fetchall()
            return [dict(r) for r in rows]

    def get_paper_by_id(self, paper_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
            return dict(row) if row else None

    def update_paper_status(self, paper_id: int, status: str) -> bool:
        approved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status == "approved" else None
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE papers SET status = ?, approved_at = COALESCE(?, approved_at) WHERE id = ?",
                (status, approved_at, paper_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_paper(self, paper_id: int) -> bool:
        paper = self.get_paper_by_id(paper_id)
        if not paper:
            return False
        if paper.get("storage_type") == "gdrive" and paper.get("gdrive_file_id"):
            try:
                from gdrive_storage import delete_gdrive_file
                delete_gdrive_file(paper["gdrive_file_id"])
            except Exception as e:
                logger.warning(f"Could not trash Google Drive file for paper {paper_id}: {e}")
        else:
            try:
                fp = PAPERS_UPLOAD_DIR / paper["file_path"]
                if fp.exists():
                    fp.unlink()
            except Exception as e:
                logger.warning(f"Could not delete file for paper {paper_id}: {e}")
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
            conn.commit()
            return cur.rowcount > 0

    def increment_downloads(self, paper_id: int):
        with self._get_connection() as conn:
            conn.execute("UPDATE papers SET downloads = downloads + 1 WHERE id = ?", (paper_id,))
            conn.commit()

    def get_top_contributors(self, limit: int = 8) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT
                    TRIM(uploader_name) AS name,
                    MAX(course_name) AS course_name,
                    COUNT(*) AS paper_count,
                    COALESCE(SUM(downloads), 0) AS total_downloads
                FROM papers
                WHERE status = 'approved'
                  AND TRIM(COALESCE(uploader_name, '')) != ''
                  AND LOWER(TRIM(uploader_name)) != 'anonymous'
                GROUP BY LOWER(TRIM(uploader_name))
                ORDER BY paper_count DESC, total_downloads DESC, MIN(created_at) ASC
                LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> Dict[str, Any]:
        with self._get_connection() as conn:
            total_courses = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
            approved_papers = conn.execute("SELECT COUNT(*) FROM papers WHERE status = 'approved'").fetchone()[0]
            pending_papers = conn.execute("SELECT COUNT(*) FROM papers WHERE status = 'pending'").fetchone()[0]
            total_downloads = conn.execute("SELECT COALESCE(SUM(downloads), 0) FROM papers WHERE status = 'approved'").fetchone()[0]
            contributors = conn.execute("SELECT COUNT(DISTINCT LOWER(TRIM(uploader_name))) FROM papers WHERE status = 'approved'").fetchone()[0]
            return {
                "total_courses": total_courses,
                "approved_papers": approved_papers,
                "pending_papers": pending_papers,
                "total_downloads": total_downloads,
                "contributors": contributors
            }
