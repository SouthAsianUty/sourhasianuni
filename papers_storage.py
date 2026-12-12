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

SUPPORT_UPLOAD_DIR = UPLOADS_DIR / "support"
SUPPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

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

DEFAULT_SAU_COURSE_SLUGS = {slug for _, slug, _, _ in DEFAULT_SAU_COURSES}
UNCATEGORIZED_COURSE_NAME = "Other / Uncategorized (Pending Review)"
UNCATEGORIZED_COURSE_SLUG = "other-uncategorized-pending"

DEFAULT_PAPER_CATEGORIES = [
    "End-Term Exam Paper",
    "Mid-Term Exam Paper",
    "Exam Paper",
    "Assignment",
    "Notes / Syllabus",
    "Other",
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
                    is_approved INTEGER NOT NULL DEFAULT 1,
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
                    uploader_note TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    approved_at TEXT,
                    FOREIGN KEY (course_id) REFERENCES courses(id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS paper_categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS site_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS support_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Campus Event',
                    description TEXT DEFAULT '',
                    event_date TEXT DEFAULT '',
                    venue TEXT DEFAULT '',
                    poster_path TEXT DEFAULT '',
                    action_label TEXT DEFAULT '',
                    action_url TEXT DEFAULT '',
                    upi_id TEXT DEFAULT '',
                    payment_url TEXT DEFAULT '',
                    goal_amount INTEGER DEFAULT 0,
                    raised_amount INTEGER DEFAULT 0,
                    is_live INTEGER NOT NULL DEFAULT 0,
                    is_featured INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS recommendations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_name TEXT NOT NULL,
                    course_batch TEXT DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'Recommendation',
                    message TEXT NOT NULL,
                    rating INTEGER NOT NULL DEFAULT 5,
                    status TEXT NOT NULL DEFAULT 'pending',
                    admin_reply TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    approved_at TEXT
                )
            """)
            conn.commit()

            cur = conn.cursor()

            # Auto-migrate courses table with is_approved column if missing
            cur.execute("PRAGMA table_info(courses)")
            course_cols = [c[1] for c in cur.fetchall()]
            if "is_approved" not in course_cols:
                conn.execute("ALTER TABLE courses ADD COLUMN is_approved INTEGER NOT NULL DEFAULT 1")
                conn.commit()

            # Auto-hide any non-default custom courses that have ZERO approved papers
            # (Prevents unapproved student-typed custom course names like "xxyxxy" from showing publicly!)
            placeholders = ",".join(["?"] * len(DEFAULT_SAU_COURSE_SLUGS))
            conn.execute(
                f"""
                UPDATE courses
                SET is_approved = 0
                WHERE slug NOT IN ({placeholders})
                  AND id NOT IN (SELECT DISTINCT course_id FROM papers WHERE status = 'approved')
                """,
                tuple(DEFAULT_SAU_COURSE_SLUGS)
            )
            conn.commit()

            # Auto-migrate existing papers table with Google Drive & private admin note columns if missing
            cur.execute("PRAGMA table_info(papers)")
            paper_cols = [c[1] for c in cur.fetchall()]
            for col_name, col_def in [
                ("storage_type", "TEXT DEFAULT 'local'"),
                ("gdrive_file_id", "TEXT"),
                ("gdrive_view_url", "TEXT"),
                ("gdrive_download_url", "TEXT"),
                ("uploader_note", "TEXT DEFAULT ''"),
            ]:
                if col_name not in paper_cols:
                    conn.execute(f"ALTER TABLE papers ADD COLUMN {col_name} {col_def}")
            conn.commit()

            # Seed default paper categories
            for cat_name in DEFAULT_PAPER_CATEGORIES:
                conn.execute(
                    "INSERT OR IGNORE INTO paper_categories (name) VALUES (?)",
                    (cat_name,)
                )
            conn.commit()

            # Seed default SAU courses if table is empty
            cur.execute("SELECT COUNT(*) FROM courses")
            if cur.fetchone()[0] == 0:
                for name, slug, faculty, level in DEFAULT_SAU_COURSES:
                    conn.execute(
                        "INSERT OR IGNORE INTO courses (name, slug, faculty, level, is_approved) VALUES (?, ?, ?, ?, 1)",
                        (name, slug, faculty, level)
                    )
                conn.commit()

            # Default site settings (all support/donation features OFF until Admin enables!)
            defaults = {
                "youtube_tutorial_url": "",
                "auto_approve_papers": "false",
                "support_page_enabled": "false",
                "support_home_enabled": "false",
                "donation_box_enabled": "false",
                "support_nav_label": "Support & Events",
                "support_headline": "Support SAU Student Community & Events",
                "support_subtext": "Contribute to student-led events, campus initiatives, or help keep southasianuni.com running free for every SAU student.",
                "donation_upi_id": "",
                "donation_upi_name": "South Asian University Student Portal",
                "donation_qr_path": "",
                "donation_payment_url": "",
                "donation_note": "Every contribution directly supports campus events, domain & hosting costs, and student welfare.",
                "donation_goal": "0",
                "donation_raised": "0"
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

    def get_support_settings(self) -> Dict[str, Any]:
        keys = [
            "support_page_enabled", "support_home_enabled", "donation_box_enabled",
            "support_nav_label", "support_headline", "support_subtext",
            "donation_upi_id", "donation_upi_name", "donation_qr_path",
            "donation_payment_url", "donation_note", "donation_goal", "donation_raised"
        ]
        raw = {k: self.get_setting(k, "") for k in keys}
        def _to_int(v: str) -> int:
            try:
                return max(0, int(float(v or 0)))
            except Exception:
                return 0
        return {
            "support_page_enabled": raw["support_page_enabled"].lower() == "true",
            "support_home_enabled": raw["support_home_enabled"].lower() == "true",
            "donation_box_enabled": raw["donation_box_enabled"].lower() == "true",
            "support_nav_label": raw["support_nav_label"] or "Support & Events",
            "support_headline": raw["support_headline"] or "Support SAU Student Community & Events",
            "support_subtext": raw["support_subtext"] or "",
            "donation_upi_id": raw["donation_upi_id"].strip(),
            "donation_upi_name": raw["donation_upi_name"] or "South Asian University Student Portal",
            "donation_qr_path": raw["donation_qr_path"].strip(),
            "donation_payment_url": raw["donation_payment_url"].strip(),
            "donation_note": raw["donation_note"].strip(),
            "donation_goal": _to_int(raw["donation_goal"]),
            "donation_raised": _to_int(raw["donation_raised"]),
        }

    # ---------- Courses ----------
    def get_all_courses(
        self,
        include_pending: bool = False,
        include_unapproved_courses: bool = False
    ) -> List[Dict[str, Any]]:
        status_filter = "" if include_pending else "AND p.status = 'approved'"
        course_filter = "" if include_unapproved_courses else "WHERE c.is_approved = 1"
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT
                    c.id, c.name, c.slug, c.faculty, c.level, c.is_approved,
                    COUNT(p.id) AS paper_count,
                    COUNT(DISTINCT LOWER(TRIM(p.subject_name))) AS subject_count
                FROM courses c
                LEFT JOIN papers p ON p.course_id = c.id {status_filter}
                {course_filter}
                GROUP BY c.id
                ORDER BY paper_count DESC, c.faculty ASC, c.name ASC
            """).fetchall()
            return [dict(r) for r in rows]

    def get_course_by_id(self, course_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
            return dict(row) if row else None

    def get_or_create_course(
        self,
        name: str,
        faculty: str = "Other Programmes",
        level: str = "Postgraduate",
        is_approved: int = 1
    ) -> Dict[str, Any]:
        clean_name = " ".join((name or "").split()).strip()
        if not clean_name:
            clean_name = UNCATEGORIZED_COURSE_NAME
            is_approved = 0
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM courses WHERE LOWER(name) = LOWER(?)", (clean_name,)).fetchone()
            if row:
                # If Admin explicitly creates/approves an existing unapproved course, mark it approved
                if is_approved == 1 and int(row["is_approved"] or 0) == 0:
                    conn.execute("UPDATE courses SET is_approved = 1 WHERE id = ?", (row["id"],))
                    conn.commit()
                    row = conn.execute("SELECT * FROM courses WHERE id = ?", (row["id"],)).fetchone()
                return dict(row)
            base_slug = UNCATEGORIZED_COURSE_SLUG if clean_name == UNCATEGORIZED_COURSE_NAME else slugify(clean_name)
            slug = base_slug
            idx = 2
            while conn.execute("SELECT 1 FROM courses WHERE slug = ?", (slug,)).fetchone():
                slug = f"{base_slug}-{idx}"
                idx += 1
            cur = conn.execute(
                "INSERT INTO courses (name, slug, faculty, level, is_approved) VALUES (?, ?, ?, ?, ?)",
                (clean_name, slug, faculty, level, int(bool(is_approved)))
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM courses WHERE id = ?", (cur.lastrowid,)).fetchone())

    def cleanup_orphan_unapproved_courses(self):
        """Remove unapproved student-typed custom courses that no longer have any papers attached."""
        with self._get_connection() as conn:
            conn.execute("""
                DELETE FROM courses
                WHERE is_approved = 0
                  AND id NOT IN (SELECT DISTINCT course_id FROM papers)
            """)
            conn.commit()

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

    # ---------- Paper Categories (Admin-Extensible) ----------
    def get_paper_categories(self) -> List[str]:
        with self._get_connection() as conn:
            rows = conn.execute("SELECT name FROM paper_categories ORDER BY id ASC").fetchall()
            cats = [r["name"] for r in rows if (r["name"] or "").strip()]
            # Also include any category already assigned to approved papers
            p_rows = conn.execute("SELECT DISTINCT TRIM(paper_type) AS pt FROM papers WHERE status = 'approved'").fetchall()
            seen = {c.lower() for c in cats}
            for r in p_rows:
                pt = (r["pt"] or "").strip()
                if pt and pt.lower() not in seen:
                    cats.append(pt)
                    seen.add(pt.lower())
            return cats

    def add_paper_category(self, name: str) -> str:
        clean = " ".join((name or "").split()).strip()[:60]
        if not clean:
            return "Other"
        with self._get_connection() as conn:
            row = conn.execute("SELECT name FROM paper_categories WHERE LOWER(name) = LOWER(?)", (clean,)).fetchone()
            if row:
                return row["name"]
            conn.execute("INSERT INTO paper_categories (name) VALUES (?)", (clean,))
            conn.commit()
            return clean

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
                    storage_type, gdrive_file_id, gdrive_view_url, gdrive_download_url,
                    uploader_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                data["course_id"],
                data["course_name"],
                data["subject_name"].strip(),
                (data.get("semester") or "").strip(),
                (data.get("exam_year") or "").strip(),
                (data.get("paper_type") or "Other").strip(),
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
                data.get("gdrive_download_url"),
                (data.get("uploader_note") or "").strip()[:500]
            ))
            # If auto-approved, ensure its course is visible publicly (except placeholder uncategorized)
            if status == "approved":
                conn.execute(
                    "UPDATE courses SET is_approved = 1 WHERE id = ? AND slug != ?",
                    (data["course_id"], UNCATEGORIZED_COURSE_SLUG)
                )
            conn.commit()
            return dict(conn.execute("SELECT * FROM papers WHERE id = ?", (cur.lastrowid,)).fetchone())

    def get_papers(
        self,
        course_id: Optional[int] = None,
        subject_name: Optional[str] = None,
        status: Optional[str] = "approved",
        paper_type: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 200,
        include_private_notes: bool = False
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if course_id:
            clauses.append("p.course_id = ?")
            params.append(course_id)
        if subject_name:
            clauses.append("LOWER(TRIM(p.subject_name)) = LOWER(TRIM(?))")
            params.append(subject_name)
        if status and status != "all":
            clauses.append("p.status = ?")
            params.append(status)
        if paper_type and paper_type != "all":
            clauses.append("LOWER(p.paper_type) = LOWER(?)")
            params.append(paper_type)
        if search:
            clauses.append("(LOWER(p.title) LIKE ? OR LOWER(p.subject_name) LIKE ? OR LOWER(p.course_name) LIKE ? OR LOWER(p.exam_year) LIKE ?)")
            q = f"%{search.lower().strip()}%"
            params.extend([q, q, q, q])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT p.*, COALESCE(c.is_approved, 0) AS course_is_approved
                FROM papers p
                LEFT JOIN courses c ON c.id = p.course_id
                {where}
                ORDER BY
                    CASE p.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
                    p.exam_year DESC,
                    p.created_at DESC
                LIMIT ?
            """, params).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                if not include_private_notes:
                    d.pop("uploader_note", None)
                results.append(d)
            return results

    def get_paper_by_id(self, paper_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("""
                SELECT p.*, COALESCE(c.is_approved, 0) AS course_is_approved
                FROM papers p
                LEFT JOIN courses c ON c.id = p.course_id
                WHERE p.id = ?
            """, (paper_id,)).fetchone()
            return dict(row) if row else None

    def update_paper_details(
        self,
        paper_id: int,
        course_id: Optional[int] = None,
        custom_course: str = "",
        subject_name: Optional[str] = None,
        paper_type: Optional[str] = None,
        exam_year: Optional[str] = None,
        semester: Optional[str] = None,
        title: Optional[str] = None,
        approve_course: bool = False
    ) -> Optional[Dict[str, Any]]:
        paper = self.get_paper_by_id(paper_id)
        if not paper:
            return None

        new_course_id = paper["course_id"]
        new_course_name = paper["course_name"]

        if custom_course and custom_course.strip():
            course = self.get_or_create_course(custom_course.strip(), is_approved=1 if approve_course else 1)
            new_course_id = course["id"]
            new_course_name = course["name"]
        elif course_id:
            course = self.get_course_by_id(int(course_id))
            if course:
                new_course_id = course["id"]
                new_course_name = course["name"]

        new_subject = (subject_name if subject_name is not None else paper["subject_name"]).strip() or paper["subject_name"]
        new_type = (paper_type if paper_type is not None else paper["paper_type"]).strip()[:60] or paper["paper_type"]
        if new_type:
            new_type = self.add_paper_category(new_type)
        new_year = (exam_year if exam_year is not None else paper["exam_year"]).strip()
        new_sem = (semester if semester is not None else paper["semester"]).strip()
        new_title = (title if title is not None else paper["title"]).strip()
        if not new_title:
            yr = f" ({new_year})" if new_year else ""
            sm = f" - {new_sem}" if new_sem else ""
            new_title = f"{new_subject} - {new_type}{yr}{sm}"[:160]

        with self._get_connection() as conn:
            conn.execute("""
                UPDATE papers
                SET course_id = ?, course_name = ?, subject_name = ?,
                    paper_type = ?, exam_year = ?, semester = ?, title = ?
                WHERE id = ?
            """, (new_course_id, new_course_name, new_subject, new_type, new_year, new_sem, new_title, paper_id))
            conn.commit()

        # Remove any orphaned unapproved custom course left behind after Admin re-categorized
        self.cleanup_orphan_unapproved_courses()
        return self.get_paper_by_id(paper_id)

    def update_paper_status(self, paper_id: int, status: str) -> bool:
        paper = self.get_paper_by_id(paper_id)
        if not paper:
            return False
        approved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status == "approved" else None
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE papers SET status = ?, approved_at = COALESCE(?, approved_at) WHERE id = ?",
                (status, approved_at, paper_id)
            )
            if status == "approved":
                # Only promote a custom course to public visibility once Admin approves a paper under it
                conn.execute("UPDATE courses SET is_approved = 1 WHERE id = ?", (paper["course_id"],))
            else:
                # If a non-default custom course no longer has ANY approved papers, hide it from public again!
                placeholders = ",".join(["?"] * len(DEFAULT_SAU_COURSE_SLUGS))
                conn.execute(
                    f"""
                    UPDATE courses
                    SET is_approved = 0
                    WHERE id = ?
                      AND slug NOT IN ({placeholders})
                      AND id NOT IN (SELECT DISTINCT course_id FROM papers WHERE status = 'approved')
                    """,
                    (paper["course_id"], *DEFAULT_SAU_COURSE_SLUGS)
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
            # If the deleted paper was the last approved paper in a non-default custom course, hide/clean it
            placeholders = ",".join(["?"] * len(DEFAULT_SAU_COURSE_SLUGS))
            conn.execute(
                f"""
                UPDATE courses
                SET is_approved = 0
                WHERE id = ?
                  AND slug NOT IN ({placeholders})
                  AND id NOT IN (SELECT DISTINCT course_id FROM papers WHERE status = 'approved')
                """,
                (paper["course_id"], *DEFAULT_SAU_COURSE_SLUGS)
            )
            conn.commit()
            ok = cur.rowcount > 0
        self.cleanup_orphan_unapproved_courses()
        return ok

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
            total_courses = conn.execute("SELECT COUNT(*) FROM courses WHERE is_approved = 1").fetchone()[0]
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

    # ---------- Support & Campus Events (Admin-Controlled) ----------
    def get_support_events(self, live_only: bool = False) -> List[Dict[str, Any]]:
        where = "WHERE is_live = 1" if live_only else ""
        with self._get_connection() as conn:
            rows = conn.execute(f"""
                SELECT * FROM support_events
                {where}
                ORDER BY is_featured DESC, is_live DESC, created_at DESC
            """).fetchall()
            return [dict(r) for r in rows]

    def get_support_event_by_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM support_events WHERE id = ?", (event_id,)).fetchone()
            return dict(row) if row else None

    def create_support_event(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._get_connection() as conn:
            cur = conn.execute("""
                INSERT INTO support_events (
                    title, category, description, event_date, venue,
                    poster_path, action_label, action_url,
                    upi_id, payment_url, goal_amount, raised_amount,
                    is_live, is_featured, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                data["title"].strip(),
                (data.get("category") or "Campus Event").strip(),
                (data.get("description") or "").strip(),
                (data.get("event_date") or "").strip(),
                (data.get("venue") or "").strip(),
                (data.get("poster_path") or "").strip(),
                (data.get("action_label") or "").strip(),
                (data.get("action_url") or "").strip(),
                (data.get("upi_id") or "").strip(),
                (data.get("payment_url") or "").strip(),
                max(0, int(data.get("goal_amount") or 0)),
                max(0, int(data.get("raised_amount") or 0)),
                1 if data.get("is_live") else 0,
                1 if data.get("is_featured") else 0,
                now,
                now
            ))
            conn.commit()
            return dict(conn.execute("SELECT * FROM support_events WHERE id = ?", (cur.lastrowid,)).fetchone())

    def update_support_event(self, event_id: int, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self.get_support_event_by_id(event_id)
        if not existing:
            return None
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE support_events
                SET title = ?, category = ?, description = ?, event_date = ?, venue = ?,
                    poster_path = ?, action_label = ?, action_url = ?,
                    upi_id = ?, payment_url = ?, goal_amount = ?, raised_amount = ?,
                    is_live = ?, is_featured = ?, updated_at = ?
                WHERE id = ?
            """, (
                (data.get("title") if data.get("title") is not None else existing["title"]).strip(),
                (data.get("category") if data.get("category") is not None else existing["category"]).strip(),
                (data.get("description") if data.get("description") is not None else existing["description"]).strip(),
                (data.get("event_date") if data.get("event_date") is not None else existing["event_date"]).strip(),
                (data.get("venue") if data.get("venue") is not None else existing["venue"]).strip(),
                (data.get("poster_path") if data.get("poster_path") is not None else existing["poster_path"]).strip(),
                (data.get("action_label") if data.get("action_label") is not None else existing["action_label"]).strip(),
                (data.get("action_url") if data.get("action_url") is not None else existing["action_url"]).strip(),
                (data.get("upi_id") if data.get("upi_id") is not None else existing["upi_id"]).strip(),
                (data.get("payment_url") if data.get("payment_url") is not None else existing["payment_url"]).strip(),
                max(0, int(data["goal_amount"])) if "goal_amount" in data and data["goal_amount"] is not None else existing["goal_amount"],
                max(0, int(data["raised_amount"])) if "raised_amount" in data and data["raised_amount"] is not None else existing["raised_amount"],
                (1 if data["is_live"] else 0) if "is_live" in data else existing["is_live"],
                (1 if data["is_featured"] else 0) if "is_featured" in data else existing["is_featured"],
                now,
                event_id
            ))
            conn.commit()
        return self.get_support_event_by_id(event_id)

    def toggle_support_event_live(self, event_id: int, is_live: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        existing = self.get_support_event_by_id(event_id)
        if not existing:
            return None
        new_val = (1 if is_live else 0) if is_live is not None else (0 if existing["is_live"] else 1)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE support_events SET is_live = ?, updated_at = ? WHERE id = ?",
                (new_val, now, event_id)
            )
            conn.commit()
        return self.get_support_event_by_id(event_id)

    def delete_support_event(self, event_id: int) -> bool:
        existing = self.get_support_event_by_id(event_id)
        if not existing:
            return False
        if existing.get("poster_path"):
            try:
                p = SUPPORT_UPLOAD_DIR / Path(existing["poster_path"]).name
                if p.exists():
                    p.unlink()
            except Exception as e:
                logger.warning(f"Could not delete poster for event {event_id}: {e}")
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM support_events WHERE id = ?", (event_id,))
            conn.commit()
            return cur.rowcount > 0

    # ---------- Student Recommendations (Admin-Moderated) ----------
    def create_recommendation(self, data: Dict[str, Any]) -> Dict[str, Any]:
        rating = max(1, min(5, int(data.get("rating") or 5)))
        with self._get_connection() as conn:
            cur = conn.execute("""
                INSERT INTO recommendations (
                    student_name, course_batch, category, message, rating, status
                ) VALUES (?, ?, ?, ?, ?, 'pending')
            """, (
                data["student_name"].strip(),
                (data.get("course_batch") or "").strip(),
                (data.get("category") or "Recommendation").strip(),
                data["message"].strip(),
                rating
            ))
            conn.commit()
            return dict(conn.execute("SELECT * FROM recommendations WHERE id = ?", (cur.lastrowid,)).fetchone())

    def get_recommendations(self, status: str = "approved", limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            if status and status != "all":
                rows = conn.execute("""
                    SELECT * FROM recommendations
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                """, (status, limit)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM recommendations
                    ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, created_at DESC
                    LIMIT ?
                """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    def get_recommendation_stats(self) -> Dict[str, int]:
        with self._get_connection() as conn:
            pending = conn.execute("SELECT COUNT(*) FROM recommendations WHERE status = 'pending'").fetchone()[0]
            approved = conn.execute("SELECT COUNT(*) FROM recommendations WHERE status = 'approved'").fetchone()[0]
            return {"pending": pending, "approved": approved}

    def update_recommendation_status(self, rec_id: int, status: str, admin_reply: Optional[str] = None) -> bool:
        approved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status == "approved" else None
        with self._get_connection() as conn:
            if admin_reply is not None:
                cur = conn.execute(
                    "UPDATE recommendations SET status = ?, admin_reply = ?, approved_at = COALESCE(?, approved_at) WHERE id = ?",
                    (status, admin_reply.strip(), approved_at, rec_id)
                )
            else:
                cur = conn.execute(
                    "UPDATE recommendations SET status = ?, approved_at = COALESCE(?, approved_at) WHERE id = ?",
                    (status, approved_at, rec_id)
                )
            conn.commit()
            return cur.rowcount > 0

    def delete_recommendation(self, rec_id: int) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM recommendations WHERE id = ?", (rec_id,))
            conn.commit()
            return cur.rowcount > 0
