import os
import json
import uuid
import random
import logging
import asyncio
import aiosqlite
from datetime import datetime, timedelta
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import BaseModel
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

import httpx
from gemini_client import generate_post, generate_reply
from threads_client import create_post, get_replies_to_me, create_thread_chain, has_own_reply_to
import x_client
import autonomous
import style_learner
import ideas as ideas_module
import preferences as prefs_module
import memory as memory_module
import learner as learner_module
import diary as diary_module
import engagement_tracker
import muhasabah
import engage_new
import config as cfg_module
import links as links_module

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── Config ──────────────────────────────────────────────
from tz import MY_TZ
TZ = MY_TZ  # APScheduler accepts datetime.timezone / ZoneInfo
POST_TIMES = os.getenv("POST_TIMES", "09:00,13:00,20:00").split(",")
DB_PATH = "/app/data/posts.db"

# Identity
THREADS_USERNAME = os.getenv("THREADS_USERNAME", "")
X_USERNAME = os.getenv("X_USERNAME", "")

# Telegram notification
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")


async def notify_telegram(text: str):
    """Send post-action notification to Telegram (no approval flow)"""
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "Markdown"}
            )
    except Exception as e:
        logger.error(f"Telegram notify failed: {e}")

# Draft store (in-memory, short-lived)
drafts: dict = {}

scheduler = AsyncIOScheduler(timezone=TZ)
auto_post_enabled = True


# ── Database ────────────────────────────────────────────
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS posts (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                post_type TEXT NOT NULL,  -- 'auto', 'manual', 'reply'
                topic TEXT,
                threads_post_id TEXT,
                x_post_id TEXT,
                reply_to_user TEXT,
                created_at TEXT NOT NULL
            )
        """)
        # Migration: add x_post_id column if missing (existing DBs)
        try:
            await db.execute("ALTER TABLE posts ADD COLUMN x_post_id TEXT")
            await db.commit()
        except Exception:
            pass  # column already exists
        await db.execute("""
            CREATE TABLE IF NOT EXISTS replied_to (
                threads_reply_id TEXT PRIMARY KEY,
                replied_at TEXT NOT NULL
            )
        """)
        await db.commit()


async def save_post(content, post_type, topic=None,
                    threads_post_id=None, x_post_id=None, reply_to_user=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO posts
               (id, content, post_type, topic, threads_post_id, x_post_id, reply_to_user, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), content, post_type, topic,
             threads_post_id, x_post_id, reply_to_user,
             datetime.now().isoformat())
        )
        await db.commit()


async def already_replied(reply_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT 1 FROM replied_to WHERE threads_reply_id = ?",
            (reply_id,)
        )
        return await cursor.fetchone() is not None


async def mark_replied(reply_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO replied_to VALUES (?, ?)",
            (reply_id, datetime.now().isoformat())
        )
        await db.commit()


async def _get_x_post_id(threads_post_id: str) -> str | None:
    """Look up the X tweet_id for a given Threads post_id from the posts table."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT x_post_id FROM posts WHERE threads_post_id = ? AND x_post_id IS NOT NULL",
            (threads_post_id,)
        )
        row = await cursor.fetchone()
        return row[0] if row else None


async def _get_post_content_by_x_id(x_post_id: str) -> str | None:
    """Look up post content for a given X tweet_id (for reply context)."""
    if not x_post_id:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT content FROM posts WHERE x_post_id = ?", (x_post_id,)
        )
        row = await cursor.fetchone()
        return row[0] if row else None


def _x_link(tweet_id: str) -> str:
    """Build clickable X post URL."""
    if X_USERNAME and tweet_id:
        return f"https://x.com/{X_USERNAME}/status/{tweet_id}"
    return ""


async def _x_cross_post(content, is_chain: bool) -> dict:
    """Cross-post to X/Twitter if enabled. Returns x result or None."""
    if not cfg_module.get_sync("x_post_enabled", 1):
        return None
    try:
        if is_chain:
            return await x_client.create_tweet_chain(content)
        else:
            return await x_client.create_tweet(content)
    except Exception as e:
        logger.error(f"[x_cross] failed: {e}")
        return {"success": False, "error": str(e)}


# ── Random tick scheduling ─────────────────────────────
def schedule_next_tick():
    """Schedule next autonomous_tick at a random time 50-90 minutes from now,
    with additional random seconds for extra unpredictability."""
    delay_minutes = random.randint(50, 90)
    delay_seconds = random.randint(0, 59)
    next_run = datetime.now(TZ) + timedelta(minutes=delay_minutes, seconds=delay_seconds)
    scheduler.add_job(
        autonomous_tick,
        DateTrigger(run_date=next_run, timezone=TZ),
        id="autonomous_tick",
        replace_existing=True,
    )
    logger.info(f"[autonomous] next tick scheduled at {next_run.strftime('%H:%M:%S')} (~{delay_minutes}m{delay_seconds}s from now)")


