import os
import logging
from pathlib import Path
from typing import List, Optional, Tuple
import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont, ImageOps

from config import (
    DOWNLOADS_DIR, OUTPUT_DIR, MAX_CAROUSEL_PAGES,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE, UNIVERSITY_CITY
)
from scraper import download_binary_file

logger = logging.getLogger("automation.pdf_processor")

INSTA_WIDTH = 1080
INSTA_HEIGHT = 1350  # 4:5 portrait ratio

# Brand Colors (Navy & Gold Accent)
BRAND_PRIMARY = (0, 51, 102)     # #003366
BRAND_ACCENT = (224, 169, 41)    # #E0A929
BG_WHITE = (255, 255, 255)
TEXT_DARK = (30, 30, 30)
BORDER_GRAY = (220, 224, 230)

def format_document_page_for_instagram(
    raw_img: Image.Image,
    target_size: Tuple[int, int] = (INSTA_WIDTH, INSTA_HEIGHT),
    page_num: Optional[int] = None,
    total_pages: Optional[int] = None
) -> Image.Image:
    """
    Center and scale a document page into Instagram 4:5 (1080x1350) canvas
    with clean borders and optional carousel page badge.
    """
    target_w, target_h = target_size
    img = raw_img.convert("RGB")

    # Leave 40px horizontal margin, 60px vertical margin
    avail_w = target_w - 60
    avail_h = target_h - 90

    ratio = min(avail_w / img.width, avail_h / img.height)
    new_w = max(1, int(img.width * ratio))
    new_h = max(1, int(img.height * ratio))
    resized_page = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    # Base canvas
    canvas = Image.new("RGB", (target_w, target_h), (248, 249, 250))

    # Add subtle border to document page
    bordered = ImageOps.expand(resized_page, border=2, fill=BORDER_GRAY)

    x_offset = (target_w - bordered.width) // 2
    y_offset = (target_h - bordered.height) // 2
    canvas.paste(bordered, (x_offset, y_offset))

    draw = ImageDraw.Draw(canvas)

    # Top brand bar
    draw.rectangle([0, 0, target_w, 8], fill=BRAND_PRIMARY)

    # Carousel Page indicator pill
    if page_num and total_pages and total_pages > 1:
        badge_text = f"{page_num}/{total_pages}"
        bx, by = target_w - 110, 20
        bw, bh = 85, 34
        draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=12, fill=BRAND_PRIMARY)
        draw.text((bx + 20, by + 9), badge_text, fill=(255, 255, 255))

    return canvas

def convert_pdf_to_instagram_images(
    pdf_path: Path,
    output_folder: Path,
    max_pages: int = MAX_CAROUSEL_PAGES,
    dpi: int = 160
) -> List[Path]:
    """
    Convert pages of a PDF into high-res 1080x1350 Instagram carousel images.
    """
    output_folder.mkdir(parents=True, exist_ok=True)
    generated_images = []

    try:
        doc = fitz.open(pdf_path)
        total_pages = min(len(doc), max_pages)

        for i in range(total_pages):
            page = doc[i]
            pix = page.get_pixmap(dpi=dpi)
            
            # Convert PyMuPDF pixmap to Pillow Image
            pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

            insta_img = format_document_page_for_instagram(
                pil_img,
                target_size=(INSTA_WIDTH, INSTA_HEIGHT),
                page_num=i + 1,
                total_pages=total_pages
            )

            out_file = output_folder / f"page_{i + 1:02d}.jpg"
            insta_img.save(out_file, "JPEG", quality=95, optimize=True)
            generated_images.append(out_file)

        doc.close()
        logger.info(f"Converted {len(generated_images)} pages from {pdf_path.name}")
    except Exception as e:
        logger.error(f"Error converting PDF {pdf_path} to images: {e}")

    return generated_images

def format_single_image_for_instagram(
    input_image_path: Path,
    output_image_path: Path
) -> Optional[Path]:
    """Pad/scale an arbitrary image to Instagram standard 1080x1350."""
    try:
        raw_img = Image.open(input_image_path)
        insta_img = format_document_page_for_instagram(raw_img)
        output_image_path.parent.mkdir(parents=True, exist_ok=True)
        insta_img.save(output_image_path, "JPEG", quality=95)
        return output_image_path
    except Exception as e:
        logger.error(f"Error formatting single image {input_image_path}: {e}")
        return None

