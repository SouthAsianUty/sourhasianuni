import os
import re
import logging
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup

from config import (
    BASE_DIR, OUTPUT_DIR, DOWNLOADS_DIR,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE, UNIVERSITY_CITY,
    INSTAGRAM_HASHTAGS
)
from storage import Storage, compute_announcement_id
from scraper import fetch_url_content, download_binary_file
from pdf_processor import (
    convert_pdf_to_instagram_images,
    format_single_image_for_instagram,
    generate_text_announcement_card
)

logger = logging.getLogger("sau_automation.link_importer")

MONTH_MAP = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4, 'may': 5, 'june': 6,
    'july': 7, 'august': 8, 'september': 9, 'october': 10, 'november': 11, 'december': 12
}

def parse_date_from_text(text: str) -> Optional[datetime]:
    """Parse dates like 'August 18, 2026', 'December 14-15, 2026', '28 October 2026'."""
    # Pattern 1: Month DD(-DD)?, YYYY
    m = re.search(
        r'(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*-\s*\d{1,2})?,?\s+(\d{4})',
        text, re.I
    )
    if m:
        mon = MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        yr = int(m.group(3))
        return datetime(yr, min(12, max(1, mon)), min(28, max(1, day)), 10, 0, 0)

    # Pattern 2: DD Month YYYY
    m2 = re.search(
        r'(\d{1,2})(?:st|nd|rd|th)?\s+(january|february|march|april|may|june|july|august|september|october|november|december),?\s+(\d{4})',
        text, re.I
    )
    if m2:
        day = int(m2.group(1))
        mon = MONTH_MAP[m2.group(2).lower()]
        yr = int(m2.group(3))
        return datetime(yr, min(12, max(1, mon)), min(28, max(1, day)), 10, 0, 0)

    # Pattern 3: YYYY-MM-DD or YYYY/MM/DD
    m3 = re.search(r'(202\d)[-/](0[1-9]|1[0-2])[-/]([0-3]\d)', text)
    if m3:
        return datetime(int(m3.group(1)), int(m3.group(2)), int(m3.group(3)), 10, 0, 0)

    return None