# ── Autonomous brain tick (random interval) ───────────────
async def autonomous_tick():
    """
    Autonomous decision loop:
    1. Decide if post new Thread
    2. Decide if scan/reply to mentions on own posts
    3. Execute + notify Telegram
    """
    if not auto_post_enabled:
        logger.info("[autonomous] disabled, skipping tick")
        return

    # Lazy style refresh (will only refresh if >7 days stale)
    try:
        await style_learner.refresh_style_cache()
    except Exception as e:
        logger.warning(f"[style] refresh failed: {e}")

    status = await autonomous.get_status_summary()
    logger.info(f"[autonomous] tick: mood={status['mood']}, posts_today={status['posts_today']}, replies_today={status['replies_today']}")

    # ─── Decision 1: Post new Thread ───
    should_post, post_reason = await autonomous.should_post_now()
    logger.info(f"[autonomous] should_post={should_post} reason={post_reason}")

    if should_post:
        # Priority 1: Pop from ideas queue (user's pending ideas)
        idea = await ideas_module.pop_next()
        autonomous_ctx = None
        avoid_recent = None
        use_web_search = False
        use_threads_filter = False
        if idea:
            topic = idea["content"]
            long_form = idea["long_form"]
            source = f"idea #{idea['id']}"
            mood = "from_queue"
        else:
            # Priority 2: AI picks topic itself with day/time context
            mood = autonomous.get_current_mood()
            avoid_recent = await autonomous.get_recent_topics(limit=8)
            autonomous_ctx = autonomous.get_posting_context(mood)
            topic = None  # AI decides

            # ── Long-form decision: deterministic 3:1 short:long + mandatory late night ──
            # Late night (>= 22:00) before sleep — mandatory long post
            now_my = datetime.now(autonomous.TZ)
            is_late_night = now_my.hour >= 22
            long_reason = ""
            if is_late_night:
                long_form = True
                long_reason = "late_night_mandatory"
            else:
                # Maintain 3 short : 1 long ratio over the rolling window of last 3 autonomous posts.
                # If 0 of last 3 were long, force long this post (4th = long).
                recent_types = await autonomous.get_recent_autonomous_post_types(limit=3)
                long_in_recent = sum(1 for t in recent_types if t == "long")
                if len(recent_types) >= 3 and long_in_recent == 0:
                    long_form = True
                    long_reason = "ratio_4th"
                else:
                    long_form = False
                    long_reason = f"ratio_{long_in_recent}of{len(recent_types)}_recent_long"

            # Web search chance — read real trending topics (optional site:threads.com filter)
            ws_chance = cfg_module.get_sync("web_search_chance", 0.3)
            threads_filter_chance = cfg_module.get_sync("web_search_threads_filter_chance", 0.5)
            use_web_search = random.random() < ws_chance
            use_threads_filter = use_web_search and random.random() < threads_filter_chance
            source = f"mood:{mood}{'|long(' + long_reason + ')' if long_form else ''}{'|ws' if use_web_search else ''}{'|threads' if use_threads_filter else ''}"

        # Label for DB tracking (set after content generated for autonomous)
        topic_label = topic

        # Affiliate link injection for longposts (configurable frequency)
        affiliate_link = None
        if long_form:
            link_freq = cfg_module.get_sync("link_freq", 30)
            if link_freq > 0 and random.randint(1, 100) <= link_freq:
                affiliate_link = await links_module.get_random_pending()
                if affiliate_link:
                    source += f"|link#{affiliate_link['id']}"

        try:
            content = await generate_post(
                topic=topic,
                long_form=long_form,
                autonomous_context=autonomous_ctx,
                avoid_recent=avoid_recent,
                use_web_search=use_web_search,
                use_threads_filter=use_threads_filter,
                affiliate_link=affiliate_link,
            )

            # For autonomous posts, extract topic from generated content
            if not topic_label:
                snippet = content[0] if isinstance(content, list) else content
                topic_label = snippet[:80].replace("\n", " ").strip()

            # Memory: log generation attempt for autonomous post
            auto_draft_id = f"auto_{uuid.uuid4().hex[:8]}"
            mem_source = "idea_queue" if source.startswith("idea") else "autonomous_mood"
            await memory_module.log_generation(
                draft_id=auto_draft_id, topic=topic_label, long_form=long_form,
                content=content, source=mem_source
            )

            # Calculate engagement target upfront
            try:
                target = await muhasabah.calculate_target()
            except Exception:
                target = 5.0

            if isinstance(content, list):
                # Thread chain
                chain = await create_thread_chain(content)
                x_result = await _x_cross_post(content, is_chain=True)
                x_ids = x_result.get("tweet_ids", []) if x_result and x_result.get("success") else []
                for i, (text, pid) in enumerate(zip(content, chain["post_ids"])):
                    await save_post(
                        content=text, post_type="auto",
                        topic=f"{topic_label[:80]} [chain {i+1}/{len(content)}]",
                        threads_post_id=pid,
                        x_post_id=x_ids[i] if i < len(x_ids) else None
                    )
                # Memory: approved + log published
                await memory_module.update_action(auto_draft_id, "approved")
                await memory_module.log_published(
                    threads_post_id=chain["root_post_id"], topic=topic_label,
                    content="\n\n".join(content), is_chain=True, mood=mood
                )
                # Set engagement target for this post
                try:
                    await muhasabah.set_post_target(chain["root_post_id"], target)
                except Exception as e:
                    logger.warning(f"[muhasabah] target set failed: {e}")
                threads_link = chain.get("root_permalink") or f"https://www.threads.net/@{THREADS_USERNAME}/post/{chain['root_post_id']}"
                x_ok = x_result and x_result.get("success")
                x_link = _x_link(x_result.get("root_tweet_id", "")) if x_ok else ""
                x_line = f"X: {x_link}" if x_ok else f"X: {'skipped' if not x_result else x_result.get('error', 'failed')}"
                # Mark affiliate link as done if used
                if affiliate_link:
                    await links_module.mark_done(affiliate_link["id"])
                    logger.info(f"[autonomous] affiliate link #{affiliate_link['id']} marked done")
                logger.info(f"[autonomous] chain posted ({chain['parts_count']} parts) from {source} | {x_line}")
                link_note = f"\n🔗 Affiliate link #{affiliate_link['id']} embedded" if affiliate_link else ""
                await notify_telegram(
                    f"*Auto-Posted Thread* ({source}, {chain['parts_count']} parts)\n_{topic_label[:100]}_\n\n"
                    f"Threads: {threads_link}\n"
                    f"{x_line}{link_note}\nTarget: {target:.1f}"
                )
            else:
                result = await create_post(content)
                x_result = await _x_cross_post(content, is_chain=False)
                x_post_id = x_result.get("tweet_id") if x_result and x_result.get("success") else None
                await save_post(
                    content=content, post_type="auto", topic=topic_label[:120],
                    threads_post_id=result.get("post_id"),
                    x_post_id=x_post_id
                )
                # Memory: approved + log published
                await memory_module.update_action(auto_draft_id, "approved")
                await memory_module.log_published(
                    threads_post_id=result.get("post_id"), topic=topic_label,
                    content=content, is_chain=False, mood=mood
                )
                # Set engagement target for this post
                try:
                    await muhasabah.set_post_target(result.get("post_id"), target)
                except Exception as e:
                    logger.warning(f"[muhasabah] target set failed: {e}")
                threads_link = result.get("permalink") or f"https://www.threads.net/@{THREADS_USERNAME}/post/{result.get('post_id')}"
                x_link = _x_link(x_post_id) if x_post_id else ""
                x_line = f"X: {x_link}" if x_post_id else f"X: {'skipped' if not x_result else x_result.get('error', 'failed')}"
                logger.info(f"[autonomous] posted from {source}: {content[:60]}... | {x_line}")
                await notify_telegram(
                    f"*Auto-Posted* ({source})\n_{topic_label[:100]}_\n\n{content}\n\n"
                    f"Threads: {threads_link}\n"
                    f"{x_line}\nTarget: {target:.1f}"
                )
        except Exception as e:
            logger.error(f"[autonomous] post failed: {e}")
            await notify_telegram(f"Auto-post error: {e}")

    # Auto-reply to repeat-repliers DISABLED.
    # "Engage new" runs separately as its own scheduled job.

    # Schedule next tick at random interval (50-90 min + random seconds)
    schedule_next_tick()


