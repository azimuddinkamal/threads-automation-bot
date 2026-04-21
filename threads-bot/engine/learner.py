"""
Learner — Pattern recognition from tracking data.
Pure local SQL + keyword analysis. Zero Gemini calls.
"""
import re
import aiosqlite
import logging
from datetime import datetime, timedelta, timezone
from collections import Counter

logger = logging.getLogger(__name__)
DB_PATH = "/app/data/posts.db"

# Keywords that indicate common refinement feedback themes
FEEDBACK_KEYWORDS = {
    "pendek": "Buat post lebih PENDEK (150-200 chars)",
    "panjang": "Buat post lebih PANJANG (detailed)",
    "kurang": "Kurangkan element yang user mention",
    "tambah": "Tambah element yang user mention",
    "jangan": "Elakkan element yang user mention",
    "formal": "Buat lagi formal",
    "casual": "Buat lagi casual",
    "humor": "Tambah humor / lebih lucu",
    "sarcasm": "Kurangkan sarcasm",
    "sarcastic": "Kurangkan sarcasm",
    "link": "Include link dalam post",
    "story": "Guna story-telling approach",
    "cerita": "Guna story-telling approach",
    "question": "Akhiri dengan soalan untuk audience",
    "soalan": "Akhiri dengan soalan untuk audience",
    "family": "Include angle family/kehidupan",
    "emoji": "Guna emoji",
    "ellipsis": "Jangan overuse ellipsis (...)",
    "dots": "Jangan overuse ellipsis (...)",
}

# Common stop words to remove when normalizing topics
STOP_WORDS = {
    "tulis", "promote", "bagi", "buat", "nak", "aku", "kita", "untuk",
    "pasal", "tentang", "dengan", "dan", "atau", "yang", "post", "threads",
    "a", "the", "to", "for", "of", "in", "on", "with", "and", "or", "about",
    "write", "make", "create",
}

URL_RE = re.compile(r"https?://\S+")


def normalize_topic(topic: str | None) -> str:
    """Extract normalized topic keywords (lowercase, no stopwords/URLs)"""
    if not topic:
        return ""
    text = URL_RE.sub("", topic).lower()
    # Take first line only (for long instructions)
    text = text.split("\n")[0]
    # Remove punctuation
    text = re.sub(r"[^\w\s]", " ", text)
    words = [w for w in text.split() if w and w not in STOP_WORDS and len(w) > 2]
    # Take first 4 significant words
    return " ".join(words[:4])


async def aggregate_topic_stats():
    """Rebuild topic_stats from generation_attempts + post_engagement.
    Works even without generation_attempts (pure engagement aggregation)."""
    async with aiosqlite.connect(DB_PATH) as db:
        stats: dict[str, dict] = {}

        # Seed from post_engagement first (always available)
        cursor = await db.execute(
            "SELECT topic, posted_at FROM post_engagement WHERE topic IS NOT NULL"
        )
        for topic, posted_at in await cursor.fetchall():
            norm = normalize_topic(topic)
            if not norm:
                continue
            if norm not in stats:
                stats[norm] = {
                    "gen": 0, "approved": 0, "rejected": 0, "refined": 0,
                    "last_used": posted_at
                }
            # Each published post counts as approved (it made it to Threads)
            stats[norm]["approved"] += 1
            stats[norm]["gen"] += 1
            if posted_at > stats[norm]["last_used"]:
                stats[norm]["last_used"] = posted_at

        # Layer in generation_attempts data (manual drafts, may include rejected)
        cursor = await db.execute(
            "SELECT topic, user_action, created_at FROM generation_attempts "
            "WHERE user_action IS NOT NULL"
        )
        rows = await cursor.fetchall()

        for topic, action, created_at in rows:
            norm = normalize_topic(topic)
            if not norm:
                continue
            if norm not in stats:
                stats[norm] = {
                    "gen": 0, "approved": 0, "rejected": 0, "refined": 0,
                    "last_used": created_at
                }
            s = stats[norm]
            s["gen"] += 1
            if action == "approved":
                s["approved"] += 1
            elif action == "rejected":
                s["rejected"] += 1
            elif action == "refined":
                s["refined"] += 1
            if created_at > s["last_used"]:
                s["last_used"] = created_at

        # Add engagement data
        cursor = await db.execute(
            "SELECT topic, engagement_score, threads_post_id FROM post_engagement"
        )
        eng_rows = await cursor.fetchall()
        engagement_by_topic: dict[str, list] = {}
        best_by_topic: dict[str, tuple] = {}
        for topic, score, post_id in eng_rows:
            norm = normalize_topic(topic)
            if not norm:
                continue
            engagement_by_topic.setdefault(norm, []).append(score or 0)
            if norm not in best_by_topic or (score or 0) > best_by_topic[norm][1]:
                best_by_topic[norm] = (post_id, score or 0)

        # UPSERT
        for norm, s in stats.items():
            avg_eng = 0
            best_post = None
            if norm in engagement_by_topic:
                scores = engagement_by_topic[norm]
                avg_eng = sum(scores) / len(scores) if scores else 0
            if norm in best_by_topic:
                best_post = best_by_topic[norm][0]
            await db.execute("""
                INSERT INTO topic_stats
                (topic_normalized, times_generated, times_approved, times_rejected,
                 times_refined, avg_engagement, best_post_id, last_used)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(topic_normalized) DO UPDATE SET
                    times_generated=excluded.times_generated,
                    times_approved=excluded.times_approved,
                    times_rejected=excluded.times_rejected,
                    times_refined=excluded.times_refined,
                    avg_engagement=excluded.avg_engagement,
                    best_post_id=excluded.best_post_id,
                    last_used=excluded.last_used
            """, (norm, s["gen"], s["approved"], s["rejected"], s["refined"],
                  avg_eng, best_post, s["last_used"]))
        await db.commit()
        logger.info(f"[learner] aggregated {len(stats)} topics")


