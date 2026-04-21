"""
Engage Repliers — Bot replies to ANY user who replies (not just first-time).
Dedup is per reply_id (handled by replied_to table in orchestrator), so each
unique reply gets exactly one bot response — never double-reply.

This module enforces only daily rate limit (high default) and optional skip prob.
known_repliers table is kept for analytics/tracking, not for filtering.
"""
import os
import random
import logging
import aiosqlite
from datetime import datetime, timedelta, timezone
import config as cfg

logger = logging.getLogger(__name__)
DB_PATH = "/app/data/posts.db"

# Bot replies to anyone who replies, capped at 10/day to keep things human-paced.
# Adjust via /config max_new_engages_per_day <N>
MAX_NEW_REPLIES_PER_DAY = 10
NEW_REPLY_SKIP_PROB = 0.0  # No random skip — bot responds in priority order until cap


async def init_table():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS known_repliers (
                username TEXT PRIMARY KEY,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                reply_count INTEGER DEFAULT 1,
                bot_replied INTEGER DEFAULT 0
            )
        """)
        await db.commit()


async def record_replier(username: str, bot_replied: bool = False):
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO known_repliers (username, first_seen, last_seen, reply_count, bot_replied)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(username) DO UPDATE SET
                last_seen = excluded.last_seen,
                reply_count = reply_count + 1,
                bot_replied = CASE WHEN excluded.bot_replied = 1 THEN 1 ELSE bot_replied END
        """, (username, now, now, 1 if bot_replied else 0))
        await db.commit()


async def count_replies_today() -> int:
    """Count total reply posts bot sent today"""
    from tz import MY_TZ
    today_my = datetime.now(MY_TZ).strftime("%Y-%m-%d")
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM posts WHERE post_type = 'reply' AND created_at LIKE ?",
            (f"{today_my}%",)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


# Backwards-compat alias used by orchestrator
count_new_replies_today = count_replies_today


async def should_engage_new_replier(username: str) -> tuple[bool, str]:
    """Decide if bot should reply to this user. Per-reply dedup is in orchestrator
    via already_replied(reply_id). This function only enforces rate limit + skip prob.
    Bot replies to ANYONE (new or repeat), as long as not own username."""
    own_threads = os.getenv("THREADS_USERNAME", "")
    own_x = os.getenv("X_USERNAME", "")
    if username and username.lower() in (own_threads.lower(), own_x.lower()):
        return (False, "own_username")
    # Rate limit (dynamic from config)
    max_engages = cfg.get_sync("max_new_engages_per_day", MAX_NEW_REPLIES_PER_DAY)
    count_today = await count_replies_today()
    if count_today >= max_engages:
        return (False, f"max_reached({count_today}/{max_engages})")
    # Random skip (dynamic, default 0)
    skip_prob = cfg.get_sync("new_engage_skip_prob", NEW_REPLY_SKIP_PROB)
    if skip_prob > 0 and random.random() < skip_prob:
        return (False, "random_skip")
    return (True, "approved")