async def engage_new_repliers():
    """Scheduled: scan ALL replies on bot's posts AND on reply chains.
    Bot replies to every replier (not just first-time). Per-reply dedup via
    already_replied(reply_id) ensures no double-reply on the same message.
    Conversation chains grow naturally as long as users keep engaging.

    Resilience: per-reply try/except so Gemini 429 (or any other failure) on
    one reply does not kill the whole scheduled batch. Failed replies are
    NOT marked replied, so they get retried on the next scheduled run.
    """
    if not auto_post_enabled:
        return
    try:
        incoming = await get_replies_to_me()
    except Exception as e:
        logger.error(f"[engage_new] fetch_incoming failed: {e}")
        return
    own_username = os.getenv("THREADS_USERNAME", "")
    engaged = 0
    for reply in incoming:
        try:
            if await already_replied(reply["id"]):
                # Still record the username (for known_repliers tracking)
                if reply.get("username") and reply.get("username") != own_username:
                    await engage_new.record_replier(reply["username"])
                continue
            username = reply.get("username")
            if not username or username == own_username:
                await mark_replied(reply["id"])
                continue

            # Skip if owner already replied manually to this reply
            if await has_own_reply_to(reply["id"], own_username):
                await engage_new.record_replier(username, bot_replied=False)
                await mark_replied(reply["id"])
                logger.info(f"[engage_new] skip @{username}: owner_replied_manually")
                continue

            # Check if we should engage this new replier
            should, reason = await engage_new.should_engage_new_replier(username)

            if not should:
                # Record them so they're no longer "first-time"
                await engage_new.record_replier(username, bot_replied=False)
                await mark_replied(reply["id"])
                logger.info(f"[engage_new] skip @{username}: {reason}")
                continue

            # Generate reply (per-reply try so Gemini 429 does not kill batch)
            try:
                response = await generate_reply(
                    original_post=reply["text"],
                    original_author=username,
                    thread_context=reply.get("parent_post_text")
                )
            except Exception as gen_err:
                err_str = str(gen_err)
                tag = "gemini_429" if "429" in err_str else "gemini_error"
                logger.warning(f"[engage_new] {tag} for @{username}: {err_str[:120]} (will retry next run)")
                # DO NOT mark_replied — leave it for next scheduled run
                if "429" in err_str:
                    await asyncio.sleep(5)
                continue

            try:
                result = await create_post(text=response, reply_to_id=reply["id"])
            except Exception as post_err:
                logger.warning(f"[engage_new] threads_post_failed for @{username}: {post_err}")
                continue

            await mark_replied(reply["id"])
            await engage_new.record_replier(username, bot_replied=True)
            await save_post(
                content=response, post_type="reply",
                reply_to_user=username,
                threads_post_id=result.get("post_id"),
            )
            engaged += 1
            threads_reply_link = result.get("permalink") or ""
            await notify_telegram(
                f"*\[Threads] Engaged new user* @{username}\n"
                f"_Their reply_: {reply['text'][:100]}\n"
                f"_Bot reply_: {response}\n"
                f"Threads: {threads_reply_link}"
            )
            await asyncio.sleep(5)
        except Exception as inner_err:
            # Catch-all per reply so one bad reply does not kill scheduled batch
            logger.error(f"[engage_new] unexpected error for reply {reply.get('id')}: {inner_err}")
            continue
    if engaged:
        logger.info(f"[engage_new] replied to {engaged} new users")


