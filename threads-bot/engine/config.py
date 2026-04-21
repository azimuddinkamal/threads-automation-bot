"""
Config — Dynamic settings stored in DB. Adjustable via Telegram /config.
Read fresh on each use (no restart needed after updates).
"""
import aiosqlite
import sqlite3
from datetime import datetime

DB_PATH = "/app/data/posts.db"

# Defaults — source of truth for types + initial values
DEFAULTS = {
    "max_posts_per_day": 6,
    "min_hours_between_posts": 1.5,
    "skip_probability": 0.20,
    "max_replies_per_day": 15,
    "min_minutes_between_replies": 10,
    "max_new_engages_per_day": 10,
    "new_engage_skip_prob": 0.0,
    "active_hour_start": 8,
    "active_hour_end": 23,
    "web_search_chance": 0.3,
    "web_search_threads_filter_chance": 0.5,
    "x_post_enabled": 1,
    "link_freq": 30,
}

# Config metadata for validation + display
CONFIG_META = {
    "max_posts_per_day": {"type": "int", "min": 1, "max": 20, "desc": "Max auto-posts per day"},
    "min_hours_between_posts": {"type": "float", "min": 0.5, "max": 12, "desc": "Minimum hours between posts"},
    "skip_probability": {"type": "float", "min": 0.0, "max": 0.9, "desc": "Random skip probability (0-1)"},
    "max_replies_per_day": {"type": "int", "min": 0, "max": 50, "desc": "Max auto-replies per day"},
    "min_minutes_between_replies": {"type": "int", "min": 0, "max": 120, "desc": "Minimum minutes between replies"},
    "max_new_engages_per_day": {"type": "int", "min": 0, "max": 500, "desc": "Max replies-to-replies per day"},
    "new_engage_skip_prob": {"type": "float", "min": 0.0, "max": 0.9, "desc": "Engage-new skip probability"},
    "active_hour_start": {"type": "int", "min": 0, "max": 23, "desc": "Active hours start (your timezone)"},
    "active_hour_end": {"type": "int", "min": 1, "max": 24, "desc": "Active hours end (your timezone)"},
    "web_search_chance": {"type": "float", "min": 0.0, "max": 1.0, "desc": "Chance to use web search for trending topics (0-1)"},
    "web_search_threads_filter_chance": {"type": "float", "min": 0.0, "max": 1.0, "desc": "When searching, chance to filter site:threads.com (0-1)"},
    "x_post_enabled": {"type": "int", "min": 0, "max": 1, "desc": "Cross-post to X/Twitter (1=on, 0=off)"},
    "link_freq": {"type": "int", "min": 0, "max": 100, "desc": "% chance longpost includes affiliate link (0-100)"},
}


async def init_table():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bot_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await db.commit()


def get_sync(key: str, default=None):
    """Sync getter used from non-async context"""
    if default is None:
        default = DEFAULTS.get(key)
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT value FROM bot_config WHERE key = ?", (key,)
        ).fetchone()
        conn.close()
        if row is None:
            return default
        raw = row[0]
        meta = CONFIG_META.get(key, {"type": "str"})
        if meta["type"] == "int":
            return int(raw)
        if meta["type"] == "float":
            return float(raw)
        return raw
    except Exception:
        return default


async def get_async(key: str, default=None):
    if default is None:
        default = DEFAULTS.get(key)
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT value FROM bot_config WHERE key = ?", (key,)
        )
        row = await cursor.fetchone()
    if row is None:
        return default
    raw = row[0]
    meta = CONFIG_META.get(key, {"type": "str"})
    if meta["type"] == "int":
        return int(raw)
    if meta["type"] == "float":
        return float(raw)
    return raw


async def set_value(key: str, value) -> dict:
    """Validate + save config value"""
    if key not in CONFIG_META:
        return {"ok": False, "error": "unknown_key"}
    meta = CONFIG_META[key]
    try:
        if meta["type"] == "int":
            v = int(value)
        elif meta["type"] == "float":
            v = float(value)
        else:
            v = str(value)
    except Exception:
        return {"ok": False, "error": f"invalid_type (expected {meta['type']})"}
    if "min" in meta and v < meta["min"]:
        return {"ok": False, "error": f"below_min ({meta['min']})"}
    if "max" in meta and v > meta["max"]:
        return {"ok": False, "error": f"above_max ({meta['max']})"}

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO bot_config (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
        """, (key, str(v), datetime.now().isoformat()))
        await db.commit()
    return {"ok": True, "key": key, "value": v}


async def reset_key(key: str) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM bot_config WHERE key = ?", (key,))
        await db.commit()
    return {"ok": True, "key": key, "reverted_to": DEFAULTS.get(key)}


async def get_all() -> list[dict]:
    """Returns all config with current + default values"""
    result = []
    for key, default in DEFAULTS.items():
        current = await get_async(key, default)
        meta = CONFIG_META.get(key, {})
        result.append({
            "key": key,
            "current": current,
            "default": default,
            "is_custom": current != default,
            "desc": meta.get("desc", ""),
        })
    return result
