"""
Muhasabah — Self-reflection engine.
Periodically reviews own posts, analyzes WHY engagement was high/low,
extracts lessons, and sets dynamic engagement targets.

Uses Gemini for analysis (1 call per muhasabah session).
Lessons are injected into future prompts so bot self-improves.
"""
import os
import json
import httpx
import logging
import aiosqlite
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

DB_PATH = "/app/data/posts.db"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

MAX_ACTIVE_LESSONS = 15  # cap to avoid prompt bloat


async def get_rolling_avg_engagement(days: int = 7) -> float:
    """Calculate rolling average engagement score over last N days."""
    async with aiosqlite.connect(DB_PATH) as db:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cursor = await db.execute(
            "SELECT AVG(engagement_score) FROM post_engagement "
            "WHERE posted_at >= ? AND engagement_score > 0",
            (cutoff,)
        )
        row = await cursor.fetchone()
        return row[0] if row and row[0] else 0.0


async def calculate_target() -> float:
    """Dynamic target = rolling 7-day avg * 1.1 (aim 10% above average).
    Minimum floor of 5.0 so new accounts have a baseline."""
    avg = await get_rolling_avg_engagement(days=7)
    target = max(avg * 1.1, 5.0)
    return round(target, 1)


async def set_post_target(threads_post_id: str, target_score: float):
    """Set engagement target for a specific post."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE post_engagement SET target_score = ? WHERE threads_post_id = ?",
            (target_score, threads_post_id)
        )
        await db.commit()


async def _get_recent_posts_with_engagement(days: int = 3, limit: int = 20) -> list[dict]:
    """Get recent posts with their engagement data for analysis."""
    async with aiosqlite.connect(DB_PATH) as db:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cursor = await db.execute("""
            SELECT pe.threads_post_id, pe.topic, pe.engagement_score,
                   pe.target_score, pe.views, pe.likes, pe.replies_count,
                   pe.reposts, pe.hour_of_day, pe.posted_at,
                   p.content
            FROM post_engagement pe
            LEFT JOIN posts p ON p.threads_post_id = pe.threads_post_id
            WHERE pe.posted_at >= ? AND pe.engagement_score > 0
            ORDER BY pe.engagement_score DESC
            LIMIT ?
        """, (cutoff, limit))
        rows = await cursor.fetchall()
        return [
            {
                "post_id": r[0], "topic": r[1], "score": r[2],
                "target": r[3] or 0, "views": r[4], "likes": r[5],
                "replies": r[6], "reposts": r[7], "hour": r[8],
                "posted_at": r[9], "content": r[10] or "(content not found)"
            }
            for r in rows
        ]


async def _get_target_achievement(days: int = 3) -> dict:
    """Check how many posts hit their target."""
    async with aiosqlite.connect(DB_PATH) as db:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cursor = await db.execute("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN engagement_score >= target_score AND target_score > 0 THEN 1 ELSE 0 END) as hit,
                   SUM(CASE WHEN engagement_score < target_score AND target_score > 0 THEN 1 ELSE 0 END) as missed,
                   AVG(engagement_score) as avg_score,
                   AVG(target_score) as avg_target
            FROM post_engagement
            WHERE posted_at >= ? AND engagement_score > 0
        """, (cutoff,))
        row = await cursor.fetchone()
        return {
            "total": row[0] or 0,
            "hit_target": row[1] or 0,
            "missed_target": row[2] or 0,
            "avg_score": round(row[3] or 0, 1),
            "avg_target": round(row[4] or 0, 1),
        }


async def run_muhasabah(days: int = 3) -> dict:
    """
    Main muhasabah flow:
    1. Gather recent posts with engagement
    2. Send to Gemini for analysis (WHY high/low)
    3. Extract lessons
    4. Save lessons to DB
    5. Return report
    """
    posts = await _get_recent_posts_with_engagement(days=days)
    if not posts:
        logger.info("[muhasabah] no posts with engagement data to analyze")
        return {"status": "skip", "reason": "no_data"}

    achievement = await _get_target_achievement(days=days)
    current_target = await calculate_target()

    # Sort: top 3 best + bottom 3 worst
    sorted_posts = sorted(posts, key=lambda p: p["score"], reverse=True)
    top_posts = sorted_posts[:3]
    bottom_posts = sorted_posts[-3:] if len(sorted_posts) > 3 else []

    # Build analysis prompt for Gemini
    prompt = _build_analysis_prompt(top_posts, bottom_posts, achievement, current_target)

    # Call Gemini
    try:
        analysis = await _call_gemini(prompt)
    except Exception as e:
        logger.error(f"[muhasabah] Gemini call failed: {e}")
        return {"status": "error", "reason": str(e)}

    # Parse lessons from Gemini response
    lessons = _parse_lessons(analysis)

    # Save lessons to DB
    saved_count = 0
    for lesson in lessons:
        await _save_lesson(
            lesson=lesson["text"],
            lesson_type=lesson["type"],
            source_post_id=lesson.get("post_id"),
            engagement_score=lesson.get("score"),
        )
        saved_count += 1

    # Prune old lessons if over cap
    await _prune_old_lessons()

    report = {
        "status": "ok",
        "posts_analyzed": len(posts),
        "achievement": achievement,
        "current_target": current_target,
        "lessons_extracted": saved_count,
        "analysis": analysis,
    }
    logger.info(f"[muhasabah] complete: {saved_count} lessons from {len(posts)} posts")
    return report


