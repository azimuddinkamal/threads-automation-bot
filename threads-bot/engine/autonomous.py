"""
Autonomous Brain — Bot decides when & what to post/reply.
No approval needed. Context-aware, time-aware, authentic.
"""
import os
import random
import logging
import aiosqlite
from datetime import datetime, timedelta, timezone
from pathlib import Path
import config as cfg
from tz import MY_TZ

logger = logging.getLogger(__name__)

# ── Config ──────────────────────────────────────────────
TZ = MY_TZ
DB_PATH = "/app/data/posts.db"

# Posting constraints — loaded dynamically from config DB
# These fallback defaults mirror config.DEFAULTS
MAX_POSTS_PER_DAY = 6
MAX_REPLIES_PER_DAY = 15
MIN_HOURS_BETWEEN_POSTS = 1.5
MIN_MINUTES_BETWEEN_REPLIES = 10
SKIP_PROBABILITY = 0.20

# Active hours: 08:00-23:00 — fallback
ACTIVE_HOURS = (8, 23)


def _cfg(key: str, fallback):
    return cfg.get_sync(key, fallback)

# Time-of-day mood windows
MOOD_WINDOWS = {
    "morning": (8, 12),   # Work/motivation/coffee
    "noon": (12, 15),     # Observation/complaint/lunch
    "afternoon": (15, 18),  # Productivity/struggle
    "evening": (18, 21),   # Reflection/story
    "night": (21, 24),     # Deep thought/tired vibes
}

# Mood descriptors — used as context hints for Gemini (not topic pools).
# AI decides actual topic itself based on these hints + day/time context.
MOOD_HINTS = {
    "morning": "Morning energy — audience starting their day, coffee time, fresh mindset. Light observations or open questions work well.",
    "noon": "Midday — lunch break vibe, people taking a breather. Soft opinions or relatable scenarios work well.",
    "afternoon": "Afternoon — energy dipping, mental load building up. Empathetic acknowledgement or reflection works well.",
    "evening": "Evening — winding down, dinner time, daily reflection. Open questions or soft observations work well.",
    "night": "Night — quiet time, people finally scrolling in peace. Deep reflection, self-care tips, or thought-provoking questions work well.",
}


def get_current_mood() -> str:
    """Get current mood window based on configured timezone"""
    now = datetime.now(TZ)
    hour = now.hour
    for mood, (start, end) in MOOD_WINDOWS.items():
        if start <= hour < end:
            return mood
    return "night"  # default


def is_active_hour() -> bool:
    """Check if current hour is within active posting hours"""
    hour = datetime.now(TZ).hour
    start = _cfg("active_hour_start", ACTIVE_HOURS[0])
    end = _cfg("active_hour_end", ACTIVE_HOURS[1])
    return start <= hour < end


async def get_posts_today() -> int:
    """Count AUTONOMOUS posts published today (manual /post excluded)"""
    today_start = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM posts WHERE post_type = 'auto' AND created_at >= ?",
            (today_start.isoformat(),)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def get_replies_today() -> int:
    """Count replies sent today"""
    today_start = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM posts WHERE post_type = 'reply' AND created_at >= ?",
            (today_start.isoformat(),)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def get_last_post_time() -> datetime | None:
    """Get timestamp of most recent AUTONOMOUS post (manual /post excluded)"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT created_at FROM posts WHERE post_type = 'auto' ORDER BY created_at DESC LIMIT 1"
        )
        row = await cursor.fetchone()
        if row:
            return datetime.fromisoformat(row[0])
        return None


async def get_last_reply_time() -> datetime | None:
    """Get timestamp of most recent reply"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT created_at FROM posts WHERE post_type = 'reply' ORDER BY created_at DESC LIMIT 1"
        )
        row = await cursor.fetchone()
        if row:
            return datetime.fromisoformat(row[0])
        return None


async def get_recent_topics(limit: int = 5) -> list[str]:
    """Get recent topics to avoid repetition"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT topic FROM posts WHERE topic IS NOT NULL ORDER BY created_at DESC LIMIT ?",
            (limit,)
        )
        rows = await cursor.fetchall()
        return [r[0] for r in rows]


async def get_recent_autonomous_post_types(limit: int = 3) -> list[str]:
    """Return recent AUTONOMOUS post types as 'long' or 'short'.
    Long-form chains are saved with `[chain N/M]` marker in topic field.
    Each chain counts as ONE post (we de-duplicate by stripping chain part suffix).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        # Pull more than `limit` because chain parts share a base topic and need dedup
        cursor = await db.execute(
            "SELECT topic, created_at FROM posts "
            "WHERE post_type = 'auto' AND topic IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?",
            (limit * 6,)  # safety margin for chain parts
        )
        rows = await cursor.fetchall()

    seen_base = []
    types = []
    for topic, _ in rows:
        is_long = "[chain " in topic
        # Strip chain part marker to get base topic for dedup
        base = topic.split(" [chain ")[0] if is_long else topic
        if base in seen_base:
            continue
        seen_base.append(base)
        types.append("long" if is_long else "short")
        if len(types) >= limit:
            break
    return types


