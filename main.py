import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from config import (
    DRY_RUN, CHECK_INTERVAL_MINUTES, INSTAGRAM_ENABLED,
    TELEGRAM_ENABLED, DISCORD_ENABLED,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE
)
from storage import Storage
from scraper import UniversityScraper
from pdf_processor import process_announcement_media, convert_pdf_to_instagram_images
from instagram_publisher import InstagramPublisher
from notifier import dispatch_notification

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("automation.log", encoding="utf-8")
    ]
)
logger = logging.getLogger("automation.main")

def run_check(force_dry_run: bool = False):
    """
    Check for new announcements, process any PDFs/images,
    publish to Instagram, and dispatch notifications.
    """
    logger.info(f"================ Starting {UNIVERSITY_SHORT_NAME} Announcement Check ================")
    storage = Storage()
    scraper = UniversityScraper()
    publisher = InstagramPublisher()

    announcements = scraper.scrape_all_latest()
    if not announcements:
        logger.info(f"No announcements found on {UNIVERSITY_WEBSITE}.")
        return

    new_count = 0

    for ann in announcements:
        ann_id = ann["id"]
        title = ann["title"]

        # Check if already processed
        if storage.is_seen(ann_id) and storage.is_posted(ann_id) and storage.is_notified(ann_id):
            logger.debug(f"Announcement already processed: {title}")
            continue

        new_count += 1
        logger.info(f"✨ NEW ANNOUNCEMENT DETECTED: {title}")
        logger.info(f"  Page URL: {ann.get('page_url')}")
        logger.info(f"  PDF Link: {ann.get('pdf_url')}")

        # 1. Process media (convert PDF pages to Instagram 4:5 slides or generate card)
        logger.info("Processing media attachments for Instagram...")
        images_to_post, local_pdf = process_announcement_media(ann)
        logger.info(f"Generated {len(images_to_post)} slide(s) for Instagram.")

        # 2. Publish to Instagram
        posted_id = None
        if not storage.is_posted(ann_id):
            logger.info("Publishing announcement to Instagram...")
            posted_id = publisher.publish(images_to_post, ann)
        else:
            logger.info("Already posted to Instagram previously.")

        # 3. Dispatch Notifications (Telegram & Discord)
        notified = False
        if not storage.is_notified(ann_id):
            logger.info("Dispatching notifications...")
            notified = dispatch_notification(ann, local_pdf=local_pdf, local_images=images_to_post)
        else:
            logger.info("Already notified previously.")

        # 4. Save to Database
        if not force_dry_run and not DRY_RUN:
            storage.save_announcement(ann)
            if posted_id:
                storage.mark_as_posted(ann_id, posted_id)
            if notified:
                storage.mark_as_notified(ann_id)
            logger.info(f"Saved announcement '{ann_id}' to database.")
        else:
            logger.info(f"[Dry Run] Skipped database commit for '{ann_id}'.")

    if new_count == 0:
        logger.info(f"All announcements on {UNIVERSITY_WEBSITE} are up to date. No new notices.")
    else:
        logger.info(f"Finished processing {new_count} new announcement(s).")
    logger.info("=================================================================")

def run_daemon(interval_minutes: int):
    """Run continuous monitoring loop."""
    logger.info(f"Starting {UNIVERSITY_SHORT_NAME} Monitor Daemon (checking every {interval_minutes} minutes)...")
    try:
        while True:
            run_check()
            logger.info(f"Sleeping for {interval_minutes} minutes until next check...")
            time.sleep(interval_minutes * 60)
    except KeyboardInterrupt:
        logger.info("Daemon stopped by user.")

def print_status():
    """Print recently recorded announcements from SQLite database."""
    storage = Storage()
    recents = storage.get_recent(limit=10)
    print("\nRecent Announcements in Database:")
    print("=" * 80)
    if not recents:
        print("No announcements recorded in database yet.")
    for r in recents:
        posted = "✅ YES" if r.get("posted_instagram") else "❌ NO"
        notified = "✅ YES" if r.get("notified") else "❌ NO"
        print(f"[{r.get('date_found')}] {r.get('title')[:60]}...")
        print(f"   ID: {r.get('id')} | Instagram Posted: {posted} | Notified: {notified}")
        print(f"   PDF: {r.get('pdf_url') or 'None'}")
        print("-" * 80)

def main():
    parser = argparse.ArgumentParser(description=f"{UNIVERSITY_NAME} ({UNIVERSITY_SHORT_NAME}) Announcement & Instagram Automation")
    parser.add_argument("--check-now", action="store_true", help="Run a single check and exit immediately")
    parser.add_argument("--daemon", action="store_true", help="Run continuously in the background at configured interval")
    parser.add_argument("--dry-run", action="store_true", help="Run check in dry-run mode (does not post or commit)")
    parser.add_argument("--status", action="store_true", help="Show database status of announcements")
    parser.add_argument("--test-pdf", type=str, help="Convert a local PDF or PDF URL to Instagram carousel slides")

    args = parser.parse_args()

    if args.status:
        print_status()
        return

    if args.test_pdf:
        pdf_target = args.test_pdf
        output_dir = Path("output/manual_test")
        print(f"Converting test PDF: {pdf_target} -> {output_dir}")
        from scraper import download_binary_file
        local_pdf = Path("downloads/manual_test.pdf")
        if pdf_target.startswith("http"):
            download_binary_file(pdf_target, str(local_pdf))
            pdf_path = local_pdf
        else:
            pdf_path = Path(pdf_target)

        slides = convert_pdf_to_instagram_images(pdf_path, output_dir)
        print(f"Generated {len(slides)} Instagram slides in {output_dir}:")
        for s in slides:
            print(f"  - {s}")
        return

    if args.daemon:
        run_daemon(CHECK_INTERVAL_MINUTES)
    else:
        run_check(force_dry_run=args.dry_run)

if __name__ == "__main__":
    main()
