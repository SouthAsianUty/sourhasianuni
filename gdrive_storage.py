import os
import base64
import logging
import requests
from pathlib import Path
from typing import Dict, Any, Tuple

logger = logging.getLogger("sau_automation.gdrive")


def get_live_gdrive_config() -> Tuple[str, str]:
    """
    Resolve Google Apps Script Web App URL and shared secret dynamically:
    Admin DB (site_settings) -> environment variables.
    """
    db_url = ""
    db_secret = ""
    try:
        from papers_storage import PapersStorage
        ps = PapersStorage()
        db_url = (ps.get_setting("gdrive_script_url", "") or "").strip()
        db_secret = (ps.get_setting("gdrive_webhook_secret", "") or "").strip()
    except Exception:
        pass

    url = db_url or os.getenv("GDRIVE_SCRIPT_URL", "").strip()
    secret = db_secret or os.getenv("GDRIVE_WEBHOOK_SECRET", "").strip()
    return url, secret


def is_gdrive_configured() -> bool:
    url, secret = get_live_gdrive_config()
    return bool(url and secret and url.startswith("https://script.google.com/"))


def _post_to_bridge(payload: Dict[str, Any], script_url: str = "", secret: str = "", timeout: int = 60) -> Dict[str, Any]:
    if not script_url or not secret:
        live_url, live_secret = get_live_gdrive_config()
        script_url = script_url or live_url
        secret = secret or live_secret

    if not script_url or not secret:
        return {"success": False, "error": "Google Drive bridge is not configured."}

    body = dict(payload)
    body["secret"] = secret

    try:
        resp = requests.post(
            script_url,
            json=body,
            timeout=timeout,
            allow_redirects=True,
            headers={"Content-Type": "application/json"}
        )
        text = resp.text.strip()
        if not text.startswith("{"):
            logger.error(f"Unexpected non-JSON response from Google Drive bridge (HTTP {resp.status_code}): {text[:250]}")
            return {
                "success": False,
                "error": "Google Apps Script returned HTML instead of JSON. Make sure deployment is set to 'Execute as: Me' and 'Who has access: Anyone'."
            }
        return resp.json()
    except Exception as e:
        logger.error(f"Google Drive bridge request failed: {e}")
        return {"success": False, "error": str(e)}


def test_gdrive_connection(script_url: str, secret: str) -> Dict[str, Any]:
    """Verify Google Apps Script URL and shared secret via ping action."""
    if not script_url.startswith("https://script.google.com/"):
        return {"success": False, "error": "URL must start with https://script.google.com/macros/s/..."}
    return _post_to_bridge({"action": "ping"}, script_url=script_url, secret=secret, timeout=25)


def upload_pdf_to_gdrive(
    pdf_path: Path,
    course_name: str,
    subject_name: str,
    filename: str,
    make_public: bool = False
) -> Dict[str, Any]:
    """Read local temp PDF, base64-encode, and upload directly to user's 5TB Google Drive."""
    raw_bytes = pdf_path.read_bytes()
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return _post_to_bridge(
        {
            "action": "upload",
            "course_name": course_name,
            "subject_name": subject_name,
            "filename": filename,
            "content_base64": b64,
            "make_public": bool(make_public)
        },
        timeout=90
    )


def set_gdrive_file_public(file_id: str, is_public: bool = True) -> Dict[str, Any]:
    """Toggle file sharing on Google Drive when Admin approves or rejects a paper."""
    if not file_id or not is_gdrive_configured():
        return {"success": False, "error": "Not configured or missing file_id"}
    return _post_to_bridge(
        {"action": "set_public", "file_id": file_id, "is_public": bool(is_public)},
        timeout=30
    )


def delete_gdrive_file(file_id: str) -> Dict[str, Any]:
    """Move a deleted paper file to Google Drive Trash."""
    if not file_id or not is_gdrive_configured():
        return {"success": False, "error": "Not configured or missing file_id"}
    return _post_to_bridge(
        {"action": "delete", "file_id": file_id},
        timeout=30
    )
