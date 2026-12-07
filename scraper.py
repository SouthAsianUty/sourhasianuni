import subprocess
import logging
import re
from datetime import datetime
from typing import List, Dict, Any, Optional
from urllib.parse import urljoin
from bs4 import BeautifulSoup

from config import UNIVERSITY_WEBSITE, UNIVERSITY_SHORT_NAME
from storage import compute_announcement_id

logger = logging.getLogger("automation.scraper")

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

def fetch_url_content(url: str, timeout: int = 25) -> Optional[str]:
    """Fetch URL content using curl to guarantee compatibility with TLS / cipher suites."""
    try:
        cmd = [
            "curl",
            "-s",
            "-L",
            "--max-time", str(timeout),
            "-A", USER_AGENT,
            url
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return res.stdout.decode("utf-8", errors="ignore")
    except Exception as e:
        logger.error(f"Error fetching URL {url}: {e}")
        return None

def download_binary_file(url: str, target_path: str, timeout: int = 40) -> bool:
    """Download a PDF or image file directly to target_path using curl."""
    try:
        cmd = [
            "curl",
            "-s",
            "-L",
            "--max-time", str(timeout),
            "-A", USER_AGENT,
            url,
            "-o", target_path
        ]
        res = subprocess.run(cmd, check=True)
        return res.returncode == 0
    except Exception as e:
        logger.error(f"Failed to download file from {url} to {target_path}: {e}")
        return False

def parse_human_date(raw: Optional[str]) -> Optional[str]:
    """Parse human-readable dates like '27 Nov 2026', 'Published on 24 Nov 2026', '19 Nov 2026', '20/12/2026'."""
    if not raw:
        return None
    text = " ".join(raw.split()).strip()
    # Look for 'Published on DD Mon YYYY' or 'DD Mon YYYY'
    m = re.search(
        r'(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(202\d)',
        text, re.I
    )
    if m:
        day, mon, yr = int(m.group(1)), m.group(2)[:3].title(), int(m.group(3))
        try:
            dt = datetime.strptime(f"{day:02d} {mon} {yr}", "%d %b %Y")
            return dt.strftime("%Y-%m-%d 12:00:00")
        except Exception:
            pass

    # Look for 'Mon DD, YYYY' or 'Month DD YYYY'
    m2 = re.search(
        r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(202\d)',
        text, re.I
    )
    if m2:
        mon, day, yr = m2.group(1)[:3].title(), int(m2.group(2)), int(m2.group(3))
        try:
            dt = datetime.strptime(f"{day:02d} {mon} {yr}", "%d %b %Y")
            return dt.strftime("%Y-%m-%d 12:00:00")
        except Exception:
            pass

    # Look for DD/MM/YYYY or DD-MM-YYYY
    m3 = re.search(r'(\d{1,2})[/-](\d{1,2})[/-](202\d)', text)
    if m3:
        try:
            dt = datetime.strptime(f"{int(m3.group(1)):02d}/{int(m3.group(2)):02d}/{m3.group(3)}", "%d/%m/%Y")
            return dt.strftime("%Y-%m-%d 12:00:00")
        except Exception:
            pass

    return None

def extract_file_upload_date(url: str, table_raw_date: Optional[str] = None) -> str:
    """
    Extract the official upload timestamp from table/card text or PDF/upload URL.
    Returns ISO datetime string: 'YYYY-MM-DD HH:MM:SS'.
    """
    # 1. Parse raw date text if present
    if table_raw_date:
        raw = table_raw_date.strip()
        for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                dt = datetime.strptime(raw, fmt)
                return dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
        human = parse_human_date(raw)
        if human:
            return human

    # 2. Extract from filename timestamp pattern (e.g. C_20261024182246..., 2026-11-12, 20261021174607...)
    if url:
        m_iso = re.search(r'(202\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])', url)
        if m_iso:
            return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)} 12:00:00"

        m = re.search(r'(?:C_)?(202\d{5,11})', url)
        if m:
            num = m.group(1)
            if len(num) >= 14:
                try:
                    dt = datetime.strptime(num[:14], "%Y%m%d%H%M%S")
                    return dt.strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    pass
            if len(num) >= 8:
                try:
                    dt = datetime.strptime(num[:8], "%Y%m%d")
                    return dt.strftime("%Y-%m-%d 12:00:00")
                except Exception:
                    pass

        # 3. Match DDMMYY suffix (e.g. _290826.pdf -> 29/08/2026)
        m2 = re.search(r'_(\d{2})(\d{2})(2[4-7])\.pdf', url)
        if m2:
            try:
                d, mth, yr = m2.group(1), m2.group(2), "20" + m2.group(3)
                dt = datetime.strptime(f"{yr}-{mth}-{d}", "%Y-%m-%d")
                return dt.strftime("%Y-%m-%d 12:00:00")
            except Exception:
                pass

        # 4. Match WordPress /wp-content/uploads/YYYY/MM/ path
        m_wp = re.search(r'/wp-content/uploads/(202\d)/(0[1-9]|1[0-2])/', url)
        if m_wp:
            yr, mth = int(m_wp.group(1)), int(m_wp.group(2))
            now = datetime.now()
            if yr == now.year and mth == now.month:
                return now.strftime("%Y-%m-%d %H:%M:%S")
            return f"{yr}-{mth:02d}-15 12:00:00"

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