async def engage_new_x_repliers():
    """Scheduled: scan X mentions/replies, reply to new repliers on X only."""
    if not auto_post_enabled:
        return
    if not cfg_module.get_sync("x_post_enabled", 1):
        return
    try:
        mentions = await x_client.get_mentions()
        x_user_id = await x_client.get_my_user_id()
        if not mentions or not x_user_id:
            return

        engaged = 0
        for mention in mentions:
            # Only process replies to our tweets (not random @mentions)
            if mention.get("in_reply_to_user_id") != x_user_id:
                continue

            x_reply_key = f"x:{mention['id']}"
            if await already_replied(x_reply_key):
                username = mention.get("username")
                if username and username.lower() != X_USERNAME.lower():
                    await engage_new.record_replier(username)
                continue

            username = mention.get("username")
            if not username or username.lower() == X_USERNAME.lower():
                await mark_replied(x_reply_key)
                continue

            should, reason = await engage_new.should_engage_new_replier(username)
            if not should:
                await engage_new.record_replier(username, bot_replied=False)
                await mark_replied(x_reply_key)
                logger.info(f"[engage_new_x] skip @{username}: {reason}")
                continue

            # Get parent post context from our DB
            parent_text = await _get_post_content_by_x_id(mention.get("conversation_id"))

            response = await generate_reply(
                original_post=mention["text"],
                original_author=username,
                thread_context=parent_text,
            )

            x_res = await x_client.create_tweet(response, reply_to_id=mention["id"])
            if not x_res.get("success"):
                logger.error(f"[engage_new_x] reply failed: {x_res.get('error')}")
                continue

            await mark_replied(x_reply_key)
            await engage_new.record_replier(username, bot_replied=True)
            await save_post(
                content=response, post_type="reply",
                reply_to_user=username,
                x_post_id=x_res["tweet_id"],
            )
            engaged += 1
            x_reply_link = _x_link(x_res["tweet_id"])
            await notify_telegram(
                f"*\[X] Engaged new user* @{username}\n"
                f"_Their reply_: {mention['text'][:100]}\n"
                f"_Bot reply_: {response}\n"
                f"X: {x_reply_link}"
            )
            await asyncio.sleep(5)

        if engaged:
            logger.info(f"[engage_new_x] replied to {engaged} new users on X")
    except Exception as e:
        logger.error(f"[engage_new_x] scan failed: {e}")


async def _scheduled_muhasabah():
    """Scheduled daily muhasabah: run reflection + notify Telegram with report."""
    try:
        report = await muhasabah.run_muhasabah(days=3)
        if report["status"] == "skip":
            logger.info("[muhasabah] skipped: no engagement data")
            return
        if report["status"] == "error":
            logger.error(f"[muhasabah] failed: {report['reason']}")
            return

        ach = report["achievement"]
        hit_rate = (ach["hit_target"] / ach["total"] * 100) if ach["total"] > 0 else 0
        tg_msg = (
            f"*Muhasabah Report*\n"
            f"Posts analyzed: {report['posts_analyzed']}\n"
            f"Target hit rate: {ach['hit_target']}/{ach['total']} ({hit_rate:.0f}%)\n"
            f"Avg score: {ach['avg_score']} (target: {ach['avg_target']})\n"
            f"Next target: {report['current_target']}\n"
            f"Lessons extracted: {report['lessons_extracted']}\n\n"
            f"_{report['analysis'][:500]}_"
        )
        await notify_telegram(tg_msg)
    except Exception as e:
        logger.error(f"[muhasabah] scheduled run failed: {e}")


# ── Lifespan ──────────────��─────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await ideas_module.init_table()
    await prefs_module.init_table()
    await memory_module.init_tables()
    await engage_new.init_table()
    await cfg_module.init_table()
    await links_module.init_table()

    # Prime style cache on startup (load community voice samples + own posts)
    try:
        await style_learner.refresh_style_cache()
    except Exception as e:
        logger.warning(f"[style] initial refresh failed: {e}")

    # Autonomous tick: first run 1-5 min after startup, then self-reschedules randomly
    first_delay = random.randint(60, 300)  # 1-5 min after boot
    first_run = datetime.now(TZ) + timedelta(seconds=first_delay)
    scheduler.add_job(
        autonomous_tick,
        DateTrigger(run_date=first_run, timezone=TZ),
        id="autonomous_tick",
        replace_existing=True,
    )
    logger.info(f"[autonomous] first tick at {first_run.strftime('%H:%M:%S')} ({first_delay}s after boot), then random 50-90min intervals")

    # Daily learner: pattern recognition at 01:00
    scheduler.add_job(
        learner_module.run_daily_analysis,
        CronTrigger(hour=1, minute=0, timezone=TZ),
        id="daily_learner",
        replace_existing=True
    )
    logger.info("[learner] daily analysis scheduled at 01:00 MY")

    # Daily muhasabah: self-reflection at 02:00 (after learner + engagement refresh)
    scheduler.add_job(
        _scheduled_muhasabah,
        CronTrigger(hour=2, minute=0, timezone=TZ),
        id="daily_muhasabah",
        replace_existing=True
    )
    logger.info("[muhasabah] daily self-reflection scheduled at 02:00 MY")

    # Daily diary: structured summary at 23:55
    scheduler.add_job(
        diary_module.save_daily_summary,
        CronTrigger(hour=23, minute=55, timezone=TZ),
        id="daily_diary",
        replace_existing=True
    )
    logger.info("[diary] daily summary scheduled at 23:55 MY")

    # Engagement refresh: every 6 hours
    scheduler.add_job(
        engagement_tracker.refresh_recent_posts,
        CronTrigger(hour="*/6", minute=30, timezone=TZ),
        id="engagement_refresh",
        replace_existing=True
    )
    logger.info("[engagement] refresh scheduled every 6 hours at :30")

    # Engage repliers: every 2 hours during active hours (8x/day)
    engage_minute = random.randint(10, 50)
    scheduler.add_job(
        engage_new_repliers,
        CronTrigger(hour="8,10,12,14,16,18,20,22", minute=engage_minute, timezone=TZ),
        id="engage_new",
        replace_existing=True
    )
    logger.info(f"[engage_new] Threads scheduled 8x/day at :{engage_minute:02d}")

    # Engage X repliers: same schedule, offset by 5 min to avoid overlap
    x_engage_minute = (engage_minute + 5) % 60
    scheduler.add_job(
        engage_new_x_repliers,
        CronTrigger(hour="8,10,12,14,16,18,20,22", minute=x_engage_minute, timezone=TZ),
        id="engage_new_x",
        replace_existing=True
    )
    logger.info(f"[engage_new_x] X scheduled 8x/day at :{x_engage_minute:02d}")

    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(lifespan=lifespan)