def get_posting_context(mood: str) -> dict:
    """
    Build context descriptor for AI to pick topic itself.
    Returns day-of-week, weekend flag, time-of-day, mood hint.
    """
    now = datetime.now(TZ)
    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    day_name = day_names[now.weekday()]
    is_weekend = now.weekday() >= 5  # Sat/Sun
    return {
        "day_name": day_name,
        "is_weekend": is_weekend,
        "hour": now.hour,
        "time_label": mood,
        "mood_hint": MOOD_HINTS.get(mood, MOOD_HINTS["night"]),
    }


async def get_adaptive_skip_probability(base: float = SKIP_PROBABILITY) -> float:
    """
    Adjust skip rate based on engagement trend.
    Trending UP -> post more (lower skip). DOWN -> post less (higher skip).
    Clamped [0.2, 0.6].
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            older_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

            cursor = await db.execute(
                "SELECT AVG(engagement_score) FROM post_engagement "
                "WHERE posted_at >= ? AND engagement_score > 0",
                (recent_cutoff,)
            )
            recent = (await cursor.fetchone())[0] or 0

            cursor = await db.execute(
                "SELECT AVG(engagement_score) FROM post_engagement "
                "WHERE posted_at >= ? AND posted_at < ? AND engagement_score > 0",
                (older_cutoff, recent_cutoff)
            )
            older = (await cursor.fetchone())[0] or 0

        if older == 0:
            return base  # not enough data

        ratio = recent / older
        if ratio > 1.2:
            return max(0.2, base - 0.1)  # trending up, post more
        elif ratio < 0.8:
            return min(0.6, base + 0.1)  # trending down, post less
        return base
    except Exception:
        return base


async def should_post_now() -> tuple[bool, str]:
    """
    Rule-based decision: should bot post a new Thread NOW?
    Returns (decision, reason)
    """
    if not is_active_hour():
        return (False, "outside_active_hours")

    max_posts = _cfg("max_posts_per_day", MAX_POSTS_PER_DAY)
    posts_today = await get_posts_today()
    if posts_today >= max_posts:
        return (False, f"max_posts_reached({posts_today}/{max_posts})")

    min_hours = _cfg("min_hours_between_posts", MIN_HOURS_BETWEEN_POSTS)
    last_post = await get_last_post_time()
    if last_post:
        if last_post.tzinfo is None:
            last_post = last_post.replace(tzinfo=timezone.utc)
        hours_since = (datetime.now(TZ) - last_post).total_seconds() / 3600
        if 0 <= hours_since < min_hours:
            return (False, f"too_soon({hours_since:.1f}h_ago)")

    # Authenticity skip (adaptive based on engagement trend)
    base_skip = _cfg("skip_probability", SKIP_PROBABILITY)
    skip_prob = await get_adaptive_skip_probability(base=base_skip)
    if random.random() < skip_prob:
        return (False, f"random_skip_authenticity(p={skip_prob:.2f})")

    return (True, "approved")


async def should_reply_now() -> tuple[bool, str]:
    """Rule-based decision: should bot reply NOW?"""
    if not is_active_hour():
        return (False, "outside_active_hours")

    max_replies = _cfg("max_replies_per_day", MAX_REPLIES_PER_DAY)
    replies_today = await get_replies_today()
    if replies_today >= max_replies:
        return (False, f"max_replies_reached({replies_today}/{max_replies})")

    min_minutes = _cfg("min_minutes_between_replies", MIN_MINUTES_BETWEEN_REPLIES)
    last_reply = await get_last_reply_time()
    if last_reply:
        if last_reply.tzinfo is None:
            last_reply = last_reply.replace(tzinfo=timezone.utc)
        minutes_since = (datetime.now(TZ) - last_reply).total_seconds() / 60
        if 0 <= minutes_since < min_minutes:
            return (False, f"too_soon({minutes_since:.0f}m_ago)")

    return (True, "approved")


async def get_status_summary() -> dict:
    """Current autonomous state summary"""
    return {
        "time": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        "mood": get_current_mood(),
        "active_hours": is_active_hour(),
        "posts_today": await get_posts_today(),
        "replies_today": await get_replies_today(),
        "last_post": (await get_last_post_time()).isoformat() if await get_last_post_time() else None,
        "last_reply": (await get_last_reply_time()).isoformat() if await get_last_reply_time() else None,
        "recent_topics": await get_recent_topics(),
    }
