import os
import asyncio
import logging
import tweepy

logger = logging.getLogger(__name__)

API_KEY = os.getenv("X_API_KEY", "")
API_SECRET = os.getenv("X_API_SECRET", "")
ACCESS_TOKEN = os.getenv("X_ACCESS_TOKEN", "")
ACCESS_TOKEN_SECRET = os.getenv("X_ACCESS_TOKEN_SECRET", "")


def _get_client() -> tweepy.Client | None:
    """Build tweepy Client. Returns None if credentials missing."""
    if not all([API_KEY, API_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET]):
        logger.warning("[x_client] credentials not configured, skipping X post")
        return None
    return tweepy.Client(
        consumer_key=API_KEY,
        consumer_secret=API_SECRET,
        access_token=ACCESS_TOKEN,
        access_token_secret=ACCESS_TOKEN_SECRET,
    )


_user_id_cache: str | None = None


async def get_my_user_id() -> str | None:
    """Get authenticated user's X ID (cached after first call)."""
    global _user_id_cache
    if _user_id_cache:
        return _user_id_cache
    client = _get_client()
    if not client:
        return None

    def _fetch():
        resp = client.get_me()
        return str(resp.data.id)

    try:
        _user_id_cache = await asyncio.to_thread(_fetch)
        return _user_id_cache
    except Exception as e:
        logger.error(f"[x_client] get_me failed: {e}")
        return None


async def get_mentions(max_results: int = 20) -> list:
    """Fetch recent mentions/replies to our tweets via pay-per-use API."""
    client = _get_client()
    if not client:
        return []
    user_id = await get_my_user_id()
    if not user_id:
        return []

    def _fetch():
        resp = client.get_users_mentions(
            user_id,
            max_results=max_results,
            tweet_fields=["author_id", "conversation_id",
                          "in_reply_to_user_id", "created_at"],
            expansions=["author_id"],
            user_fields=["username"],
        )
        if not resp.data:
            return []
        users_map = {}
        if resp.includes and "users" in resp.includes:
            for u in resp.includes["users"]:
                users_map[str(u.id)] = u.username
        mentions = []
        for tweet in resp.data:
            mentions.append({
                "id": str(tweet.id),
                "text": tweet.text,
                "author_id": str(tweet.author_id),
                "username": users_map.get(str(tweet.author_id), ""),
                "conversation_id": str(tweet.conversation_id) if tweet.conversation_id else None,
                "in_reply_to_user_id": str(tweet.in_reply_to_user_id) if tweet.in_reply_to_user_id else None,
                "created_at": tweet.created_at.isoformat() if tweet.created_at else None,
            })
        return mentions

    try:
        return await asyncio.to_thread(_fetch)
    except Exception as e:
        logger.error(f"[x_client] get_mentions failed: {e}")
        return []


async def create_tweet(text: str, reply_to_id: str = None) -> dict:
    """
    Post a tweet (or reply). Uses tweepy sync client wrapped in asyncio.to_thread.
    Returns {"success": True, "tweet_id": "..."} or {"success": False, "error": "..."}.
    """
    client = _get_client()
    if not client:
        return {"success": False, "error": "X credentials not configured"}

    def _post():
        kwargs = {"text": text}
        if reply_to_id:
            kwargs["in_reply_to_tweet_id"] = reply_to_id
        response = client.create_tweet(**kwargs)
        return response.data["id"]

    try:
        tweet_id = await asyncio.to_thread(_post)
        logger.info(f"[x_client] posted tweet: {tweet_id}")
        return {"success": True, "tweet_id": str(tweet_id)}
    except Exception as e:
        logger.error(f"[x_client] post failed: {e}")
        return {"success": False, "error": str(e)}


async def create_tweet_chain(parts: list[str]) -> dict:
    """
    Post a thread on X (each tweet replies to previous).
    Returns {"success": True, "root_tweet_id": "...", "tweet_ids": [...], "parts_count": N}
    """
    client = _get_client()
    if not client:
        return {"success": False, "error": "X credentials not configured"}

    tweet_ids = []
    parent_id = None

    for i, text in enumerate(parts):
        def _post(t=text, pid=parent_id):
            kwargs = {"text": t}
            if pid:
                kwargs["in_reply_to_tweet_id"] = pid
            response = client.create_tweet(**kwargs)
            return response.data["id"]

        try:
            tweet_id = await asyncio.to_thread(_post)
            tweet_ids.append(str(tweet_id))
            parent_id = str(tweet_id)
            logger.info(f"[x_client] chain part {i+1}/{len(parts)} posted: {tweet_id}")
            if i < len(parts) - 1:
                await asyncio.sleep(2)
        except Exception as e:
            logger.error(f"[x_client] chain part {i+1} failed: {e}")
            return {
                "success": False,
                "error": f"chain failed at part {i+1}: {e}",
                "tweet_ids": tweet_ids,
                "parts_count": i,
            }

    return {
        "success": True,
        "root_tweet_id": tweet_ids[0],
        "tweet_ids": tweet_ids,
        "parts_count": len(parts),
    }