# ── Models ──────────────────────────────────────────────
class GenerateRequest(BaseModel):
    mode: str = "telegram_request"
    topic: str | None = None
    long_form: bool = False


class PublishRequest(BaseModel):
    draft_id: str


class ScheduleRequest(BaseModel):
    enabled: bool


# ── API Endpoints ───────────────────────────────────────

@app.post("/generate")
async def generate(req: GenerateRequest):
    """Generate a draft post (preview before publishing). Long-form returns thread chain."""
    topic = req.topic
    autonomous_ctx = None
    if not topic:
        # No topic given — AI picks itself with current context
        mood = autonomous.get_current_mood()
        autonomous_ctx = autonomous.get_posting_context(mood)

    result = await generate_post(
        topic=topic,
        long_form=req.long_form,
        autonomous_context=autonomous_ctx,
    )
    draft_id = str(uuid.uuid4())[:8]

    is_chain = isinstance(result, list)
    content_preview = (
        "\n\n━━━━━━━━━━\n\n".join(result)
        if is_chain else result
    )

    drafts[draft_id] = {
        "content": result,  # str OR list[str]
        "is_chain": is_chain,
        "topic": topic,
        "long_form": req.long_form,
        "created_at": datetime.now().isoformat()
    }

    # Track generation
    source = "manual" if req.mode == "telegram_request" else req.mode
    await memory_module.log_generation(
        draft_id=draft_id, topic=topic, long_form=req.long_form,
        content=result, source=source
    )

    # Cleanup old drafts (> 1 hour) and mark expired in DB
    cutoff = datetime.now() - timedelta(hours=1)
    expired = [
        k for k, v in drafts.items()
        if datetime.fromisoformat(v["created_at"]) < cutoff
    ]
    for k in expired:
        try:
            await memory_module.update_action(k, "expired")
        except Exception:
            pass
        del drafts[k]

    return {
        "draft_id": draft_id,
        "content": content_preview,
        "is_chain": is_chain,
        "parts_count": len(result) if is_chain else 1,
        "topic": topic
    }


@app.post("/publish")
async def publish(req: PublishRequest):
    """Publish a previously generated draft (single post or thread chain)"""
    draft = drafts.get(req.draft_id)
    if not draft:
        return {"success": False, "error": "Draft not found or expired"}

    try:
        if draft.get("is_chain"):
            # Publish thread chain
            parts = draft["content"]
            chain_result = await create_thread_chain(parts)
            x_result = await _x_cross_post(parts, is_chain=True)
            x_ids = x_result.get("tweet_ids", []) if x_result and x_result.get("success") else []
            # Save each part to DB
            for i, (text, pid) in enumerate(zip(parts, chain_result["post_ids"])):
                await save_post(
                    content=text,
                    post_type="manual",
                    topic=f"{draft.get('topic','')} [chain {i+1}/{len(parts)}]",
                    threads_post_id=pid,
                    x_post_id=x_ids[i] if i < len(x_ids) else None
                )
            # Memory: track published root + mark approved
            await memory_module.update_action(req.draft_id, "approved")
            await memory_module.log_published(
                threads_post_id=chain_result["root_post_id"],
                topic=draft.get("topic"),
                content="\n\n".join(parts),
                is_chain=True
            )
            # Set engagement target
            try:
                target = await muhasabah.calculate_target()
                await muhasabah.set_post_target(chain_result["root_post_id"], target)
            except Exception as e:
                logger.warning(f"[muhasabah] target set failed: {e}")
            x_ok = x_result and x_result.get("success")
            x_link = _x_link(x_result.get("root_tweet_id", "")) if x_ok else ""
            x_status = f"X: {x_link}" if x_ok else f"X: {'skipped' if not x_result else x_result.get('error', 'failed')}"
            threads_link = chain_result.get("root_permalink") or f"https://www.threads.net/@{THREADS_USERNAME}/post/{chain_result['root_post_id']}"
            del drafts[req.draft_id]
            return {
                "success": True,
                "content": f"Chain ({chain_result['parts_count']} parts)",
                "post_id": chain_result["root_post_id"],
                "post_ids": chain_result["post_ids"],
                "permalink": threads_link,
                "x_status": x_status
            }
        else:
            # Single post
            result = await create_post(draft["content"])
            x_result = await _x_cross_post(draft["content"], is_chain=False)
            x_post_id = x_result.get("tweet_id") if x_result and x_result.get("success") else None
            await save_post(
                content=draft["content"],
                post_type="manual",
                topic=draft.get("topic"),
                threads_post_id=result.get("post_id"),
                x_post_id=x_post_id
            )
            # Memory: track approval + publish
            await memory_module.update_action(req.draft_id, "approved")
            await memory_module.log_published(
                threads_post_id=result.get("post_id"),
                topic=draft.get("topic"),
                content=draft["content"],
                is_chain=False
            )
            # Set engagement target
            try:
                target = await muhasabah.calculate_target()
                await muhasabah.set_post_target(result.get("post_id"), target)
            except Exception as e:
                logger.warning(f"[muhasabah] target set failed: {e}")
            x_ok = x_result and x_result.get("success")
            x_link = _x_link(x_post_id) if x_ok else ""
            x_status = f"X: {x_link}" if x_ok else f"X: {'skipped' if not x_result else x_result.get('error', 'failed')}"
            threads_link = result.get("permalink") or f"https://www.threads.net/@{THREADS_USERNAME}/post/{result.get('post_id')}"
            del drafts[req.draft_id]
            return {"success": True, "content": draft["content"],
                    "post_id": result.get("post_id"),
                    "permalink": threads_link,
                    "x_status": x_status}
    except Exception as e:
        logger.error(f"[publish] failed: {e}")
        return {"success": False, "error": str(e)}