def _build_analysis_prompt(top_posts: list, bottom_posts: list,
                           achievement: dict, target: float) -> str:
    """Build the Gemini prompt for self-reflection analysis."""

    top_block = ""
    for i, p in enumerate(top_posts, 1):
        hit = "HIT TARGET" if p["score"] >= p["target"] and p["target"] > 0 else "MISSED" if p["target"] > 0 else "no target"
        top_block += (
            f"\n### Top #{i} (score: {p['score']:.1f}, target: {p['target']:.1f}, {hit})\n"
            f"- Views: {p['views']}, Likes: {p['likes']}, Replies: {p['replies']}, Reposts: {p['reposts']}\n"
            f"- Hour: {p['hour']}:00, Topic: {p['topic'][:80] if p['topic'] else 'auto'}\n"
            f"- Content:\n\"\"\"\n{p['content'][:500]}\n\"\"\"\n"
        )

    bottom_block = ""
    for i, p in enumerate(bottom_posts, 1):
        hit = "HIT TARGET" if p["score"] >= p["target"] and p["target"] > 0 else "MISSED" if p["target"] > 0 else "no target"
        bottom_block += (
            f"\n### Bottom #{i} (score: {p['score']:.1f}, target: {p['target']:.1f}, {hit})\n"
            f"- Views: {p['views']}, Likes: {p['likes']}, Replies: {p['replies']}, Reposts: {p['reposts']}\n"
            f"- Hour: {p['hour']}:00, Topic: {p['topic'][:80] if p['topic'] else 'auto'}\n"
            f"- Content:\n\"\"\"\n{p['content'][:500]}\n\"\"\"\n"
        )

    return (
        f"MUHASABAH: Self-Reflection on Content Performance\n\n"
        f"You are the persona defined in the style prompt, analyzing your own recent posts.\n"
        f"Perform a self-reflection (muhasabah) on your content performance.\n\n"
        f"Target Achievement (last {achievement['total']} posts):\n"
        f"- Hit target: {achievement['hit_target']}/{achievement['total']}\n"
        f"- Missed target: {achievement['missed_target']}/{achievement['total']}\n"
        f"- Avg score: {achievement['avg_score']} (target: {achievement['avg_target']})\n"
        f"- Next target: {target}\n\n"
        f"TOP PERFORMING POSTS:\n{top_block}\n"
        f"BOTTOM PERFORMING POSTS:\n{bottom_block}\n"
        f"TASK:\n"
        f"Do a deep analysis. DON'T BE GENERIC. For EACH post, answer SPECIFICALLY:\n\n"
        f"1. *Why Top Posts Performed:*\n"
        f"   - Quote the EXACT hook/first sentence that made people stop scrolling\n"
        f"   - Name the SPECIFIC emotion triggered (guilty? validated? attacked? curious?)\n"
        f"   - Compare replies vs views ratio, what drove people to REPLY not just view\n"
        f"   - What time was it posted and why did that timing work\n\n"
        f"2. *Why Bottom Posts Underperformed:*\n"
        f"   - Quote the EXACT weak hook and explain why it didn't work\n"
        f"   - What was missing (social currency? emotional trigger? relatability?)\n"
        f"   - Compare with the top post specifically, what's the difference\n\n"
        f"3. *Pattern Recognition:*\n"
        f"   - Which content TYPES consistently perform (observation? provocation? tips? dreams?)\n"
        f"   - Which hook STYLES work best (question? headline caps? direct address? straight into content?)\n"
        f"   - Which posting hours are best and worst\n"
        f"   - Is there a correlation between post length and engagement?\n\n"
        f"4. *Actionable Lessons:*\n"
        f"   - SPECIFIC, not 'make better posts'. Example: 'Daily habit questions consistently get 3x replies vs plain observations because they trigger defensiveness'\n\n"
        f"OUTPUT FORMAT (FOLLOW EXACTLY):\n\n"
        f"Write analysis in Telegram-friendly format:\n"
        f"- Use *bold* for headers (not ### or ##)\n"
        f"- Use bullet points (-) for lists\n"
        f"- Quote post content in quotation marks\n"
        f"- DON'T use markdown headers (# ## ###), DON'T use ``` code blocks\n\n"
        f"Example of CORRECT format:\n"
        f"*Why Top Posts Performed:*\n"
        f"- Post \"Do you wash dishes right after eating or let them pile up?\" (score 45.2) performed because the provocative question triggers defensiveness. The hook directly attacks a daily habit, people feel personally called out.\n"
        f"- High replies (12) because it's a binary question that EVERYONE has an answer to.\n\n"
        f"After analysis, list lessons at the end:\n\n"
        f"===LESSONS===\n"
        f"[SUCCESS] lesson text here\n"
        f"[AVOID] lesson text here\n"
        f"[TIMING] lesson text here\n"
        f"[HOOK] lesson text here\n"
        f"===END===\n\n"
        f"Rules for lessons:\n"
        f"- Tags REQUIRED: [SUCCESS], [AVOID], [TIMING], or [HOOK]\n"
        f"- Max 5 lessons. SPECIFIC and actionable.\n"
        f"- GOOD: '[SUCCESS] Daily habit provocation questions consistently get 3x replies vs plain observations because they trigger defensiveness'\n"
        f"- GOOD: '[HOOK] Direct questions attacking habits outperform observation hooks by 2x replies'\n"
        f"- GOOD: '[TIMING] Posts at 9-10 AM weekdays get 40% more views vs afternoon, audience scrolls during morning routine'\n"
        f"- BAD: '[SUCCESS] Make good posts' (TOO GENERIC, reject)\n"
        f"- BAD: '[HOOK] Use engaging hooks' (NOT SPECIFIC, reject)\n"
    )