async def extract_feedback_themes():
    """Scan refinement_log, count keyword themes, update feedback_themes table"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT feedback, created_at FROM refinement_log"
        )
        rows = await cursor.fetchall()

        theme_counter = Counter()
        theme_examples: dict[str, str] = {}
        theme_first: dict[str, str] = {}
        theme_last: dict[str, str] = {}

        for feedback, created_at in rows:
            if not feedback:
                continue
            text_lower = feedback.lower()
            matched = False
            for keyword, suggested in FEEDBACK_KEYWORDS.items():
                if keyword in text_lower:
                    theme_counter[keyword] += 1
                    matched = True
                    if keyword not in theme_examples:
                        theme_examples[keyword] = feedback[:100]
                    if keyword not in theme_first or created_at < theme_first[keyword]:
                        theme_first[keyword] = created_at
                    if keyword not in theme_last or created_at > theme_last[keyword]:
                        theme_last[keyword] = created_at
            if not matched:
                # Not recognized — still track as generic
                continue

        for theme, count in theme_counter.items():
            await db.execute("""
                INSERT INTO feedback_themes
                (theme, occurrences, example_feedback, first_seen, last_seen, suggested_rule)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(theme) DO UPDATE SET
                    occurrences=excluded.occurrences,
                    example_feedback=COALESCE(excluded.example_feedback, example_feedback),
                    first_seen=COALESCE(feedback_themes.first_seen, excluded.first_seen),
                    last_seen=excluded.last_seen,
                    suggested_rule=excluded.suggested_rule
            """, (theme, count, theme_examples.get(theme),
                  theme_first.get(theme), theme_last.get(theme),
                  FEEDBACK_KEYWORDS.get(theme, "")))
        await db.commit()
        logger.info(f"[learner] extracted {len(theme_counter)} feedback themes")


async def best_posting_hours() -> list[dict]:
    """Top 5 hours by avg engagement_score"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT hour_of_day, AVG(engagement_score) as avg_eng, COUNT(*) as n
            FROM post_engagement
            WHERE engagement_score > 0
            GROUP BY hour_of_day
            ORDER BY avg_eng DESC
            LIMIT 5
        """)
        rows = await cursor.fetchall()
        return [{"hour": r[0], "avg_engagement": r[1], "n_posts": r[2]} for r in rows]


async def get_top_topics(limit: int = 10) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT topic_normalized, times_generated, times_approved, times_rejected,
                   times_refined, avg_engagement, last_used
            FROM topic_stats
            ORDER BY avg_engagement DESC, times_approved DESC
            LIMIT ?
        """, (limit,))
        rows = await cursor.fetchall()
        return [
            {
                "topic": r[0], "generated": r[1], "approved": r[2],
                "rejected": r[3], "refined": r[4], "avg_engagement": r[5],
                "last_used": r[6]
            }
            for r in rows
        ]


async def get_pending_rule_suggestions(min_occurrences: int = 5) -> list[dict]:
    """Themes with enough evidence to suggest as a rule"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT theme, occurrences, example_feedback, suggested_rule
            FROM feedback_themes
            WHERE occurrences >= ? AND auto_accepted = 0 AND suggested_rule != ''
            ORDER BY occurrences DESC
        """, (min_occurrences,))
        rows = await cursor.fetchall()
        return [
            {
                "theme": r[0], "occurrences": r[1],
                "example": r[2], "suggested_rule": r[3]
            }
            for r in rows
        ]


async def mark_theme_accepted(theme: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE feedback_themes SET auto_accepted = 1 WHERE theme = ?",
            (theme,)
        )
        await db.commit()


async def get_all_themes() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT theme, occurrences, example_feedback, suggested_rule, auto_accepted
            FROM feedback_themes
            ORDER BY occurrences DESC
        """)
        rows = await cursor.fetchall()
        return [
            {
                "theme": r[0], "occurrences": r[1], "example": r[2],
                "suggested_rule": r[3], "auto_accepted": bool(r[4])
            }
            for r in rows
        ]


async def get_engagement_trend(days: int = 7) -> dict:
    """Compare last 3 days vs previous 4 days engagement"""
    async with aiosqlite.connect(DB_PATH) as db:
        recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        older_cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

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

        trend = "up" if recent > older else "down" if recent < older else "flat"
        return {"recent_avg": recent, "older_avg": older, "trend": trend}


async def run_daily_analysis():
    """Main entry: runs learner pipeline"""
    logger.info("[learner] running daily analysis...")
    try:
        await aggregate_topic_stats()
        await extract_feedback_themes()
        logger.info("[learner] daily analysis complete")
    except Exception as e:
        logger.error(f"[learner] analysis failed: {e}")