@app.post("/auto_reply")
async def auto_reply():
    """Manual trigger: check for new replies on bot's posts and respond.
    Uses same guards as scheduled engage_new_repliers:
    - skip own username
    - skip if already replied (per-reply dedup)
    - skip if owner replied manually
    - respect daily rate limit via should_engage_new_replier
    - record_replier for analytics

    Resilience: per-reply try/except so one Gemini 429 (or any failure)
    does not kill the whole batch. Failed replies are NOT marked replied,
    so they will be retried on the next scheduled run.
    """
    replies_sent = []
    skipped = []
    failed = []
    own_username = os.getenv("THREADS_USERNAME", "")

    try:
        incoming = await get_replies_to_me()
    except Exception as e:
        logger.error(f"[auto_reply] failed to fetch incoming: {e}")
        return {"error": f"fetch_incoming: {e}", "replies": [], "skipped": [], "failed": []}

    for reply in incoming:
        reply_id = reply["id"]
        username = reply.get("username") or ""

        try:
            # Skip if already replied (per-reply dedup)
            if await already_replied(reply_id):
                if username and username != own_username:
                    await engage_new.record_replier(username)
                continue

            # Skip own username
            if not username or username == own_username:
                await mark_replied(reply_id)
                continue

            # Skip if owner replied manually
            if await has_own_reply_to(reply_id, own_username):
                await engage_new.record_replier(username, bot_replied=False)
                await mark_replied(reply_id)
                skipped.append({"user": username, "reason": "owner_replied"})
                continue

            # Rate limit + skip prob check
            should, reason = await engage_new.should_engage_new_replier(username)
            if not should:
                await engage_new.record_replier(username, bot_replied=False)
                await mark_replied(reply_id)
                skipped.append({"user": username, "reason": reason})
                continue

            # Generate + post reply (per-reply try so 429 on one does not kill batch)
            try:
                response_text = await generate_reply(
                    original_post=reply["text"],
                    original_author=username,
                    thread_context=reply.get("parent_post_text")
                )
            except Exception as gen_err:
                # Gemini failure (429, timeout, etc) — DO NOT mark_replied so it retries next run
                err_str = str(gen_err)
                short_reason = "gemini_429" if "429" in err_str else "gemini_error"
                logger.warning(f"[auto_reply] {short_reason} for @{username}: {err_str[:120]}")
                failed.append({"user": username, "reason": short_reason})
                # Pause briefly on 429 to let rate limit recover before next iteration
                if "429" in err_str:
                    await asyncio.sleep(5)
                continue

            try:
                result = await create_post(text=response_text, reply_to_id=reply_id)
            except Exception as post_err:
                logger.warning(f"[auto_reply] threads_post_failed for @{username}: {post_err}")
                failed.append({"user": username, "reason": f"threads_post: {str(post_err)[:60]}"})
                continue

            await mark_replied(reply_id)
            await engage_new.record_replier(username, bot_replied=True)
            await save_post(
                content=response_text,
                post_type="reply",
                reply_to_user=username,
                threads_post_id=result.get("post_id")
            )

            replies_sent.append({
                "to_user": username,
                "content": response_text,
                "reply_to": reply["text"][:80],
                "permalink": result.get("permalink", ""),
            })

            # Small delay between replies
            await asyncio.sleep(3)

        except Exception as inner_err:
            # Catch-all per reply so one bad reply does not kill entire batch
            logger.error(f"[auto_reply] unexpected error for reply {reply_id}: {inner_err}")
            failed.append({"user": username or "?", "reason": f"unexpected: {str(inner_err)[:60]}"})
            continue

    return {"replies": replies_sent, "skipped": skipped, "failed": failed}