class UniversalLinkImporter:
    def __init__(self, storage: Optional[Storage] = None):
        self.storage = storage or Storage()

    def import_any_link(self, url: str, custom_title: Optional[str] = None) -> Dict[str, Any]:
        """
        Universal entry point to convert ANY link (PDF, Event page, Instagram post, or Notice)
        into a ready-to-post announcement with 1080x1350 slides and clean caption.
        """
        url = url.strip()
        if not url:
            raise ValueError("URL cannot be empty")

        # 1. Instagram post/reel link
        if "instagram.com" in url:
            from instagram_source_monitor import InstagramSourceMonitor
            ig_mon = InstagramSourceMonitor(self.storage)
            res = ig_mon.import_post_to_dashboard(url)
            if not res:
                raise RuntimeError("Could not extract slides or media from Instagram link")
            return {
                "success": True,
                "type": "instagram",
                "notice": res,
                "message": "Instagram post imported with slides and caption!"
            }

        # 2. SAU Events index link
        if url.rstrip("/") in ("https://sau.int/events", "http://sau.int/events"):
            imported_events = self.scrape_and_import_sau_events()
            return {
                "success": True,
                "type": "events_list",
                "count": len(imported_events),
                "events": imported_events,
                "message": f"Successfully imported {len(imported_events)} date-wise events from SAU!"
            }

        # 3. Direct PDF link
        if url.lower().endswith(".pdf") or ".pdf?" in url.lower():
            return self.import_pdf_link(url, custom_title)

        # 4. Standard Webpage / Event page / Notice page
        return self.import_webpage_link(url, custom_title)

    def import_pdf_link(self, pdf_url: str, custom_title: Optional[str] = None) -> Dict[str, Any]:
        """Download PDF, convert pages to 1080x1350 carousel slides, and save to DB."""
        # Derive title from filename if not provided
        if not custom_title:
            clean_path = urlparse(pdf_url).path
            fname = Path(clean_path).stem
            # Clean up filename dashes/underscores
            title = re.sub(r'[-_]+', ' ', fname).strip()
            # Capitalize words
            title = title.title()
        else:
            title = custom_title.strip()

        ann_id = compute_announcement_id(title, pdf_url, pdf_url)
        out_dir = OUTPUT_DIR / ann_id
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = DOWNLOADS_DIR / f"{ann_id}.pdf"

        logger.info(f"Downloading PDF from {pdf_url}...")
        ok = download_binary_file(pdf_url, str(pdf_path))
        if not ok or not pdf_path.exists():
            raise RuntimeError(f"Failed to download PDF from {pdf_url}")

        slides = convert_pdf_to_instagram_images(pdf_path, out_dir, max_pages=10)
        if not slides:
            raise RuntimeError(f"Could not convert PDF to image slides: {pdf_url}")

        # Date parsing from URL / filename
        dt = parse_date_from_text(pdf_url) or datetime.now()
        date_str = dt.strftime("%Y-%m-%d %H:%M:%S")

        # Format Caption
        caption_lines = [
            f"📄 {title}",
            "",
            f"🏛️ {UNIVERSITY_NAME} ({UNIVERSITY_SHORT_NAME}), {UNIVERSITY_CITY}",
            f"📅 Official Notification / Document",
            "",
            "👉 Swipe left to read the full official circular document.",
            "",
            f"🌐 Read more & download official PDF at: {pdf_url}",
            "",
            "#Southasianuni #SAU #SouthAsianUniversity #OfficialNotice #AcademicUpdate #Circular"
        ]
        caption = "\n".join(caption_lines)

        ann_data = {
            "id": ann_id,
            "title": title,
            "page_url": pdf_url,
            "pdf_url": pdf_url,
            "attachments": [str(s) for s in slides],
            "source": "Direct PDF Import",
            "date_found": date_str,
            "posted_instagram": False,
            "notified": False,
            "caption": caption
        }

        self.storage.save_announcement(ann_data)
        logger.info(f"🎉 Imported PDF '{title}' with {len(slides)} slides into database!")

        ann_data["slides"] = [f"/slides/{ann_id}/{s.name}" for s in slides]
        ann_data["slide_count"] = len(slides)
        return {
            "success": True,
            "type": "pdf",
            "notice": ann_data,
            "message": f"PDF successfully converted into {len(slides)} carousel slides!"
        }

    def import_webpage_link(self, url: str, custom_title: Optional[str] = None) -> Dict[str, Any]:
        """Fetch web page, extract content/images/PDF, format slides, and create post."""
        logger.info(f"Fetching webpage: {url}...")
        html = fetch_url_content(url)
        if not html:
            raise RuntimeError(f"Could not fetch content from {url}")

        soup = BeautifulSoup(html, "html.parser")

        # 1. Title
        title = custom_title
        if not title:
            h1 = soup.find(["h1", "h2"])
            if h1 and len(h1.get_text(strip=True)) > 5:
                title = h1.get_text(strip=True)
            elif soup.title:
                raw_title = soup.title.get_text(strip=True)
                title = re.sub(r'\s*[-–|]\s*South Asian University.*$', '', raw_title, flags=re.I).strip()
            else:
                title = "South Asian University Update"

        # 2. Date
        page_text = soup.get_text(" ", strip=True)
        dt = parse_date_from_text(page_text) or datetime.now()
        date_str = dt.strftime("%Y-%m-%d %H:%M:%S")
        date_display = dt.strftime("%d %B %Y")

        # 3. Find attached images or PDFs
        attached_pdf = None
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href.lower().endswith(".pdf"):
                attached_pdf = urljoin(url, href)
                break

        # Images
        image_urls = []
        for img in soup.find_all("img"):
            src = img.get("src", "").strip()
            if src and not any(skip in src.lower() for skip in ["logo", "icon", "avatar", "svg"]):
                full_img = urljoin(url, src)
                # If WordPress thumbnail (e.g. -231x300.jpg), restore full resolution
                clean_full = re.sub(r'-\d+x\d+(\.[a-zA-Z]+)$', r'\1', full_img)
                if clean_full not in image_urls:
                    image_urls.append(clean_full)

        # Content Summary
        summary = ""
        main_content = soup.find(["div", "article"], class_=lambda c: c and any(k in str(c).lower() for k in ["content", "entry", "post", "event"]))
        if main_content:
            p_tags = [p.get_text(strip=True) for p in main_content.find_all("p") if len(p.get_text(strip=True)) > 20]
            if p_tags:
                summary = p_tags[0]
        if not summary:
            # First few sentences from text
            sentences = [s.strip() for s in page_text.split(".") if len(s.strip()) > 25]
            summary = sentences[0] if sentences else ""

        ann_id = compute_announcement_id(title, url, attached_pdf)
        out_dir = OUTPUT_DIR / ann_id
        out_dir.mkdir(parents=True, exist_ok=True)

        slides = []

        # If attached PDF, convert PDF pages
        if attached_pdf:
            pdf_path = DOWNLOADS_DIR / f"{ann_id}.pdf"
            if download_binary_file(attached_pdf, str(pdf_path)):
                slides = convert_pdf_to_instagram_images(pdf_path, out_dir, max_pages=8)

        # If no PDF slides but image posters exist, download and format
        if not slides and image_urls:
            for idx, img_u in enumerate(image_urls[:5]):
                ext = Path(urlparse(img_u).path).suffix or ".jpg"
                raw_img = DOWNLOADS_DIR / f"{ann_id}_img_{idx+1}{ext}"
                if download_binary_file(img_u, str(raw_img)):
                    slide_path = out_dir / f"page_{idx+1:02d}.jpg"
                    formatted = format_single_image_for_instagram(raw_img, slide_path)
                    if formatted:
                        slides.append(formatted)

        # If neither, create branded announcement graphic
        if not slides:
            card_path = out_dir / "page_01.jpg"
            generated = generate_text_announcement_card(title, card_path, excerpt=summary, date_str=date_display)
            slides.append(generated)

        # Generate Caption
        caption_lines = [
            f"🎓 {title}",
            "",
            f"📅 Date: {date_display}",
            f"🏛️ {UNIVERSITY_NAME} ({UNIVERSITY_SHORT_NAME}), {UNIVERSITY_CITY}",
            "",
            summary if summary else "",
            "",
            f"🔗 Full Details & Links: {url}",
            "",
            "#Southasianuni #SAU #SouthAsianUniversity #UniversityEvent #OfficialNotice #CampusUpdate"
        ]
        caption = "\n".join([line for line in caption_lines if line is not None])

        ann_data = {
            "id": ann_id,
            "title": title,
            "page_url": url,
            "pdf_url": attached_pdf,
            "attachments": [str(s) for s in slides],
            "source": "SAU Events / Web Link",
            "date_found": date_str,
            "posted_instagram": False,
            "notified": False,
            "caption": caption
        }

        self.storage.save_announcement(ann_data)
        logger.info(f"🎉 Imported webpage '{title}' with {len(slides)} slides into database!")

        ann_data["slides"] = [f"/slides/{ann_id}/{s.name}" for s in slides]
        ann_data["slide_count"] = len(slides)
        return {
            "success": True,
            "type": "webpage",
            "notice": ann_data,
            "message": f"Webpage successfully imported with {len(slides)} carousel slides!"
        }

    def scrape_and_import_sau_events(self) -> List[Dict[str, Any]]:
        """
        Scrape all events from https://sau.int/events/ and import each as a date-wise post.
        """
        base_url = "https://sau.int/events/"
        logger.info(f"Scraping all events from {base_url}...")
        html = fetch_url_content(base_url)
        if not html:
            logger.error("Could not fetch events page from sau.int")
            return []

        soup = BeautifulSoup(html, "html.parser")
        event_links = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            title = a.get_text(strip=True)
            if "/event/" in href and href != base_url and len(title) > 5:
                full_url = urljoin(base_url, href)
                if not any(e["url"] == full_url for e in event_links):
                    event_links.append({"title": title, "url": full_url})

        logger.info(f"Discovered {len(event_links)} event links on sau.int/events/")
        imported = []

        for item in event_links:
            try:
                res = self.import_webpage_link(item["url"], custom_title=item["title"])
                if res and res.get("notice"):
                    imported.append(res["notice"])
            except Exception as e:
                logger.error(f"Error importing event {item['url']}: {e}")

        logger.info(f"Finished importing {len(imported)} date-wise events!")
        return imported
