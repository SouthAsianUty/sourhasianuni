import logging
import json
import subprocess
from pathlib import Path
from typing import List, Optional, Dict, Any

from config import (
    TELEGRAM_ENABLED, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
    DISCORD_ENABLED, DISCORD_WEBHOOK_URL,
    UNIVERSITY_NAME, UNIVERSITY_SHORT_NAME, UNIVERSITY_WEBSITE
)

logger = logging.getLogger("automation.notifier")

class TelegramNotifier:
    def __init__(self, bot_token: str = TELEGRAM_BOT_TOKEN, chat_id: str = TELEGRAM_CHAT_ID):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.api_url = f"https://api.telegram.org/bot{self.bot_token}"

    def _get_chat_ids(self) -> List[str]:
        """Support comma-separated chat IDs (e.g. '1793138993, @southasianuni')."""
        if not self.chat_id:
            return []
        return [cid.strip() for cid in self.chat_id.split(",") if cid.strip()]

    def send_text(self, text: str) -> bool:
        """Send a plain or markdown text message to all configured Telegram chats."""
        if not self.bot_token or not self.chat_id:
            logger.warning("Telegram bot_token or chat_id not configured.")
            return False

        success = True
        for cid in self._get_chat_ids():
            try:
                cmd = [
                    "curl", "-s", "-X", "POST",
                    f"{self.api_url}/sendMessage",
                    "-d", f"chat_id={cid}",
                    "-d", f"text={text}",
                    "-d", "parse_mode=HTML"
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
                if not data.get("ok"):
                    logger.warning(f"Failed to send text to {cid}: {data.get('description')}")
                    success = False
            except Exception as e:
                logger.error(f"Telegram send_text to {cid} failed: {e}")
                success = False
        return success

    def send_document(self, document_path: Path, caption: str = "") -> bool:
        """Send a PDF or file attachment to all configured Telegram chats."""
        if not self.bot_token or not self.chat_id or not document_path.exists():
            return False

        success = True
        for cid in self._get_chat_ids():
            try:
                cmd = [
                    "curl", "-s", "-X", "POST",
                    f"{self.api_url}/sendDocument",
                    "-F", f"chat_id={cid}",
                    "-F", f"document=@{str(document_path)}",
                    "-F", f"caption={caption}",
                    "-F", "parse_mode=HTML"
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
                if not data.get("ok"):
                    logger.warning(f"Failed to send document to {cid}: {data.get('description')}")
                    success = False
            except Exception as e:
                logger.error(f"Telegram send_document to {cid} failed: {e}")
                success = False
        return success

    def send_photo(self, photo_path: Path, caption: str = "") -> bool:
        """Send an image to all configured Telegram chats."""
        if not self.bot_token or not self.chat_id or not photo_path.exists():
            return False

        success = True
        for cid in self._get_chat_ids():
            try:
                cmd = [
                    "curl", "-s", "-X", "POST",
                    f"{self.api_url}/sendPhoto",
                    "-F", f"chat_id={cid}",
                    "-F", f"photo=@{str(photo_path)}",
                    "-F", f"caption={caption}",
                    "-F", "parse_mode=HTML"
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
                if not data.get("ok"):
                    logger.warning(f"Failed to send photo to {cid}: {data.get('description')}")
                    success = False
            except Exception as e:
                logger.error(f"Telegram send_photo to {cid} failed: {e}")
                success = False
        return success

class DiscordNotifier:
    def __init__(self, webhook_url: str = DISCORD_WEBHOOK_URL):
        self.webhook_url = webhook_url

    def send_announcement(self, announcement: Dict[str, Any]) -> bool:
        """Send announcement embed to Discord webhook."""
        if not self.webhook_url:
            return False

        title = announcement.get("title", f"New {UNIVERSITY_SHORT_NAME} Announcement")
        page_url = announcement.get("page_url", UNIVERSITY_WEBSITE)
        pdf_url = announcement.get("pdf_url")

        fields = [
            {"name": "🏛️ Source", "value": f"{UNIVERSITY_NAME} ({UNIVERSITY_WEBSITE})", "inline": True},
            {"name": "🔗 Page Link", "value": f"[Open Announcement]({page_url})", "inline": True}
        ]
        if pdf_url:
            fields.append({"name": "📄 PDF Link", "value": f"[Download Document]({pdf_url})", "inline": False})

        payload = {
            "embeds": [{
                "title": f"📢 {title}",
                "url": page_url,
                "color": 13158,  # #003366 Navy
                "fields": fields,
                "footer": {"text": f"{UNIVERSITY_SHORT_NAME} Social Media Automation"}
            }]
        }

        try:
            cmd = [
                "curl", "-s", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", json.dumps(payload),
                self.webhook_url
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, check=True)
            return res.returncode == 0
        except Exception as e:
            logger.error(f"Discord webhook failed: {e}")
            return False

def dispatch_notification(
    announcement: Dict[str, Any],
    local_pdf: Optional[Path] = None,
    local_images: Optional[List[Path]] = None
) -> bool:
    """Send notifications to all enabled channels."""
    title = announcement["title"]
    page_url = announcement.get("page_url", UNIVERSITY_WEBSITE)
    pdf_url = announcement.get("pdf_url", "")

    upload_date = announcement.get("date_found")
    date_line = ""
    if upload_date and len(upload_date) >= 10:
        try:
            from datetime import datetime
            dt = datetime.strptime(upload_date[:10], "%Y-%m-%d")
            date_line = f"📅 <b>Website Upload Date:</b> {dt.strftime('%d %b %Y')}\n"
        except Exception:
            pass

    notified_any = False

    # 1. Telegram
    if TELEGRAM_ENABLED:
        tg = TelegramNotifier()
        is_ig = str(announcement.get("id", "")).startswith("ig_") or "instagram" in str(announcement.get("source", "")).lower()
        if is_ig:
            post_caption = announcement.get("caption") or title
            # Telegram caption limit is 1024 chars for photos
            if len(post_caption) > 850:
                post_caption = post_caption[:847] + "..."
            caption = (
                f"📸 <b>South Asian University Instagram Update</b>\n\n"
                f"{post_caption}\n\n"
                f"🔗 <a href='{page_url}'>View on Instagram</a>"
            )
        else:
            caption = (
                f"🎓 <b>New {UNIVERSITY_SHORT_NAME} Announcement!</b>\n\n"
                f"📌 <b>{title}</b>\n\n"
                f"{date_line}"
                f"🔗 <a href='{page_url}'>View on Official Website</a>\n"
            )
            if pdf_url:
                caption += f"📄 <a href='{pdf_url}'>Direct PDF Link</a>\n"

        # If we have a local PDF, send the actual document
        if local_pdf and local_pdf.exists():
            success = tg.send_document(local_pdf, caption=caption)
        elif local_images and len(local_images) > 0 and local_images[0].exists():
            success = tg.send_photo(local_images[0], caption=caption)
        else:
            success = tg.send_text(caption)

        if success:
            logger.info("Telegram notification sent successfully.")
            notified_any = True

    # 2. Discord
    if DISCORD_ENABLED:
        disc = DiscordNotifier()
        if disc.send_announcement(announcement):
            logger.info("Discord notification sent successfully.")
            notified_any = True

    return notified_any
