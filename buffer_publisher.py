import os
import subprocess
import requests
import json
import logging
from pathlib import Path
from typing import List, Optional, Dict, Any

from config import BASE_DIR, BUFFER_ACCESS_TOKEN, BUFFER_CHANNEL_ID

logger = logging.getLogger("automation.buffer")

BUFFER_API_URL = "https://api.buffer.com"

def upload_image_to_cdn(local_image_path: Path) -> Optional[str]:
    """
    Upload a local image file to a public CDN to obtain a direct, public HTTPS URL for Buffer.
    Tries freeimage.host first, then falls back to uguu.se.
    """
    # 1. Try freeimage.host (fast Cloudflare CDN via iili.io)
    try:
        cmd = [
            "curl", "-s", "--max-time", "25",
            "-F", "key=6d207e02198a847aa98d0a2a901485a5",
            "-F", "action=upload",
            "-F", f"source=@{str(local_image_path)}",
            "-F", "format=json",
            "https://freeimage.host/api/1/upload"
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
        url = data.get("image", {}).get("url")
        if url and url.startswith("http"):
            logger.info(f"Uploaded {local_image_path.name} -> {url} (freeimage.host)")
            return url
    except Exception as e:
        logger.warning(f"freeimage.host upload failed: {e}, trying fallback...")

    # 2. Fallback to uguu.se
    try:
        cmd = [
            "curl", "-s", "--max-time", "25",
            "-F", f"files[]=@{str(local_image_path)}",
            "https://uguu.se/upload.php"
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
        files = data.get("files", [])
        if files and files[0].get("url"):
            url = files[0]["url"]
            logger.info(f"Uploaded {local_image_path.name} -> {url} (uguu.se)")
            return url
    except Exception as e:
        logger.warning(f"uguu.se upload failed: {e}")

    logger.error(f"All CDN uploads failed for image: {local_image_path.name}")
    return None

def get_live_buffer_credentials() -> tuple:
    """Resolve Buffer access token & channel ID dynamically: Admin DB setting -> env var -> config default."""
    db_token = ""
    db_channel = ""
    try:
        from papers_storage import PapersStorage
        ps = PapersStorage()
        db_token = (ps.get_setting("buffer_access_token", "") or "").strip()
        db_channel = (ps.get_setting("buffer_channel_id", "") or "").strip()
    except Exception:
        pass
    token = db_token or os.getenv("BUFFER_ACCESS_TOKEN", "").strip() or BUFFER_ACCESS_TOKEN
    channel = db_channel or os.getenv("BUFFER_CHANNEL_ID", "").strip() or BUFFER_CHANNEL_ID
    return token, channel

def verify_buffer_token(access_token: str) -> Dict[str, Any]:
    """Verify a Buffer API token against Buffer GraphQL API and return connected Instagram channels."""
    token = (access_token or "").strip()
    if not token:
        return {"valid": False, "error": "Buffer API key cannot be empty.", "channels": []}

    def _gql(q: str) -> dict:
        payload = json.dumps({"query": q})
        cmd = [
            "curl", "-s", "--max-time", "20", "-X", "POST", BUFFER_API_URL,
            "-H", "Content-Type: application/json",
            "-H", f"Authorization: Bearer {token}",
            "-d", payload
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return json.loads(res.stdout.decode("utf-8", errors="ignore"))

    try:
        orgs_res = _gql("query { account { organizations { id name } } }")
        if orgs_res.get("errors"):
            msg = orgs_res["errors"][0].get("message", "Invalid Buffer API key")
            return {"valid": False, "error": msg, "channels": []}

        orgs = ((orgs_res.get("data") or {}).get("account") or {}).get("organizations") or []
        ig_channels = []
        all_channels = []
        for org in orgs:
            org_id = org.get("id")
            if not org_id:
                continue
            ch_res = _gql(f'query {{ channels(input: {{ organizationId: "{org_id}" }}) {{ id name service }} }}')
            for ch in (ch_res.get("data") or {}).get("channels") or []:
                all_channels.append(ch)
                if (ch.get("service") or "").lower() == "instagram":
                    ig_channels.append(ch)

        primary = ig_channels[0] if ig_channels else (all_channels[0] if all_channels else None)
        return {
            "valid": True,
            "channels": all_channels,
            "instagram_channels": ig_channels,
            "primary_channel_id": primary["id"] if primary else "",
            "primary_channel_name": primary["name"] if primary else ""
        }
    except Exception as e:
        return {"valid": False, "error": f"Could not reach Buffer API: {e}", "channels": []}

class BufferPublisher:
    def __init__(self, access_token: Optional[str] = None, channel_id: Optional[str] = None):
        live_token, live_channel = get_live_buffer_credentials()
        self.access_token = (access_token or live_token or "").strip()
        self.channel_id = (channel_id or live_channel or "").strip()

    def publish_carousel(self, image_paths: List[Path], caption: str) -> Optional[str]:
        """
        Publish a single image or multi-image carousel to Instagram via Buffer GraphQL API.
        """
        if not self.access_token or not self.channel_id:
            raise ValueError("Buffer access token or channel ID not configured.")

        # 1. Upload local images to CDN to get public HTTPS URLs
        logger.info(f"Preparing {len(image_paths)} images for Buffer Instagram post...")
        assets = []
        for path in image_paths:
            cdn_url = upload_image_to_cdn(path)
            if not cdn_url:
                raise RuntimeError(f"Could not upload image {path.name} to CDN")
            assets.append({
                "image": {
                    "url": cdn_url
                }
            })

        # 2. Build GraphQL Mutation
        mutation = """
        mutation CreatePost($input: CreatePostInput!) {
            createPost(input: $input) {
                ... on PostActionSuccess {
                    post {
                        id
                        status
                    }
                }
                ... on MutationError {
                    message
                }
            }
        }
        """

        variables = {
            "input": {
                "channelId": self.channel_id,
                "text": caption,
                "mode": "shareNow",
                "schedulingType": "automatic",
                "needsApproval": False,
                "assets": assets,
                "metadata": {
                    "instagram": {
                        "type": "post",
                        "shouldShareToFeed": True
                    }
                }
            }
        }

        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json"
        }

        logger.info(f"Publishing via Buffer to Instagram channel '{self.channel_id}'...")
        response = requests.post(
            BUFFER_API_URL,
            headers=headers,
            json={"query": mutation, "variables": variables},
            timeout=40
        )

        res_data = response.json()
        logger.info(f"Buffer response: {json.dumps(res_data)}")

        if "errors" in res_data:
            error_msg = res_data["errors"][0].get("message", "Unknown Buffer GraphQL error")
            raise RuntimeError(f"Buffer API Error: {error_msg}")

        result_payload = res_data.get("data", {}).get("createPost", {})
        if "message" in result_payload:
            # MutationError
            raise RuntimeError(f"Buffer Post Error: {result_payload['message']}")

        post_obj = result_payload.get("post", {})
        post_id = post_obj.get("id")
        logger.info(f"🎉 Successfully created post in Buffer! Post ID: {post_id}")
        return post_id
