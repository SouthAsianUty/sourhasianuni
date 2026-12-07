import os
import re
import logging
import hashlib
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime

from config import BASE_DIR, OUTPUT_DIR, DOWNLOADS_DIR
from storage import Storage, compute_announcement_id

logger = logging.getLogger("sau_automation.instagram_monitor")

def clean_shortcode(input_str: str) -> str:
    """Extract 11-char shortcode from full URL or return clean code."""
    input_str = input_str.strip()
    m = re.search(r"/(?:p|reel)/([A-Za-z0-9_-]+)", input_str)
    if m:
        return m.group(1)
    # If raw code passed
    clean = re.sub(r"[^A-Za-z0-9_-]", "", input_str)
    return clean

def shortcode_to_timestamp(shortcode: str) -> Optional[datetime]:
    """Decode Instagram Snowflake ID to exact upload timestamp."""
    try:
        alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
        media_id = 0
        for char in shortcode:
            media_id = media_id * 64 + alphabet.index(char)
        ts_ms = (media_id >> 23)
        ts = (ts_ms + 1314220021000) / 1000.0
        return datetime.fromtimestamp(ts)
    except Exception:
        return None

class InstagramSourceMonitor:
    def __init__(self, storage: Optional[Storage] = None):
        self.storage = storage or Storage()

    def fetch_profile_recent_shortcodes(self, username: str, limit: int = 12) -> List[Dict[str, Any]]:
        """
        Extract recent post links and initial metadata from public Instagram profile
        using headless Chromium with Playwright.
        """
        username = username.strip().lstrip("@")
        if not username:
            return []

        from playwright.sync_api import sync_playwright

        profile_url = f"https://www.instagram.com/{username}/"
        logger.info(f"Scanning target Instagram account @{username} at {profile_url}...")

        shortcodes = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
                )
                page = browser.new_page(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
                page.goto(profile_url, timeout=25000, wait_until="domcontentloaded")
                page.wait_for_timeout(3500)

                post_links = page.query_selector_all("a[href*='/p/']")
                logger.info(f"Found {len(post_links)} post tiles on @{username}'s profile")

                seen = set()
                for link in post_links:
                    href = link.get_attribute("href") or ""
                    code = clean_shortcode(href)
                    if code and code not in seen:
                        seen.add(code)
                        img = link.query_selector("img")
                        alt_text = img.get_attribute("alt") if img else ""
                        shortcodes.append({
                            "shortcode": code,
                            "url": f"https://www.instagram.com/p/{code}/",
                            "alt_text": alt_text,
                            "source_account": username
                        })
                        if len(shortcodes) >= limit:
                            break

                browser.close()
        except Exception as e:
            logger.error(f"Error fetching shortcodes from @{username}: {e}")

        return shortcodes

    def extract_post_details(self, shortcode_or_url: str) -> Optional[Dict[str, Any]]:
        """
        Extract full caption, author, and all HD carousel slide image URLs
        via Instagram captioned embed (100% public, no login required).
        """
        code = clean_shortcode(shortcode_or_url)
        if not code:
            return None

        embed_url = f"https://www.instagram.com/p/{code}/embed/captioned/"
        logger.info(f"Extracting details from {embed_url}...")

        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
                )
                page = browser.new_page(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
                page.goto(embed_url, timeout=25000, wait_until="networkidle")

                # 1. Extract Full Exact Caption
                caption = ""
                caption_el = page.query_selector("div.Caption") or page.query_selector("div.CaptionComments")
                if caption_el:
                    caption = caption_el.inner_text().strip()

                # Clean author prefix if caption starts with username (e.g., 'southasianuniversity\n\nActual text...')
                lines = caption.split("\n")
                if lines and len(lines[0].split()) == 1:
                    clean_lines = lines[1:]
                    while clean_lines and not clean_lines[0].strip():
                        clean_lines.pop(0)
                    caption = "\n".join(clean_lines)

                # Strip embed UI footer lines if any
                cleaned_lines = []
                for ln in caption.split("\n"):
                    low = ln.strip().lower()
                    if low.startswith("view all ") and low.endswith(" comments"):
                        break
                    if low in ("add a comment...", "more"):
                        continue
                    cleaned_lines.append(ln)
                caption = "\n".join(cleaned_lines).strip()

                # 2. Extract ONLY Real Post Media Images (exclude HoverCardPhotos / Avatar / tiny thumbnails)
                # and step through ALL carousel slides via the Next chevron
                images: List[str] = []

                def collect_visible_post_images():
                    found = page.eval_on_selector_all(
                        "img",
                        """els => els
                            .filter(e => {
                                if (!e.src || !e.src.includes('cdninstagram')) return false;
                                if (e.closest('.HoverCardPhotos, .HoverCardProfile, .Avatar, .Footer')) return false;
                                if (e.src.includes('150x150') || e.src.includes('2885-19')) return false;
                                const w = e.naturalWidth || e.width || 0;
                                return w === 0 || w >= 300;
                            })
                            .map(e => e.src)
                        """
                    )
                    added = 0
                    for src in found:
                        if src not in images:
                            images.append(src)
                            added += 1
                    return added

                collect_visible_post_images()

                # Step through carousel slides if Next button exists
                stale_clicks = 0
                for _ in range(12):
                    next_btn = page.query_selector("a.coreSpriteRightChevron, button[aria-label='Next'], .RightChevron")
                    if not next_btn or not next_btn.is_visible():
                        break
                    try:
                        next_btn.click()
                        page.wait_for_timeout(450)
                        added = collect_visible_post_images()
                        if added == 0:
                            stale_clicks += 1
                            if stale_clicks >= 2:
                                break
                        else:
                            stale_clicks = 0
                    except Exception:
                        break

                browser.close()

                return {
                    "shortcode": code,
                    "url": f"https://www.instagram.com/p/{code}/",
                    "caption": caption,
                    "images": images
                }
        except Exception as e:
            logger.error(f"Error extracting post {code}: {e}")
            return None

    def import_post_to_dashboard(
        self,
        shortcode_or_url: str,
        source_account: str = "southasianuniversity",
        alt_summary: str = ""
    ) -> Optional[Dict[str, Any]]:
        """
        Download media slides for an Instagram post, generate 1080x1350 files,
        and save it into the database as a 'Pending Review' item.
        """
        details = self.extract_post_details(shortcode_or_url)
        if not details or not details.get("images"):
            logger.warning(f"Could not extract images for {shortcode_or_url}")
            return None

        code = details["shortcode"]
        caption = details["caption"]
        raw_images = details["images"]

        # 1. Generate unique announcement ID based on shortcode
        ann_id = f"ig_{code}"

        # 2. Prepare local directory for slides (clean stale slides if re-importing)
        target_dir = OUTPUT_DIR / ann_id
        target_dir.mkdir(parents=True, exist_ok=True)
        for old_slide in target_dir.glob("page_*.jpg"):
            try:
                old_slide.unlink()
            except Exception:
                pass

        # 3. Download high-res images and save as page_01.jpg, page_02.jpg...
        from PIL import Image

        local_slides = []
        for idx, img_url in enumerate(raw_images):
            raw_path = DOWNLOADS_DIR / f"{ann_id}_slide_{idx+1}.jpg"
            DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

            cmd = ["curl", "-s", "-L", "--max-time", "25", img_url, "-o", str(raw_path)]
            subprocess.run(cmd, check=False)

            if raw_path.exists() and raw_path.stat().st_size > 1000:
                # Format to standard 1080x1350 portrait carousel slide
                slide_out = target_dir / f"page_{idx+1:02d}.jpg"
                try:
                    with Image.open(raw_path) as im:
                        im = im.convert("RGB")
                        w, h = im.size
                        target_w, target_h = 1080, 1350
                        
                        # Resize with fit / margins
                        ratio = min(target_w / w, target_h / h)
                        new_w = int(w * ratio)
                        new_h = int(h * ratio)
                        resized = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
                        
                        canvas = Image.new("RGB", (target_w, target_h), (10, 15, 29))
                        offset_x = (target_w - new_w) // 2
                        offset_y = (target_h - new_h) // 2
                        canvas.paste(resized, (offset_x, offset_y))
                        canvas.save(slide_out, "JPEG", quality=95)
                        local_slides.append(slide_out)
                except Exception as img_err:
                    logger.warning(f"Error formatting image {raw_path}: {img_err}")
                    # fallback to direct copy
                    import shutil
                    shutil.copy(raw_path, slide_out)
                    local_slides.append(slide_out)

        if not local_slides:
            logger.error(f"No slides could be prepared for {code}")
            return None

        # 4. Generate title from caption
        title = ""
        if caption:
            first_line = caption.strip().split("\n")[0].strip()
            # Truncate clean title
            title = first_line[:140] if len(first_line) > 10 else caption[:140]
        if not title:
            title = alt_summary or f"Instagram Post by @{source_account}"

        # 5. Keep EXACT original caption (no duplicate title line) + add SAU tags if missing
        base_caption = (caption or title or "").strip()
        extra_tags = []
        for tag in ["#Southasianuni", "#SAU", "#SouthAsianUniversity"]:
            if tag.lower() not in base_caption.lower():
                extra_tags.append(tag)
        if extra_tags:
            default_caption = f"{base_caption}\n\n{' '.join(extra_tags)}"
        else:
            default_caption = base_caption

        upload_dt = shortcode_to_timestamp(code)
        date_str = upload_dt.strftime("%Y-%m-%d %H:%M:%S") if upload_dt else datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 6. Save to database
        ann_data = {
            "id": ann_id,
            "title": f"📸 [@{source_account}] {title}",
            "page_url": details["url"],
            "pdf_url": None,
            "attachments": [str(p) for p in local_slides],
            "source": f"Instagram: @{source_account}",
            "date_found": date_str,
            "posted_instagram": False,
            "notified": False,
            "caption": default_caption
        }

        self.storage.save_announcement(ann_data)
        logger.info(f"🎉 Successfully imported Instagram post {code} with {len(local_slides)} slides!")

        ann_data["slides"] = [f"/slides/{ann_id}/{s.name}" for s in local_slides]
        ann_data["default_caption"] = default_caption
        return ann_data

    def scan_target_account(self, username: str, limit: int = 8) -> List[Dict[str, Any]]:
        """
        Scan a target profile, compare with seen database items,
        and automatically import any fresh posts.
        """
        shortcodes = self.fetch_profile_recent_shortcodes(username, limit=limit)
        imported = []

        for item in shortcodes:
            code = item["shortcode"]
            ann_id = f"ig_{code}"

            # If already recorded in database, skip
            if self.storage.is_seen(ann_id):
                continue

            logger.info(f"New unseen Instagram post detected: {code}. Importing...")
            res = self.import_post_to_dashboard(
                shortcode_or_url=item["url"],
                source_account=username,
                alt_summary=item.get("alt_text", "")
            )
            if res:
                imported.append(res)

        logger.info(f"Scan complete: {len(imported)} new posts imported from @{username}")
        return imported
