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

class BufferPublisher:
    def __init__(self, access_token: str = BUFFER_ACCESS_TOKEN, channel_id: str = BUFFER_CHANNEL_ID):
        self.access_token = access_token
        self.channel_id = channel_id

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
