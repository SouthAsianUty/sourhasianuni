import logging
import json
from pathlib import Path
from typing import List, Optional, Dict, Any

from config import (
    DRY_RUN, INSTAGRAM_ENABLED, INSTAGRAM_USERNAME, INSTAGRAM_PASSWORD,
    INSTAGRAM_SESSION_ID, USE_BUFFER, USE_GRAPH_API, INSTAGRAM_ACCOUNT_ID,
    FACEBOOK_ACCESS_TOKEN, INSTAGRAM_HASHTAGS, BASE_DIR, DATA_DIR,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE, UNIVERSITY_CITY
)

logger = logging.getLogger("automation.instagram")

SESSION_FILE = DATA_DIR / "session.json"

def generate_caption(announcement: Dict[str, Any]) -> str:
    """Generate an engaging, professional caption for Instagram."""
    title = announcement["title"].strip()
    page_url = announcement.get("page_url", UNIVERSITY_WEBSITE)
    excerpt = announcement.get("excerpt", "").strip()
    source = announcement.get("source", "")

    # Format specialized caption if this is an Instagram Repost
    if "Instagram" in source:
        clean_title = title.replace("📸 ", "").strip()
        lines = [
            f"📸 REPOST from {source.replace('Instagram: ', '')}",
            "",
            f"📌 {clean_title}",
            ""
        ]
        if excerpt and excerpt != title:
            lines.append(excerpt)
            lines.append("")
        lines.extend([
            f"👉 Swipe left to view all slides.",
            "",
            f"🏛️ {UNIVERSITY_NAME}",
            f"🌐 {UNIVERSITY_WEBSITE}",
            "",
            INSTAGRAM_HASHTAGS
        ])
        return "\n".join(lines)

    caption_lines = [
        f"📢 OFFICIAL ANNOUNCEMENT",
        f"",
        f"📌 {title}",
        f""
    ]

    upload_date = announcement.get("date_found")
    if upload_date and len(upload_date) >= 10:
        try:
            from datetime import datetime
            dt = datetime.strptime(upload_date[:10], "%Y-%m-%d")
            caption_lines.append(f"🗓️ Uploaded: {dt.strftime('%d %B %Y')}")
            caption_lines.append("")
        except Exception:
            pass

    if excerpt:
        # Include a short 1-2 sentence excerpt if available
        summary_sentences = [s.strip() for s in excerpt.split(".") if len(s.strip()) > 15]
        if summary_sentences:
            caption_lines.append(f"{summary_sentences[0]}.")
            caption_lines.append("")

    uni_display = f"🏛️ {UNIVERSITY_NAME}"
    if UNIVERSITY_SHORT_NAME and UNIVERSITY_SHORT_NAME != UNIVERSITY_NAME:
        uni_display += f" ({UNIVERSITY_SHORT_NAME})"
    if UNIVERSITY_CITY:
        uni_display += f", {UNIVERSITY_CITY}"

    caption_lines.extend([
        f"👉 Swipe left to read the full circular / notification document.",
        f"",
        uni_display,
        f"🌐 Read more & download official forms at: {UNIVERSITY_WEBSITE}",
        f"",
        INSTAGRAM_HASHTAGS
    ])

    return "\n".join(caption_lines)

class InstagramPublisher:
    def __init__(self):
        self.client = None

    def _init_instagrapi_client(self):
        """Initialize and authenticate instagrapi client with session caching."""
        if self.client is not None:
            return self.client

        try:
            from instagrapi import Client
            cl = Client()

            # Attempt session reuse to prevent bot detection / checkpoints
            if SESSION_FILE.exists():
                logger.info("Loading existing Instagram session from session.json...")
                try:
                    cl.load_settings(SESSION_FILE)
                except Exception as e:
                    logger.warning(f"Could not load session settings: {e}")

            if not cl.user_id:
                if INSTAGRAM_SESSION_ID:
                    logger.info("Authenticating with Instagram using INSTAGRAM_SESSION_ID...")
                    cl.login_by_sessionid(INSTAGRAM_SESSION_ID)
                    cl.dump_settings(SESSION_FILE)
                    logger.info("Instagram session authenticated and saved to session.json.")
                elif INSTAGRAM_USERNAME and INSTAGRAM_PASSWORD:
                    logger.info(f"Logging in to Instagram as @{INSTAGRAM_USERNAME}...")
                    cl.login(INSTAGRAM_USERNAME, INSTAGRAM_PASSWORD)
                    cl.dump_settings(SESSION_FILE)
                    logger.info("Instagram session saved successfully to session.json.")
                else:
                    raise ValueError("Either INSTAGRAM_SESSION_ID or INSTAGRAM_USERNAME + PASSWORD must be provided.")

            self.client = cl
            return self.client
        except Exception as e:
            logger.error(f"Failed to authenticate with Instagram: {e}")
            raise

    def publish(self, image_paths: List[Path], announcement: Dict[str, Any]) -> Optional[str]:
        """
        Publish single photo or carousel to Instagram.
        Returns the Instagram media ID or post URL on success.
        """
        if not image_paths:
            logger.error("No images provided to publish.")
            return None

        caption = generate_caption(announcement)

        # Dry Run Mode
        if DRY_RUN or not INSTAGRAM_ENABLED:
            logger.info("================ [DRY RUN - INSTAGRAM POST] ================")
            logger.info(f"Would post {len(image_paths)} image(s) to Instagram:")
            for p in image_paths:
                logger.info(f"  - {p}")
            logger.info(f"Caption:\n{caption}")
            logger.info("===========================================================")
            return "dry_run_post_id"

        # Production Posting
        if USE_BUFFER:
            from buffer_publisher import BufferPublisher
            bp = BufferPublisher()
            return bp.publish_carousel(image_paths, caption)
        elif USE_GRAPH_API:
            return self._publish_via_graph_api(image_paths, caption)
        else:
            return self._publish_via_instagrapi(image_paths, caption)

    def _publish_via_instagrapi(self, image_paths: List[Path], caption: str) -> Optional[str]:
        try:
            cl = self._init_instagrapi_client()
            
            str_paths = [str(p) for p in image_paths]
            if len(str_paths) == 1:
                logger.info(f"Uploading single photo to Instagram: {str_paths[0]}")
                media = cl.photo_upload(str_paths[0], caption=caption)
            else:
                logger.info(f"Uploading carousel of {len(str_paths)} photos to Instagram...")
                media = cl.album_upload(str_paths, caption=caption)

            post_id = str(media.pk)
            logger.info(f"Successfully posted to Instagram! Media PK: {post_id}")
            return post_id
        except Exception as e:
            logger.error(f"Error publishing to Instagram via instagrapi: {e}")
            return None

    def _publish_via_graph_api(self, image_paths: List[Path], caption: str) -> Optional[str]:
        logger.warning("Graph API selected. For Graph API, images must be hosted at public HTTPS URLs.")
        return None
