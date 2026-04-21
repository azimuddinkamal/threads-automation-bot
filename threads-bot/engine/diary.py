"""
Diary — Structured daily summary (no Gemini calls).
Queries tracking tables and assembles markdown narrative from template.
"""
import aiosqlite
import logging
from datetime import datetime, timedelta
from tz import MY_TZ

logger = logging.getLogger(__name__)
DB_PATH = "/app/data/posts.db"
TZ = MY_TZ


async def _fetchone(db, sql, params=()):
    cursor = await db.execute(sql, params)
    row = await cursor.fetchone()
    return row


async def _fetchall(db, sql, params=()):
    cursor = await db.execute(sql, params)
    return await cursor.fetchall()


async def generate_daily_summary(date_str: str) -> str:
    """Build structured markdown summary for given YYYY-MM-DD.
    Uses UTC match on created_at LIKE 'YYYY-MM-DD%' — aligns with stored timestamps.
    """
    date_prefix = date_str  # matches created_at LIKE 'YYYY-MM-DD%'

    async with aiosqlite.connect(DB_PATH) as db:
        # Generation counts by action
        n_gen = (await _fetchone(db,
            "SELECT COUNT(*) FROM generation_attempts WHERE created_at LIKE ?",
            (f"{date_prefix}%",)))[0]
        n_approved = (await _fetchone(db,
            "SELECT COUNT(*) FROM generation_attempts WHERE created_at LIKE ? AND user_action='approved'",
            (f"{date_prefix}%",)))[0]
        n_rejected = (await _fetchone(db,
            "SELECT COUNT(*) FROM generation_attempts WHERE created_at LIKE ? AND user_action='rejected'",
            (f"{date_prefix}%",)))[0]
        n_refined = (await _fetchone(db,
            "SELECT COUNT(*) FROM refinement_log WHERE created_at LIKE ?",
            (f"{date_prefix}%",)))[0]

        # Posts (from posts table) by type
        n_auto = (await _fetchone(db,
            "SELECT COUNT(*) FROM posts WHERE created_at LIKE ? AND post_type='auto'",
            (f"{date_prefix}%",)))[0]
        n_manual = (await _fetchone(db,
            "SELECT COUNT(*) FROM posts WHERE created_at LIKE ? AND post_type='manual'",
            (f"{date_prefix}%",)))[0]
        n_replies = (await _fetchone(db,
            "SELECT COUNT(*) FROM posts WHERE created_at LIKE ? AND post_type='reply'",
            (f"{date_prefix}%",)))[0]

        # Topics today
        topic_rows = await _fetchall(db,
            "SELECT DISTINCT topic FROM generation_attempts WHERE created_at LIKE ? AND topic IS NOT NULL LIMIT 10",
            (f"{date_prefix}%",))
        topics = [t[0][:70] + ("..." if len(t[0]) > 70 else "") for t in topic_rows if t[0]]

        # Ideas consumed today
        idea_rows = await _fetchall(db,
            "SELECT id, substr(content, 1, 80) FROM ideas_queue WHERE used_at LIKE ? ORDER BY id",
            (f"{date_prefix}%",))
        ideas = [(r[0], r[1]) for r in idea_rows]

        # Refinement feedback samples today
        fb_rows = await _fetchall(db,
            "SELECT substr(feedback, 1, 80) FROM refinement_log WHERE created_at LIKE ? ORDER BY id DESC LIMIT 3",
            (f"{date_prefix}%",))
        feedback_samples = [r[0] for r in fb_rows if r[0]]

        # Best-performing post if engagement data exists
        best = await _fetchone(db,
            "SELECT threads_post_id, topic, engagement_score FROM post_engagement "
            "WHERE posted_at LIKE ? AND engagement_score > 0 "
            "ORDER BY engagement_score DESC LIMIT 1",
            (f"{date_prefix}%",))

    # Assemble markdown
    parts = [f"## Diary {date_str}\n"]
    parts.append(f"**Drafts**: {n_gen} | ✅ {n_approved} approved | ❌ {n_rejected} rejected | 🔄 {n_refined} refinements")
    parts.append(f"**Posts published**: {n_auto + n_manual} ({n_auto} auto, {n_manual} manual)")
    parts.append(f"**Replies sent**: {n_replies}")

    if topics:
        parts.append("\n### Topics today")
        for t in topics[:8]:
            parts.append(f"- {t}")

    if ideas:
        parts.append("\n### Ideas consumed")
        for idx, content in ideas:
            parts.append(f"- #{idx}: {content}")

    if feedback_samples:
        parts.append("\n### Refinement feedback")
        for fb in feedback_samples:
            parts.append(f"- _{fb}_")

    if best:
        post_id, topic, score = best
        parts.append(f"\n### Best post today")
        parts.append(f"- Topic: {topic[:60] if topic else 'unknown'}")
        parts.append(f"- Engagement score: {score:.1f}")
        parts.append(f"- Post: `{post_id}`")

    if n_gen == 0 and n_auto == 0 and n_manual == 0 and n_replies == 0:
        parts.append("\n_No bot activity today._")

    return "\n".join(parts)


async def save_daily_summary(date_str: str | None = None) -> str:
    """Generate + save today's (or specified) summary to diary table"""
    if date_str is None:
        date_str = datetime.now(TZ).strftime("%Y-%m-%d")
    summary = await generate_daily_summary(date_str)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO diary (date, summary, created_at) VALUES (?, ?, ?)",
            (date_str, summary, datetime.now().isoformat())
        )
        await db.commit()
    logger.info(f"[diary] saved summary for {date_str}")
    return summary


async def get_diary_entry(date_str: str | None = None) -> str | None:
    """Get cached summary, or generate fresh if missing"""
    if date_str is None:
        date_str = datetime.now(TZ).strftime("%Y-%m-%d")
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT summary FROM diary WHERE date = ?", (date_str,))
        row = await cursor.fetchone()
        if row:
            return row[0]
    # Generate on-demand for missing dates
    return await generate_daily_summary(date_str)


async def get_week_digest() -> str:
    """Combined 7-day digest"""
    today = datetime.now(TZ).date()
    parts = [f"## 7-Day Digest ({today - timedelta(days=6)} → {today})\n"]
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        date_str = d.strftime("%Y-%m-%d")
        summary = await get_diary_entry(date_str)
        # Take first 2 lines only (stats)
        first_lines = summary.split("\n")[:3] if summary else []
        parts.append("\n".join(first_lines))
        parts.append("")
    return "\n".join(parts)