def generate_text_announcement_card(
    title: str,
    output_path: Path,
    excerpt: Optional[str] = None,
    date_str: Optional[str] = None
) -> Path:
    """
    Generate an official SAU graphic flyer when an announcement has no PDF or image.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGB", (INSTA_WIDTH, INSTA_HEIGHT), (250, 252, 255))
    draw = ImageDraw.Draw(canvas)

    # Header Banner
    draw.rectangle([0, 0, INSTA_WIDTH, 220], fill=BRAND_PRIMARY)
    draw.rectangle([0, 220, INSTA_WIDTH, 230], fill=BRAND_ACCENT)

    # University Name
    uni_heading = UNIVERSITY_NAME.upper()
    draw.text((70, 70), uni_heading, fill=(255, 255, 255))
    tagline_txt = f"Official Notification • {UNIVERSITY_CITY}" if UNIVERSITY_CITY else "Official Notification"
    draw.text((70, 120), tagline_txt, fill=(200, 220, 255))

    # Badge Pill: OFFICIAL ANNOUNCEMENT
    draw.rounded_rectangle([70, 280, 420, 330], radius=12, fill=BRAND_ACCENT)
    draw.text((95, 295), "OFFICIAL ANNOUNCEMENT", fill=(20, 20, 20))

    if date_str:
        draw.text((INSTA_WIDTH - 280, 300), date_str, fill=(120, 130, 140))

    # Title Box (Word wrap)
    words = title.split()
    lines = []
    current_line = []
    for word in words:
        current_line.append(word)
        if len(" ".join(current_line)) > 36:
            lines.append(" ".join(current_line[:-1]))
            current_line = [word]
    if current_line:
        lines.append(" ".join(current_line))

    y_pos = 400
    for line in lines[:8]:
        draw.text((70, y_pos), line, fill=TEXT_DARK)
        y_pos += 50

    # Excerpt if available
    if excerpt:
        y_pos += 40
        draw.line([70, y_pos, INSTA_WIDTH - 70, y_pos], fill=BORDER_GRAY, width=2)
        y_pos += 40
        ex_words = excerpt.split()
        ex_lines = []
        cur = []
        for w in ex_words:
            cur.append(w)
            if len(" ".join(cur)) > 50:
                ex_lines.append(" ".join(cur[:-1]))
                cur = [w]
        if cur:
            ex_lines.append(" ".join(cur))

        for eline in ex_lines[:7]:
            draw.text((70, y_pos), eline, fill=(90, 95, 105))
            y_pos += 35

    # Footer
    draw.rectangle([0, INSTA_HEIGHT - 120, INSTA_WIDTH, INSTA_HEIGHT], fill=BRAND_PRIMARY)
    draw.text((70, INSTA_HEIGHT - 75), f"Visit {UNIVERSITY_WEBSITE} for full details and downloads", fill=(255, 255, 255))

    canvas.save(output_path, "JPEG", quality=95)
    return output_path

def process_announcement_media(announcement: dict) -> Tuple[List[Path], Optional[Path]]:
    """
    Downloads media and prepares Instagram-ready image files.
    Returns:
        (image_paths_for_instagram, local_pdf_path_if_any)
    """
    ann_id = announcement["id"]
    pdf_url = announcement.get("pdf_url")
    title = announcement["title"]
    excerpt = announcement.get("excerpt")

    target_notice_dir = OUTPUT_DIR / ann_id
    target_notice_dir.mkdir(parents=True, exist_ok=True)

    local_pdf_path = None
    images_for_instagram = []

    # 0. If formatted slides already exist in output folder, reuse them directly
    existing_slides = sorted(list(target_notice_dir.glob("page_*.jpg")))
    if existing_slides:
        dl_pdf = DOWNLOADS_DIR / f"{ann_id}.pdf"
        if dl_pdf.exists():
            local_pdf_path = dl_pdf
        return (existing_slides, local_pdf_path)

    # 1. If PDF is available, download and convert to images
    if pdf_url:
        dl_path = DOWNLOADS_DIR / f"{ann_id}.pdf"
        logger.info(f"Downloading PDF: {pdf_url}")
        success = download_binary_file(pdf_url, str(dl_path))
        if success and dl_path.exists():
            local_pdf_path = dl_path
            converted = convert_pdf_to_instagram_images(dl_path, target_notice_dir)
            if converted:
                images_for_instagram.extend(converted)

    # 2. If no PDF or conversion yielded nothing, check attachments for images
    if not images_for_instagram:
        idx = 1
        for att in announcement.get("attachments", []):
            if any(att.lower().endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".webp"]):
                ext = Path(att).suffix or ".jpg"
                dl_img = DOWNLOADS_DIR / f"{ann_id}_img_{idx}{ext}"
                if download_binary_file(att, str(dl_img)):
                    out_img = target_notice_dir / f"page_{idx:02d}.jpg"
                    formatted = format_single_image_for_instagram(dl_img, out_img)
                    if formatted:
                        images_for_instagram.append(formatted)
                        idx += 1
                        if idx > MAX_CAROUSEL_PAGES:
                            break

    # 3. If still no images (text only), generate a branded flyer
    if not images_for_instagram:
        logger.info(f"No media found for '{title}', creating branded flyer card.")
        card_path = target_notice_dir / "announcement_card.jpg"
        generated = generate_text_announcement_card(title, card_path, excerpt=excerpt)
        images_for_instagram.append(generated)

    return images_for_instagram, local_pdf_path