@app.post("/schedule")
async def toggle_schedule(req: ScheduleRequest):
    global auto_post_enabled
    auto_post_enabled = req.enabled
    return {"enabled": auto_post_enabled}


@app.post("/tick")
async def manual_tick():
    """Manually trigger autonomous tick (for testing)"""
    await autonomous_tick()
    return {"triggered": True}


class IdeaRequest(BaseModel):
    content: str
    long_form: bool = False


class IdeaDeleteRequest(BaseModel):
    id: int


class RuleRequest(BaseModel):
    rule: str


class RuleDeleteRequest(BaseModel):
    id: int


@app.post("/rules")
async def add_rule(req: RuleRequest):
    rule_id = await prefs_module.add_rule(req.rule)
    return {"id": rule_id}


@app.get("/rules")
async def list_rules():
    items = await prefs_module.list_active()
    return {"count": len(items), "rules": items}


@app.post("/rules/delete")
async def delete_rule(req: RuleDeleteRequest):
    deleted = await prefs_module.remove_rule(req.id)
    return {"deleted": deleted}


@app.post("/ideas")
async def add_idea(req: IdeaRequest):
    """Add idea/topic/instruction to queue"""
    idea_id = await ideas_module.add_idea(req.content, req.long_form)
    count = await ideas_module.pending_count()
    return {"id": idea_id, "pending_count": count}


@app.get("/ideas")
async def list_ideas():
    """List pending ideas"""
    items = await ideas_module.list_pending()
    return {"count": len(items), "ideas": items}


@app.post("/ideas/delete")
async def delete_idea(req: IdeaDeleteRequest):
    """Remove idea from queue"""
    deleted = await ideas_module.delete_idea(req.id)
    return {"deleted": deleted}


class RegenRequest(BaseModel):
    draft_id: str
    feedback: str | None = None


class TrackActionRequest(BaseModel):
    draft_id: str
    action: str  # 'rejected', 'expired', etc.


@app.post("/track_action")
async def track_action(req: TrackActionRequest):
    """Log user action on a draft (called from bot on reject/etc)"""
    await memory_module.update_action(req.draft_id, req.action)
    return {"ok": True}


@app.get("/memory/stats")
async def memory_stats():
    """Quick stats for /memory command"""
    return await memory_module.get_memory_stats()


@app.get("/memory/analytics")
async def memory_analytics():
    """Top topics, best hours, approval rate"""
    top_topics = await learner_module.get_top_topics(limit=5)
    best_hours = await learner_module.best_posting_hours()
    stats = await memory_module.get_memory_stats()
    trend = await learner_module.get_engagement_trend()
    return {
        "top_topics": top_topics,
        "best_hours": best_hours,
        "overall": stats,
        "engagement_trend": trend,
    }


@app.get("/memory/feedback_themes")
async def memory_feedback_themes():
    themes = await learner_module.get_all_themes()
    return {"count": len(themes), "themes": themes}


@app.get("/memory/suggest_rules")
async def memory_suggest_rules():
    suggestions = await learner_module.get_pending_rule_suggestions(min_occurrences=5)
    return {"count": len(suggestions), "suggestions": suggestions}


class AcceptRuleRequest(BaseModel):
    theme: str


@app.post("/memory/accept_rule")
async def memory_accept_rule(req: AcceptRuleRequest):
    """Accept a suggested rule: add to preferences + mark theme as accepted"""
    suggestions = await learner_module.get_pending_rule_suggestions(min_occurrences=1)
    target = next((s for s in suggestions if s["theme"] == req.theme), None)
    if not target:
        return {"ok": False, "error": "theme_not_found"}
    await prefs_module.add_rule(target["suggested_rule"])
    await learner_module.mark_theme_accepted(req.theme)
    return {"ok": True, "rule": target["suggested_rule"]}


@app.post("/muhasabah")
async def muhasabah_trigger(days: int = 3):
    """Manually trigger muhasabah self-reflection"""
    report = await muhasabah.run_muhasabah(days=days)
    return report


@app.get("/muhasabah/lessons")
async def muhasabah_lessons():
    """List all active muhasabah lessons"""
    lessons = await muhasabah.get_active_lessons()
    return {"count": len(lessons), "lessons": lessons}


@app.get("/muhasabah/target")
async def muhasabah_target():
    """Get current engagement target + achievement stats"""
    target = await muhasabah.calculate_target()
    achievement = await muhasabah._get_target_achievement(days=7)
    return {"current_target": target, "achievement": achievement}


@app.post("/memory/run_analysis")
async def memory_run_analysis():
    """Manually trigger daily learner (for testing)"""
    await learner_module.run_daily_analysis()
    return {"ok": True}


@app.post("/engagement/refresh")
async def engagement_refresh(days: int = 7):
    """Refresh engagement metrics. days<=0 = ALL posts."""
    await engagement_tracker.refresh_recent_posts(days=days)
    return {"ok": True}


@app.post("/memory/backfill")
async def memory_backfill():
    """One-time: copy existing posts → post_engagement table"""
    result = await memory_module.backfill_from_posts()
    return result


@app.post("/memory/backfill_api")
async def memory_backfill_api():
    """One-time: pull all posts from Threads API → post_engagement"""
    result = await memory_module.backfill_from_threads_api()
    return result


@app.post("/engage_new/trigger")
async def engage_new_trigger():
    """Manually trigger engage-new-repliers scan (both platforms)"""
    await engage_new_repliers()
    await engage_new_x_repliers()
    return {"ok": True}


class ConfigSetRequest(BaseModel):
    key: str
    value: str


