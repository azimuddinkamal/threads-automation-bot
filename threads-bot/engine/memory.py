"""
Memory Tracking Layer — Foundation for self-learning.
Captures every draft lifecycle, refinement feedback, and post metadata.
"""
import aiosqlite
import sqlite3
from datetime import datetime, timezone

DB_PATH = "/app/data/posts.db"


async def init_tables():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS generation_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id TEXT,
                topic TEXT,
                long_form INTEGER DEFAULT 0,
                content TEXT,
                source TEXT,
                user_action TEXT,
                refinement_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                resolved_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS refinement_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id TEXT,
                original_topic TEXT,
                feedback TEXT,
                previous_content TEXT,
                new_content TEXT,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS post_engagement (
                threads_post_id TEXT PRIMARY KEY,
                posted_at TEXT,
                hour_of_day INTEGER,
                day_of_week INTEGER,
                mood_at_post TEXT,
                topic TEXT,
                content_length INTEGER,
                is_chain INTEGER DEFAULT 0,
                views INTEGER DEFAULT 0,
                likes INTEGER DEFAULT 0,
                replies_count INTEGER DEFAULT 0,
                reposts INTEGER DEFAULT 0,
                engagement_score REAL DEFAULT 0,
                last_fetched TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS topic_stats (
                topic_normalized TEXT PRIMARY KEY,
                times_generated INTEGER DEFAULT 0,
                times_approved INTEGER DEFAULT 0,
                times_rejected INTEGER DEFAULT 0,
                times_refined INTEGER DEFAULT 0,
                avg_engagement REAL DEFAULT 0,
                best_post_id TEXT,
                last_used TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS feedback_themes (
                theme TEXT PRIMARY KEY,
                occurrences INTEGER DEFAULT 1,
                example_feedback TEXT,
                first_seen TEXT,
                last_seen TEXT,
                suggested_rule TEXT,
                auto_accepted INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS diary (
                date TEXT PRIMARY KEY,
                summary TEXT,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS muhasabah_lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lesson TEXT NOT NULL,
                source_post_id TEXT,
                lesson_type TEXT NOT NULL,
                engagement_score REAL,
                created_at TEXT NOT NULL,
                active INTEGER DEFAULT 1
            )
        """)
        # Migration: add target_score column to post_engagement if missing
        try:
            await db.execute("ALTER TABLE post_engagement ADD COLUMN target_score REAL DEFAULT 0")
        except Exception:
            pass  # column already exists
        await db.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Generation attempts ──────────────────────────────────

async def log_generation(draft_id: str, topic: str | None, long_form: bool,
                         content: str, source: str):
    """Called when a draft is generated"""
    # Content may be list (chain) or str
    content_str = "\n\n---\n\n".join(content) if isinstance(content, list) else content
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO generation_attempts "
            "(draft_id, topic, long_form, content, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (draft_id, topic, 1 if long_form else 0, content_str, source, _now())
        )
        await db.commit()


async def update_action(draft_id: str, action: str):
    """Update user_action on existing attempt (approved/rejected/refined/expired)"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE generation_attempts SET user_action = ?, resolved_at = ? "
            "WHERE draft_id = ? AND user_action IS NULL",
            (action, _now(), draft_id)
        )
        await db.commit()


async def increment_refinement(draft_id: str):
    """Bump refinement_count when draft is refined"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE generation_attempts SET refinement_count = refinement_count + 1 "
            "WHERE draft_id = ?",
            (draft_id,)
        )
        await db.commit()


# ── Refinement log ───────────────────────────────────────

async def log_refinement(draft_id: str, original_topic: str | None,
                         feedback: str, previous_content, new_content):
    """Called from /regen when feedback is provided"""
    prev_str = "\n\n---\n\n".join(previous_content) if isinstance(previous_content, list) else str(previous_content)
    new_str = "\n\n---\n\n".join(new_content) if isinstance(new_content, list) else str(new_content)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO refinement_log "
            "(draft_id, original_topic, feedback, previous_content, new_content, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (draft_id, original_topic, feedback, prev_str, new_str, _now())
        )
        await db.commit()
    await increment_refinement(draft_id)


# ── Post engagement ──────────────────────────────────────

async def log_published(threads_post_id: str, topic: str | None,
                        content: str, is_chain: bool, mood: str | None = None):
    """Called when a post is published to Threads"""
    from tz import MY_TZ
    my = datetime.now(MY_TZ)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO post_engagement "
            "(threads_post_id, posted_at, hour_of_day, day_of_week, mood_at_post, "
            "topic, content_length, is_chain) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (threads_post_id, _now(), my.hour, my.weekday(), mood,
             topic, len(content) if content else 0, 1 if is_chain else 0)
        )
        await db.commit()


# ── Backfill from existing posts table ──────────────────

async def backfill_from_threads_api() -> dict:
    """Pull all recent posts from Threads API -> post_engagement table"""
    import os
    import httpx
    from tz import MY_TZ
    my_tz = MY_TZ

    token = os.getenv("THREADS_ACCESS_TOKEN")
    uid = os.getenv("THREADS_USER_ID")
    if not token or not uid:
        return {"error": "missing_credentials"}

    inserted = 0
    skipped = 0
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(
            f"https://graph.threads.net/v1.0/{uid}/threads",
            params={"fields": "id,text,timestamp,is_reply,media_type",
                    "limit": 100, "access_token": token}
        )
        if r.status_code != 200:
            return {"error": f"api_error_{r.status_code}"}
        posts = r.json().get("data", [])

    async with aiosqlite.connect(DB_PATH) as db:
        for p in posts:
            if p.get("is_reply"):
                skipped += 1
                continue
            post_id = p.get("id")
            text = p.get("text", "") or ""
            ts = p.get("timestamp")
            # Parse timestamp
            hour = None
            dow = None
            posted_at = ts or _now()
            try:
                dt = datetime.fromisoformat(ts.replace("+0000", "+00:00"))
                dt_my = dt.astimezone(my_tz)
                hour = dt_my.hour
                dow = dt_my.weekday()
            except Exception:
                pass

            result = await db.execute("""
                INSERT OR IGNORE INTO post_engagement
                (threads_post_id, posted_at, hour_of_day, day_of_week,
                 topic, content_length, is_chain)
                VALUES (?, ?, ?, ?, ?, ?, 0)
            """, (post_id, posted_at, hour, dow, text[:120], len(text)))
            if result.rowcount > 0:
                inserted += 1
        await db.commit()
    return {"inserted": inserted, "skipped_replies": skipped, "total_fetched": len(posts)}


async def backfill_from_posts() -> dict:
    """One-time migration: copy posts table rows to post_engagement.
    Idempotent: uses INSERT OR IGNORE.
    """
    from tz import MY_TZ
    my_tz = MY_TZ

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT threads_post_id, content, post_type, topic, created_at "
            "FROM posts WHERE threads_post_id IS NOT NULL AND threads_post_id != ''"
        )
        rows = await cursor.fetchall()

        inserted = 0
        skipped = 0
        for post_id, content, post_type, topic, created_at in rows:
            # Skip replies — post_engagement is for own posts only
            if post_type == "reply":
                skipped += 1
                continue
            # Parse created_at to extract hour_of_day/day_of_week
            try:
                dt = datetime.fromisoformat(created_at)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                dt_my = dt.astimezone(my_tz)
                hour = dt_my.hour
                dow = dt_my.weekday()
            except Exception:
                hour = None
                dow = None
            result = await db.execute("""
                INSERT OR IGNORE INTO post_engagement
                (threads_post_id, posted_at, hour_of_day, day_of_week,
                 topic, content_length, is_chain)
                VALUES (?, ?, ?, ?, ?, ?, 0)
            """, (post_id, created_at, hour, dow,
                  topic, len(content) if content else 0))
            if result.rowcount > 0:
                inserted += 1
        await db.commit()
        return {"inserted": inserted, "skipped_replies": skipped, "total_scanned": len(rows)}


# ── Quick stats (for /memory command) ───────────────────

async def get_memory_stats() -> dict:
    """Summary for /memory command"""
    async with aiosqlite.connect(DB_PATH) as db:
        today = datetime.now().strftime("%Y-%m-%d")

        async def scalar(sql, params=()):
            cursor = await db.execute(sql, params)
            row = await cursor.fetchone()
            return row[0] if row else 0

        total_attempts = await scalar("SELECT COUNT(*) FROM generation_attempts")
        approved = await scalar(
            "SELECT COUNT(*) FROM generation_attempts WHERE user_action = 'approved'"
        )
        rejected = await scalar(
            "SELECT COUNT(*) FROM generation_attempts WHERE user_action = 'rejected'"
        )
        refined = await scalar(
            "SELECT COUNT(*) FROM refinement_log"
        )
        today_attempts = await scalar(
            "SELECT COUNT(*) FROM generation_attempts WHERE created_at LIKE ?",
            (f"{today}%",)
        )
        today_refinements = await scalar(
            "SELECT COUNT(*) FROM refinement_log WHERE created_at LIKE ?",
            (f"{today}%",)
        )

        return {
            "total_attempts": total_attempts,
            "approved": approved,
            "rejected": rejected,
            "refinements_total": refined,
            "today_attempts": today_attempts,
            "today_refinements": today_refinements,
            "approval_rate": (approved / total_attempts * 100) if total_attempts > 0 else 0,
        }