class UniversityScraper:
    def __init__(self, base_url: str = UNIVERSITY_WEBSITE):
        self.base_url = base_url.rstrip("/")
        self.notices_url = f"{self.base_url}/en/news?Newslistslug=en-notices&cd=MwAzADcA"
        self.exams_url = f"{self.base_url}/en/news?Newslistslug=en-examination-schedule&cd=OAA1AA%3D%3D"

    def _parse_table_notices(self, url: str, source_label: str) -> List[Dict[str, Any]]:
        """Parse structured notice table on university news pages."""
        html = fetch_url_content(url)
        if not html:
            logger.warning(f"Could not fetch {url}")
            return []

        soup = BeautifulSoup(html, "html.parser")
        items = []

        for tr in soup.find_all("tr"):
            a = tr.find("a", href=True)
            if not a:
                continue

            href = a["href"].strip()
            if not href.lower().endswith(".pdf"):
                continue

            title = " ".join(a.get_text().split()).strip()
            if not title or len(title) < 5:
                continue

            pdf_url = urljoin(f"{self.base_url}/en/", href)

            # Accurate upload date from table or file timestamp
            raw_date = None
            cols = tr.find_all(["td", "th"])
            if len(cols) >= 3:
                raw_date = cols[2].get_text().strip()

            date_str = extract_file_upload_date(pdf_url, table_raw_date=raw_date)
            ann_id = compute_announcement_id(title, pdf_url, pdf_url)

            items.append({
                "id": ann_id,
                "title": title,
                "page_url": pdf_url,
                "pdf_url": pdf_url,
                "attachments": [pdf_url],
                "excerpt": title,
                "source": source_label,
                "date_found": date_str
            })

        logger.info(f"Extracted {len(items)} items from {source_label}")
        return items

    def scrape_homepage_highlights(self) -> List[Dict[str, Any]]:
        """Scrape highlight PDF circulars directly linked from homepage."""
        html = fetch_url_content(self.base_url)
        if not html:
            return []

        soup = BeautifulSoup(html, "html.parser")
        items = []

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href.lower().endswith(".pdf"):
                continue

            title = " ".join(a.get_text().split()).strip()
            if not title or len(title) < 15:
                continue

            # Skip common generic documents
            if any(skip in title.lower() for skip in ["nirf", "logo", "report", "anti-ragging"]):
                continue

            full_pdf = urljoin(self.base_url, href)
            ann_id = compute_announcement_id(title, full_pdf, full_pdf)
            date_str = extract_file_upload_date(full_pdf)

            items.append({
                "id": ann_id,
                "title": title,
                "page_url": full_pdf,
                "pdf_url": full_pdf,
                "attachments": [full_pdf],
                "excerpt": title,
                "source": "Homepage Alert",
                "date_found": date_str
            })

        return items

    def _extract_sau_detail_media(self, page_url: str) -> Dict[str, Any]:
        """Fetch a SAU detail page and extract any attached PDFs, embedded iframe PDFs, poster images, and excerpt."""
        result = {"pdfs": [], "images": [], "excerpt": ""}
        page_html = fetch_url_content(page_url, timeout=15)
        if not page_html:
            return result
        soup = BeautifulSoup(page_html, "html.parser")
        main = soup.find("main") or soup.find("article") or soup.find("div", class_=re.compile(r"entry-content|post-content|content", re.I)) or soup

        # 1. Direct PDF/upload links in <a>
        for a in main.find_all("a", href=True):
            href = a["href"].strip()
            if not href:
                continue
            low = href.lower()
            full = urljoin(page_url, href)
            if low.endswith(".pdf") or ".pdf?" in low:
                if full not in result["pdfs"]:
                    result["pdfs"].append(full)
            elif "wp-content/uploads" in low and any(low.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                clean_full = re.sub(r'-\d+x\d+(\.[a-zA-Z]+)$', r'\1', full)
                if clean_full not in result["images"]:
                    result["images"].append(clean_full)

        # 2. Embedded PDFs inside <iframe>, <embed>, <object>
        for tag in main.find_all(["iframe", "embed", "object"]):
            src = (tag.get("src") or tag.get("data") or "").strip()
            if src and (".pdf" in src.lower() or "wp-content/uploads" in src.lower()):
                full = urljoin(page_url, src)
                if ".pdf" in full.lower() and full not in result["pdfs"]:
                    result["pdfs"].append(full)

        # 3. Poster images inside <img>
        for img in main.find_all("img"):
            src = (img.get("src") or "").strip()
            if src and "wp-content/uploads" in src.lower():
                if any(skip in src.lower() for skip in ("logo", "icon", "avatar", "banner", "header", "footer")):
                    continue
                full = urljoin(page_url, src)
                clean_full = re.sub(r'-\d+x\d+(\.[a-zA-Z]+)$', r'\1', full)
                if clean_full not in result["images"]:
                    result["images"].append(clean_full)

        # 4. Short excerpt
        p_texts = [" ".join(p.get_text().split()).strip() for p in main.find_all("p")]
        p_texts = [t for t in p_texts if len(t) > 25]
        if p_texts:
            result["excerpt"] = p_texts[0][:300]

        return result

    def _scrape_sau_announcements_page(self, seen_keys: set) -> List[Dict[str, Any]]:
        """Scrape https://sau.int/announcements/ with exact publish dates and attachments."""
        url = f"{self.base_url}/announcements/"
        html = fetch_url_content(url)
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        items = []

        for box in soup.select("div.FacltyBox")[:15]:
            page_link = box.find("a", href=lambda h: h and "/announcement/" in h)
            title_div = box.find("div", class_="event_title")
            if not page_link and not title_div:
                continue

            full_page_url = urljoin(self.base_url, page_link["href"].strip()) if page_link else url
            media_link = title_div.find("a", href=True) if title_div else None

            # Extract clean title
            title = ""
            if media_link:
                title = " ".join(media_link.get_text().split()).strip()
            elif title_div:
                b_tag = title_div.find("b")
                title = " ".join((b_tag or title_div).get_text().split()).strip()
            if not title or len(title) < 6:
                continue
            title = re.sub(r'\s*Published on.*$', '', title, flags=re.I).strip()

            norm_key = "".join(title.lower().split())[:80]
            if norm_key in seen_keys:
                continue

            # Extract exact publish date from card text ('Published on 27 Nov 2026')
            box_text = " ".join(box.get_text().split())
            pub_match = re.search(r'Published\s+on\s+([0-9]{1,2}\s+[A-Za-z]+\s+202\d)', box_text, re.I)
            raw_date = pub_match.group(1) if pub_match else None
            if not raw_date:
                mon_el = box.find("div", class_="event_month")
                day_el = box.find("div", class_="event_day")
                if mon_el and day_el:
                    raw_date = f"{day_el.get_text(strip=True)} {mon_el.get_text(strip=True)} {datetime.now().year}"

            pdfs = []
            images = []
            if media_link and media_link.get("href"):
                mhref = urljoin(self.base_url, media_link["href"].strip())
                mlow = mhref.lower()
                if mlow.endswith(".pdf") or ".pdf?" in mlow:
                    pdfs.append(mhref)
                elif any(mlow.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                    images.append(mhref)

            # Fetch detail page only if no media found directly in card
            excerpt = title
            if not pdfs and not images and full_page_url != url:
                detail = self._extract_sau_detail_media(full_page_url)
                pdfs.extend(detail["pdfs"])
                images.extend(detail["images"])
                if detail["excerpt"]:
                    excerpt = detail["excerpt"]

            primary_pdf = pdfs[0] if pdfs else None
            attachments = pdfs + [img for img in images if img not in pdfs]
            date_str = extract_file_upload_date(primary_pdf or (images[0] if images else full_page_url), raw_date)

            ann_id = compute_announcement_id(title, full_page_url, primary_pdf or full_page_url)
            seen_keys.add(norm_key)
            seen_keys.add(full_page_url)
            if primary_pdf:
                seen_keys.add(primary_pdf)

            items.append({
                "id": ann_id,
                "title": title,
                "page_url": full_page_url,
                "pdf_url": primary_pdf,
                "attachments": attachments,
                "excerpt": excerpt,
                "source": "SAU Announcements",
                "date_found": date_str
            })

        return items

    def _scrape_sau_student_notices_page(self, seen_keys: set) -> List[Dict[str, Any]]:
        """Scrape https://sau.int/notices/ (Student Notices) including embedded iframe PDFs."""
        url = f"{self.base_url}/notices/"
        html = fetch_url_content(url)
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        items = []

        # Scrape top 10 most recent student notices
        for box in soup.select("div.FacltyBox")[:10]:
            link = box.find("a", href=lambda h: h and "/student_notices/" in h)
            if not link:
                continue
            full_page_url = urljoin(self.base_url, link["href"].strip())
            title_el = box.find("div", class_="event_title")
            title = " ".join((title_el or link).get_text().split()).strip()
            if not title or len(title) < 6:
                continue

            norm_key = "".join(title.lower().split())[:80]
            if norm_key in seen_keys or full_page_url in seen_keys:
                continue

            # Date is in event_month ('19 Nov') + event_day ('2026')
            mon_el = box.find("div", class_="event_month")
            day_el = box.find("div", class_="event_day")
            raw_date = f"{mon_el.get_text(strip=True)} {day_el.get_text(strip=True)}" if (mon_el and day_el) else None

            # Fetch detail page to extract embedded iframe/link PDF
            detail = self._extract_sau_detail_media(full_page_url)
            pdfs = detail["pdfs"]
            images = detail["images"]
            primary_pdf = pdfs[0] if pdfs else None
            attachments = pdfs + [img for img in images if img not in pdfs]
            date_str = extract_file_upload_date(primary_pdf or full_page_url, raw_date)

            ann_id = compute_announcement_id(title, full_page_url, primary_pdf or full_page_url)
            seen_keys.add(norm_key)
            seen_keys.add(full_page_url)
            if primary_pdf:
                seen_keys.add(primary_pdf)

            items.append({
                "id": ann_id,
                "title": title,
                "page_url": full_page_url,
                "pdf_url": primary_pdf,
                "attachments": attachments,
                "excerpt": detail["excerpt"] or title,
                "source": "SAU Student Notices",
                "date_found": date_str
            })

        return items

    def _scrape_sau_events_page(self, seen_keys: set) -> List[Dict[str, Any]]:
        """Scrape https://sau.int/events/ for latest university events and flyers."""
        url = f"{self.base_url}/events/"
        html = fetch_url_content(url)
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        items = []
        now_dt = datetime.now()

        for box in soup.select("div.event.clearfix")[:10]:
            title_div = box.find("div", class_="event_title")
            if not title_div:
                continue
            link = title_div.find("a", href=True)
            if not link:
                continue
            href = link["href"].strip()
            if not href or href.rstrip("/") in (f"{self.base_url}/events", "/events"):
                continue

            title = " ".join(link.get_text().split()).strip()
            if not title or len(title) < 6:
                continue

            full_url = urljoin(self.base_url, href)
            norm_key = "".join(title.lower().split())[:80]
            if norm_key in seen_keys or full_url in seen_keys:
                continue

            # Extract event date label (e.g. 'From 20/12/2026 till 08/01/2027')
            box_text = " ".join(box.get_text().split())
            ev_date_match = re.search(r'From\s+(\d{2}/\d{2}/\d{4})(?:\s+till\s+(\d{2}/\d{2}/\d{4}))?', box_text, re.I)
            event_date_note = f"Event Schedule: {ev_date_match.group(0)}" if ev_date_match else ""

            pdfs = []
            images = []
            excerpt = event_date_note or title

            low_url = full_url.lower()
            if low_url.endswith(".pdf"):
                pdfs.append(full_url)
            elif any(low_url.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                images.append(full_url)
            elif "/event/" in full_url and "sau.int" in full_url:
                detail = self._extract_sau_detail_media(full_url)
                pdfs.extend(detail["pdfs"])
                images.extend(detail["images"])
                if detail["excerpt"]:
                    excerpt = f"{event_date_note}. {detail['excerpt']}" if event_date_note else detail["excerpt"]

            primary_pdf = pdfs[0] if pdfs else None
            attachments = pdfs + [img for img in images if img not in pdfs]

            # Determine upload/publish date (never use a future event date as upload date so today's notices stay on top)
            media_for_date = primary_pdf or (images[0] if images else "")
            date_str = None
            if media_for_date and ("wp-content/uploads" in media_for_date or re.search(r'202\d-\d{2}-\d{2}', media_for_date)):
                date_str = extract_file_upload_date(media_for_date)
            elif ev_date_match:
                parsed = parse_human_date(ev_date_match.group(1))
                if parsed:
                    dt_parsed = datetime.strptime(parsed, "%Y-%m-%d %H:%M:%S")
                    if dt_parsed <= now_dt:
                        date_str = parsed
            if not date_str:
                date_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

            ann_id = compute_announcement_id(title, full_url, primary_pdf or full_url)
            seen_keys.add(norm_key)
            seen_keys.add(full_url)

            items.append({
                "id": ann_id,
                "title": title,
                "page_url": full_url,
                "pdf_url": primary_pdf,
                "attachments": attachments,
                "excerpt": excerpt,
                "source": "SAU Events",
                "date_found": date_str
            })

        return items

    def scrape_sau_announcements(self) -> List[Dict[str, Any]]:
        """Scrape latest announcements, student notices, events, and homepage updates from South Asian University (sau.int)."""
        all_items: List[Dict[str, Any]] = []
        seen_keys: set = set()

        # 1. Official Announcements (/announcements/) — has exact publish dates & direct PDFs/posters
        all_items.extend(self._scrape_sau_announcements_page(seen_keys))

        # 2. Official Student Notices (/notices/) — has exact dates & embedded iframe PDFs
        all_items.extend(self._scrape_sau_student_notices_page(seen_keys))

        # 3. Official Events (/events/) — latest conferences, workshops & flyers
        all_items.extend(self._scrape_sau_events_page(seen_keys))

        # 4. Homepage fallback — catch any brand-new homepage-only slider link not yet listed above
        html = fetch_url_content(self.base_url)
        if html:
            soup = BeautifulSoup(html, "html.parser")
            skip_paths = {
                f"{self.base_url}/notices", f"{self.base_url}/notices/",
                f"{self.base_url}/student-life/notices", f"{self.base_url}/student-life/notices/",
                f"{self.base_url}/announcements", f"{self.base_url}/announcements/",
                f"{self.base_url}/events", f"{self.base_url}/events/",
            }
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                title = " ".join(a.get_text().split()).strip()
                if not title or len(title) < 12:
                    continue
                full_url = urljoin(self.base_url, href)
                if full_url in skip_paths or full_url in seen_keys:
                    continue

                norm_key = "".join(title.lower().split())[:80]
                if norm_key in seen_keys:
                    continue

                if "/announcement/" in href or "/student_notices/" in href:
                    detail = self._extract_sau_detail_media(full_url)
                    pdfs = detail["pdfs"]
                    images = detail["images"]
                    primary_pdf = pdfs[0] if pdfs else None
                    attachments = pdfs + [img for img in images if img not in pdfs]
                    date_str = extract_file_upload_date(primary_pdf or (images[0] if images else full_url))
                    ann_id = compute_announcement_id(title, full_url, primary_pdf or full_url)
                    seen_keys.add(norm_key)
                    seen_keys.add(full_url)
                    all_items.append({
                        "id": ann_id,
                        "title": title,
                        "page_url": full_url,
                        "pdf_url": primary_pdf,
                        "attachments": attachments,
                        "excerpt": detail["excerpt"] or title,
                        "source": "Homepage Announcement Slider",
                        "date_found": date_str
                    })
                elif href.lower().endswith(".pdf") and "wp-content/uploads" in href.lower():
                    date_str = extract_file_upload_date(full_url)
                    ann_id = compute_announcement_id(title, full_url, full_url)
                    seen_keys.add(norm_key)
                    seen_keys.add(full_url)
                    all_items.append({
                        "id": ann_id,
                        "title": title,
                        "page_url": full_url,
                        "pdf_url": full_url,
                        "attachments": [full_url],
                        "excerpt": title,
                        "source": "Homepage Announcement Slider",
                        "date_found": date_str
                    })

        all_items.sort(key=lambda x: x.get("date_found", ""), reverse=True)
        logger.info(f"Total {len(all_items)} unique updates scraped across SAU Announcements, Student Notices, Events & Homepage.")
        return all_items

    def scrape_all_latest(self) -> List[Dict[str, Any]]:
        """Fetch all latest announcements across Notices, Exams, and Homepage."""
        if "sau.int" in self.base_url.lower() or "sau" in UNIVERSITY_SHORT_NAME.lower():
            return self.scrape_sau_announcements()
        all_items = []
        seen_ids = set()

        # 1. Notices & Circulars
        for item in self._parse_table_notices(self.notices_url, "Notices & Circulars"):
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                all_items.append(item)

        # 2. Examination Notices
        for item in self._parse_table_notices(self.exams_url, "Exam Notices"):
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                all_items.append(item)

        # 3. Homepage Highlights
        for item in self.scrape_homepage_highlights():
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                all_items.append(item)

        # Sort all items descending by upload date (newest uploaded first)
        all_items.sort(key=lambda x: x.get("date_found", ""), reverse=True)

        logger.info(f"Total {len(all_items)} fresh announcements scraped for South Asian University (sorted by upload date).")
        return all_items

# Alias for backward compatibility
SAUScraper = UniversityScraper