class ConfigResetRequest(BaseModel):
    key: str


@app.get("/config")
async def config_list():
    items = await cfg_module.get_all()
    return {"items": items, "meta": cfg_module.CONFIG_META}


@app.post("/config/set")
async def config_set(req: ConfigSetRequest):
    return await cfg_module.set_value(req.key, req.value)


@app.post("/config/reset")
async def config_reset(req: ConfigResetRequest):
    return await cfg_module.reset_key(req.key)


@app.post("/engage_new/seed_known")
async def engage_new_seed():
    """One-time: mark ALL current repliers as known (so only TRULY new get engaged)"""
    incoming = await get_replies_to_me()
    own_username = os.getenv("THREADS_USERNAME", "")
    seen = set()
    for reply in incoming:
        username = reply.get("username")
        if username and username != own_username:
            seen.add(username)
    for u in seen:
        await engage_new.record_replier(u, bot_replied=False)
    return {"seeded": len(seen), "usernames": list(seen)}


@app.get("/engagement/{post_id}")
async def engagement_single(post_id: str):
    """Fetch engagement for a single post on-demand"""
    return await engagement_tracker.fetch_single_post(post_id)


@app.get("/diary")
async def diary_today(date: str | None = None):
    """Get diary entry for today or specified date"""
    summary = await diary_module.get_diary_entry(date)
    return {"summary": summary}


@app.get("/diary/week")
async def diary_week():
    return {"summary": await diary_module.get_week_digest()}


@app.post("/diary/save")
async def diary_save():
    """Manually trigger diary save (for testing)"""
    summary = await diary_module.save_daily_summary()
    return {"summary": summary}


@app.post("/regen")
async def regen(req: RegenRequest):
    """Regenerate draft. Optional feedback to guide refinement."""
    draft = drafts.get(req.draft_id)
    if not draft:
        return {"error": "draft_not_found"}

    topic = draft.get("topic")
    long_form = draft.get("long_form", False)
    # Append feedback to topic as refinement instruction
    effective_topic = topic
    if req.feedback:
        prev_content = draft.get("content")
        if isinstance(prev_content, list):
            prev_content = "\n\n".join(prev_content)
        effective_topic = (
            f"{topic or 'general topic'}\n\n"
            f"--- REFINEMENT FEEDBACK (MUST apply) ---\n{req.feedback}\n\n"
            f"--- PREVIOUS DRAFT ---\n{prev_content}\n\n"
            f"Rewrite applying the feedback above. Don't copy paste the old draft, write fresh."
        )
    prev_content_snapshot = draft.get("content")
    result = await generate_post(topic=effective_topic, long_form=long_form)

    is_chain = isinstance(result, list)
    content_preview = (
        "\n\n━━━━━━━━━━\n\n".join(result)
        if is_chain else result
    )

    # Memory: log refinement with feedback (only if feedback provided)
    if req.feedback:
        await memory_module.log_refinement(
            draft_id=req.draft_id,
            original_topic=topic,
            feedback=req.feedback,
            previous_content=prev_content_snapshot,
            new_content=result
        )

    # Replace draft in-place (same draft_id)
    drafts[req.draft_id] = {
        "content": result,
        "is_chain": is_chain,
        "topic": topic,
        "long_form": long_form,
        "created_at": datetime.now().isoformat()
    }

    return {
        "draft_id": req.draft_id,
        "content": content_preview,
        "is_chain": is_chain,
        "parts_count": len(result) if is_chain else 1,
        "topic": topic,
        "long_form": long_form
    }


@app.post("/refresh_style")
async def refresh_style():
    """Force refresh style samples from Threads API"""
    data = await style_learner.refresh_style_cache(force=True)
    return {
        "cached_at": data["cached_at"],
        "sample_count": data["count"],
        "preview": data["samples"][:3]
    }


# ── Affiliate Links ────────────────────────────────────

class LinkRequest(BaseModel):
    link: str
    description: str


class LinkIdRequest(BaseModel):
    id: int


@app.post("/links")
async def add_link(req: LinkRequest):
    link_id = await links_module.add_link(req.link, req.description)
    return {"id": link_id}


@app.get("/links")
async def list_links():
    items = await links_module.list_all()
    return {"count": len(items), "links": items}


@app.post("/links/done")
async def mark_link_done(req: LinkIdRequest):
    await links_module.mark_done(req.id)
    return {"ok": True}


@app.post("/links/delete")
async def delete_link(req: LinkIdRequest):
    deleted = await links_module.delete_link(req.id)
    return {"deleted": deleted}


def _get_next_tick_time() -> str:
    """Get the scheduled time of the next autonomous tick."""
    job = scheduler.get_job("autonomous_tick")
    if job and job.next_run_time:
        return job.next_run_time.strftime("%H:%M:%S")
    return "not scheduled"


@app.get("/status")
async def status():
    summary = await autonomous.get_status_summary()
    should_post, post_reason = await autonomous.should_post_now()
    should_reply, reply_reason = await autonomous.should_reply_now()

    return {
        "posts_today": summary["posts_today"],
        "replies_today": summary["replies_today"],
        "mood": summary["mood"],
        "active_hours": summary["active_hours"],
        "would_post_now": f"{should_post} ({post_reason})",
        "would_reply_now": f"{should_reply} ({reply_reason})",
        "recent_topics": summary["recent_topics"],
        "next_post_time": _get_next_tick_time(),
        "auto_post_enabled": auto_post_enabled,
        "tokens_used": "check Google AI Studio dashboard"
    }
