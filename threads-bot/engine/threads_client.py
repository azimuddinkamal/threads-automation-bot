import os
import asyncio
import httpx
import logging

logger = logging.getLogger(__name__)

ACCESS_TOKEN = os.getenv("THREADS_ACCESS_TOKEN")
USER_ID = os.getenv("THREADS_USER_ID")
BASE_URL = "https://graph.threads.net/v1.0"


async def create_post(text: str, reply_to_id: str = None) -> dict:
    """
    Create a Threads post (or reply).
    Threads API uses 2-step: create container → publish.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        # Step 1: Create media container
        container_params = {
            "media_type": "TEXT",
            "text": text,
            "access_token": ACCESS_TOKEN,
        }

        if reply_to_id:
            container_params["reply_to_id"] = reply_to_id

        resp = await client.post(
            f"{BASE_URL}/{USER_ID}/threads",
            params=container_params
        )
        resp.raise_for_status()
        container_id = resp.json()["id"]

        # Step 2: Publish (small delay recommended by Meta)
        await asyncio.sleep(2)

        resp = await client.post(
            f"{BASE_URL}/{USER_ID}/threads_publish",
            params={
                "creation_id": container_id,
                "access_token": ACCESS_TOKEN,
            }
        )
        resp.raise_for_status()
        post_data = resp.json()
        post_id = post_data["id"]

        # Step 3: Fetch permalink for valid URL
        permalink = None
        try:
            resp = await client.get(
                f"{BASE_URL}/{post_id}",
                params={"fields": "permalink", "access_token": ACCESS_TOKEN}
            )
            if resp.status_code == 200:
                permalink = resp.json().get("permalink")
        except Exception:
            pass

        logger.info(f"Published post: {post_id} permalink={permalink}")
        return {"success": True, "post_id": post_id, "permalink": permalink, "content": text}


async def create_thread_chain(parts: list[str]) -> dict:
    """
    Publish a chain of posts (each reply to previous), forming a Threads "thread".
    Returns dict with list of post_ids and root post_id.
    """
    post_ids = []
    root_permalink = None
    parent_id = None

    for i, text in enumerate(parts):
        # Reply to previous post (None for first)
        result = await create_post(text=text, reply_to_id=parent_id)
        post_ids.append(result["post_id"])
        if i == 0:
            root_permalink = result.get("permalink")
        parent_id = result["post_id"]
        logger.info(f"Chain part {i+1}/{len(parts)} posted: {result['post_id']}")
        # Delay between posts in chain
        if i < len(parts) - 1:
            await asyncio.sleep(3)

    return {
        "success": True,
        "root_post_id": post_ids[0],
        "root_permalink": root_permalink,
        "post_ids": post_ids,
        "parts_count": len(parts)
    }


async def get_replies_to_me() -> list:
    """Fetch replies on my recent posts AND on my recent reply outputs.
    Includes bot's own replies (post_type='auto'/'reply' alike) so that
    conversation chains can grow — as long as people reply, the bot sees them.

    Returns list of reply dicts. Each dict has parent_post_id/parent_post_text
    pointing to the immediate parent (which may be another bot reply for chains).
    """
    own_username = (os.getenv("THREADS_USERNAME") or "").lower()
    async with httpx.AsyncClient(timeout=30) as client:
        # Get my recent threads (top-level posts AND reply posts mixed)
        resp = await client.get(
            f"{BASE_URL}/{USER_ID}/threads",
            params={
                "fields": "id,text,timestamp,is_reply",
                "limit": 30,
                "access_token": ACCESS_TOKEN,
            }
        )
        resp.raise_for_status()
        my_posts = resp.json().get("data", [])

        all_replies = []
        seen_reply_ids = set()
        for post in my_posts:
            # Fetch direct children (replies) on each of bot's posts —
            # this includes top-level posts AND bot's own reply outputs.
            try:
                resp = await client.get(
                    f"{BASE_URL}/{post['id']}/replies",
                    params={
                        "fields": "id,text,username,timestamp",
                        "access_token": ACCESS_TOKEN,
                    }
                )
            except Exception as e:
                logger.warning(f"[replies] fetch failed for {post['id']}: {e}")
                continue
            if resp.status_code != 200:
                continue
            replies = resp.json().get("data", [])
            for reply in replies:
                rid = reply.get("id")
                ruser = (reply.get("username") or "").lower()
                if not rid or rid in seen_reply_ids:
                    continue
                # Skip bot's own replies (we don't reply to ourselves)
                if ruser and ruser == own_username:
                    continue
                seen_reply_ids.add(rid)
                reply["parent_post_id"] = post["id"]
                reply["parent_post_text"] = post.get("text", "")
                all_replies.append(reply)

        return all_replies


async def has_own_reply_to(reply_id: str, own_username: str) -> bool:
    """Check if own user has replied to this specific reply (prevents double-reply)"""
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            resp = await client.get(
                f"{BASE_URL}/{reply_id}/replies",
                params={
                    "fields": "id,username",
                    "access_token": ACCESS_TOKEN,
                }
            )
            if resp.status_code != 200:
                return False
            nested_replies = resp.json().get("data", [])
            return any(r.get("username") == own_username for r in nested_replies)
        except Exception:
            return False


async def get_user_profile() -> dict:
    """Get my Threads profile info"""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{BASE_URL}/{USER_ID}/threads_profile",
            params={
                "fields": "id,username,threads_biography",
                "access_token": ACCESS_TOKEN,
            }
        )
        resp.raise_for_status()
        return resp.json()


async def refresh_token() -> str:
    """Refresh long-lived token (call before it expires — 60 days)"""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{BASE_URL}/refresh_access_token",
            params={
                "grant_type": "th_refresh_token",
                "access_token": ACCESS_TOKEN,
            }
        )
        resp.raise_for_status()
        new_token = resp.json()["access_token"]
        logger.info("Token refreshed successfully")
        return new_token
