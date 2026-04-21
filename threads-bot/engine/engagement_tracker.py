"""
Engagement Tracker — Fetches Threads API insights for posts.
Populates post_engagement table so learner can correlate topics/hours/engagement.

Requires Threads API permission: threads_manage_insights
Graceful fallback if permission not granted.
"""
import os
import logging
import httpx
import aiosqlite
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

ACCESS_TOKEN = os.getenv("THREADS_ACCESS_TOKEN")
BASE_URL = "https://graph.threads.net/v1.0"
DB_PATH = "/app/data/posts.db"

# Threads API metrics (text-only posts don't have 'video_views', 'profile_visits')
METRICS = "views,likes,replies,reposts,quotes"


def compute_engagement_score(views: int, likes: int, replies: int,
                              reposts: int, quotes: int = 0) -> float:
    """Weighted engagement score"""
    return (
        (views or 0) * 0.1 +
        (likes or 0) * 1.0 +
        (replies or 0) * 3.0 +
        (reposts or 0) * 5.0 +
        (quotes or 0) * 4.0
    )


async def fetch_post_insights(post_id: str) -> dict | None:
    """
    Fetch insights for a single post.
    Returns dict with metrics, or None if fetch fails.
    """
    if not ACCESS_TOKEN:
        return None
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{BASE_URL}/{post_id}/insights",
                params={"metric": METRICS, "access_token": ACCESS_TOKEN}
            )
            if resp.status_code != 200:
                logger.warning(f"[engagement] {post_id} → {resp.status_code}: {resp.text[:200]}")
                return None
            data = resp.json().get("data", [])
            # API returns array of {name, values: [{value: N}], ...}
            metrics = {}
            for item in data:
                name = item.get("name")
                values = item.get("values", [])
                if values:
                    metrics[name] = values[0].get("value", 0)
            return metrics
    except Exception as e:
        logger.error(f"[engagement] fetch failed for {post_id}: {e}")
        return None


async def _get_posts_to_refresh(days: int = 7) -> list[str]:
    """Get post IDs from last N days. If days <= 0, return ALL posts."""
    async with aiosqlite.connect(DB_PATH) as db:
        if days <= 0:
            cursor = await db.execute(
                "SELECT threads_post_id FROM post_engagement ORDER BY posted_at DESC"
            )
        else:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            cursor = await db.execute(
                "SELECT threads_post_id FROM post_engagement "
                "WHERE posted_at >= ? ORDER BY posted_at DESC",
                (cutoff,)
            )
        rows = await cursor.fetchall()
        return [r[0] for r in rows if r[0]]


async def refresh_recent_posts(days: int = 7):
    """Scheduled job: refresh engagement metrics for posts from last N days"""
    post_ids = await _get_posts_to_refresh(days=days)
    if not post_ids:
        logger.info("[engagement] no posts to refresh")
        return

    logger.info(f"[engagement] refreshing {len(post_ids)} posts")
    refreshed = 0
    failed = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        for post_id in post_ids:
            metrics = await fetch_post_insights(post_id)
            if metrics is None:
                failed += 1
                continue

            views = metrics.get("views", 0)
            likes = metrics.get("likes", 0)
            replies = metrics.get("replies", 0)
            reposts = metrics.get("reposts", 0)
            quotes = metrics.get("quotes", 0)
            score = compute_engagement_score(views, likes, replies, reposts, quotes)

            await db.execute("""
                UPDATE post_engagement SET
                    views = ?, likes = ?, replies_count = ?, reposts = ?,
                    engagement_score = ?, last_fetched = ?
                WHERE threads_post_id = ?
            """, (views, likes, replies, reposts, score, now_iso, post_id))
            refreshed += 1
        await db.commit()

    logger.info(f"[engagement] refreshed={refreshed}, failed={failed}")

    # If ALL failed, likely permission missing — log warning
    if failed == len(post_ids) and failed > 0:
        logger.warning(
            "[engagement] ALL fetches failed. "
            "Check Threads API permission: threads_manage_insights"
        )


async def fetch_single_post(post_id: str) -> dict:
    """On-demand fetch for a single post (used by API endpoint)"""
    metrics = await fetch_post_insights(post_id)
    if metrics is None:
        return {"ok": False, "error": "fetch_failed_or_no_permission"}
    score = compute_engagement_score(
        metrics.get("views", 0),
        metrics.get("likes", 0),
        metrics.get("replies", 0),
        metrics.get("reposts", 0),
        metrics.get("quotes", 0),
    )

    # Update DB
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE post_engagement SET
                views = ?, likes = ?, replies_count = ?, reposts = ?,
                engagement_score = ?, last_fetched = ?
            WHERE threads_post_id = ?
        """, (
            metrics.get("views", 0), metrics.get("likes", 0),
            metrics.get("replies", 0), metrics.get("reposts", 0),
            score, datetime.now(timezone.utc).isoformat(), post_id
        ))
        await db.commit()

    return {"ok": True, "metrics": metrics, "engagement_score": score}
