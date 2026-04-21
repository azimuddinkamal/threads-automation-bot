"""
Style Learner — Pulls voice samples from scraped community samples + live Threads API.
Scraped samples in data/samples/ are the base; API fetch adds fresh posts from own account.
Caches merged samples locally, refreshes weekly.
"""
import os
import json
import httpx
import logging
import aiosqlite
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

ACCESS_TOKEN = os.getenv("THREADS_ACCESS_TOKEN")
USER_ID = os.getenv("THREADS_USER_ID")
CACHE_PATH = Path("/app/data/my_style_samples.json")
SAMPLES_DIR = Path("/app/data/samples")
DB_PATH = "/app/data/posts.db"
REFRESH_DAYS = 7
MAX_SAMPLES = 50  # increased — richer pool from scraped + API
MIN_POST_LENGTH = 20  # skip too-short posts
MAX_POST_LENGTH = 400  # skip too-long posts


async def fetch_own_posts() -> list[dict]:
    """Fetch own Threads posts via API"""
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(
            f"https://graph.threads.net/v1.0/{USER_ID}/threads",
            params={
                "fields": "id,text,timestamp,is_reply,media_type",
                "limit": 50,
                "access_token": ACCESS_TOKEN,
            }
        )
        r.raise_for_status()
        return r.json().get("data", [])


def _filter_text(text: str) -> bool:
    """Check if a post text passes quality filters for style learning."""
    if not text:
        return False
    if len(text) < MIN_POST_LENGTH or len(text) > MAX_POST_LENGTH:
        return False
    if "http://" in text or "https://" in text:
        return False
    if "Join Threads to share" in text:
        return False
    return True


def load_file_samples() -> list[str]:
    """Load scraped samples from data/samples/ JSON files."""
    samples = []
    if not SAMPLES_DIR.exists():
        return samples
    for f in SAMPLES_DIR.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                continue
            for p in data:
                text = p.get("text", "").strip()
                if _filter_text(text):
                    samples.append(text)
        except Exception as e:
            logger.warning(f"[style] failed to load {f.name}: {e}")
    logger.info(f"[style] loaded {len(samples)} samples from files")
    return samples


async def refresh_style_cache(force: bool = False) -> dict:
    """Refresh cached style samples if stale or forced.
    Merges scraped file samples + live API samples, deduplicates.
    """
    # Check if cache exists and fresh
    if CACHE_PATH.exists() and not force:
        try:
            cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            cached_at = datetime.fromisoformat(cached["cached_at"])
            if datetime.now() - cached_at < timedelta(days=REFRESH_DAYS):
                logger.info(f"[style] cache fresh ({len(cached['samples'])} samples), skip refresh")
                return cached
        except Exception as e:
            logger.warning(f"[style] cache read failed: {e}, refreshing")

    # --- Layer 1: Scraped file samples (base/foundation) ---
    file_samples = load_file_samples()

    # --- Layer 2: Live API samples (keeps it fresh) ---
    api_samples = []
    try:
        logger.info("[style] fetching fresh posts from Threads API...")
        posts = await fetch_own_posts()

        # Load bot-posted IDs to exclude (prevent feedback loop)
        bot_posted_ids = set()
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                cursor = await db.execute(
                    "SELECT threads_post_id FROM posts WHERE threads_post_id IS NOT NULL"
                )
                rows = await cursor.fetchall()
                bot_posted_ids = {r[0] for r in rows}
            logger.info(f"[style] excluding {len(bot_posted_ids)} bot-generated posts")
        except Exception as e:
            logger.warning(f"[style] could not load bot post IDs: {e}")

        for p in posts:
            if p.get("id") in bot_posted_ids:
                continue
            if p.get("is_reply"):
                continue
            if p.get("media_type") not in (None, "TEXT_POST", "TEXT"):
                continue
            text = p.get("text", "").strip()
            if _filter_text(text):
                api_samples.append(text)
        logger.info(f"[style] fetched {len(api_samples)} samples from API")
    except Exception as e:
        logger.warning(f"[style] API fetch failed (using file samples only): {e}")

    # --- Merge & deduplicate (file samples first, then API) ---
    seen = set()
    merged = []
    for text in file_samples + api_samples:
        normalized = text.strip().lower()
        if normalized not in seen:
            seen.add(normalized)
            merged.append(text)

    # Cap at MAX_SAMPLES
    if len(merged) > MAX_SAMPLES:
        import random
        merged = random.sample(merged, MAX_SAMPLES)

    cache_data = {
        "cached_at": datetime.now().isoformat(),
        "samples": merged,
        "count": len(merged),
        "source": {
            "file_samples": len(file_samples),
            "api_samples": len(api_samples),
            "after_dedup": len(seen),
        },
    }

    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cache_data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"[style] cached {len(merged)} samples (file={len(file_samples)}, api={len(api_samples)})")
    return cache_data


def get_style_samples(max_count: int = 8) -> list[str]:
    """Load cached samples (returns subset for prompt injection)"""
    if not CACHE_PATH.exists():
        return []
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        samples = data.get("samples", [])
        # Return up to max_count, prefer diverse picks
        import random
        return random.sample(samples, min(max_count, len(samples))) if samples else []
    except Exception as e:
        logger.warning(f"[style] read samples failed: {e}")
        return []


def build_style_injection() -> str:
    """Build prompt injection with reference voice samples from Threads community"""
    samples = get_style_samples(max_count=8)
    if not samples:
        return ""

    injection = (
        "\n## Community Voice Samples (reference TONE & CADENCE only):\n"
        "These samples are from various community accounts. Use them to study casual tone, "
        "short sentence rhythm, and how people write on Threads. DON'T copy content or persona; "
        "maintain the persona voice defined in the style prompt.\n\n"
    )
    for i, s in enumerate(samples, 1):
        injection += f'{i}. "{s}"\n'
    injection += (
        "\nReference only for tone. Output must stay in the persona's voice "
        "(empathetic, observer, Hook > Context > CTA).\n"
    )
    return injection