async def _call_gemini(prompt: str) -> str:
    """Call Gemini for muhasabah analysis."""
    payload = {
        "contents": [
            {"role": "user", "parts": [{"text": prompt}]}
        ],
        "generationConfig": {
            "temperature": 0.7,
            "topP": 0.9,
            "maxOutputTokens": 2000,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }
    async with httpx.AsyncClient(timeout=45) as client:
        resp = await client.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}",
            json=payload
        )
        resp.raise_for_status()
        data = resp.json()
    parts = data["candidates"][0]["content"].get("parts", [])
    return "\n".join(p["text"] for p in parts if "text" in p).strip()


def _parse_lessons(analysis: str) -> list[dict]:
    """Parse structured lessons from Gemini's response."""
    lessons = []
    in_lessons = False
    type_map = {
        "[SUCCESS]": "success",
        "[AVOID]": "avoid",
        "[TIMING]": "timing",
        "[HOOK]": "hook",
    }
    for line in analysis.split("\n"):
        stripped = line.strip()
        if "===LESSONS===" in stripped:
            in_lessons = True
            continue
        if "===END===" in stripped:
            break
        if not in_lessons:
            continue
        for tag, lesson_type in type_map.items():
            if stripped.startswith(tag):
                text = stripped[len(tag):].strip()
                if text:
                    lessons.append({"text": text, "type": lesson_type})
                break
    return lessons[:5]  # cap at 5


async def _save_lesson(lesson: str, lesson_type: str,
                       source_post_id: str = None,
                       engagement_score: float = None):
    """Save a lesson to muhasabah_lessons table."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO muhasabah_lessons "
            "(lesson, source_post_id, lesson_type, engagement_score, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (lesson, source_post_id, lesson_type, engagement_score,
             datetime.now(timezone.utc).isoformat())
        )
        await db.commit()


async def _prune_old_lessons():
    """Keep only the most recent MAX_ACTIVE_LESSONS active."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id FROM muhasabah_lessons WHERE active = 1 "
            "ORDER BY created_at DESC"
        )
        rows = await cursor.fetchall()
        if len(rows) > MAX_ACTIVE_LESSONS:
            old_ids = [r[0] for r in rows[MAX_ACTIVE_LESSONS:]]
            placeholders = ",".join("?" * len(old_ids))
            await db.execute(
                f"UPDATE muhasabah_lessons SET active = 0 WHERE id IN ({placeholders})",
                old_ids
            )
            await db.commit()
            logger.info(f"[muhasabah] pruned {len(old_ids)} old lessons, keeping {MAX_ACTIVE_LESSONS}")


async def get_active_lessons() -> list[dict]:
    """Get all active lessons for prompt injection."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT lesson, lesson_type, created_at FROM muhasabah_lessons "
            "WHERE active = 1 ORDER BY created_at DESC"
        )
        rows = await cursor.fetchall()
        return [
            {"lesson": r[0], "type": r[1], "created_at": r[2]}
            for r in rows
        ]


def build_lessons_injection() -> str:
    """Build prompt injection string from active muhasabah lessons (sync for prompt)."""
    import sqlite3
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT lesson, lesson_type FROM muhasabah_lessons "
            "WHERE active = 1 ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
        if not rows:
            return ""
        text = "\n\n## Muhasabah Lessons (SELF-LEARNED from past post performance):\n"
        type_labels = {
            "success": "DO MORE",
            "avoid": "AVOID",
            "timing": "TIMING",
            "hook": "HOOK",
        }
        for lesson, ltype in rows:
            label = type_labels.get(ltype, ltype.upper())
            text += f"- [{label}] {lesson}\n"
        text += "\nApply these lessons in future posts. Based on REAL engagement data.\n"
        return text
    except Exception:
        return ""
