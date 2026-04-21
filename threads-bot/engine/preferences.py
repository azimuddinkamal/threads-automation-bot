"""
Preferences Memory — User's rules/feedback that get injected into every Gemini prompt.
Persistent storage so bot remembers user preferences across deploys.
"""
import aiosqlite
from datetime import datetime

DB_PATH = "/app/data/posts.db"


async def init_table():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule TEXT NOT NULL,
                active INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
        """)
        await db.commit()


async def add_rule(rule: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO preferences (rule, created_at) VALUES (?, ?)",
            (rule, datetime.now().isoformat())
        )
        await db.commit()
        return cursor.lastrowid


async def list_active() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, rule, created_at FROM preferences WHERE active = 1 ORDER BY id ASC"
        )
        rows = await cursor.fetchall()
        return [{"id": r[0], "rule": r[1], "created_at": r[2]} for r in rows]


async def remove_rule(rule_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE preferences SET active = 0 WHERE id = ? AND active = 1",
            (rule_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_rules_text() -> str:
    """Get all active rules formatted for prompt injection (sync wrapper helper)"""
    rules = await list_active()
    if not rules:
        return ""
    text = "\n## Account Rules (MUST FOLLOW):\n"
    for r in rules:
        text += f"- {r['rule']}\n"
    return text


# Sync version for prompt injection (reads DB synchronously)
def get_rules_text_sync() -> str:
    import sqlite3
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT rule FROM preferences WHERE active = 1 ORDER BY id ASC"
        ).fetchall()
        conn.close()
        if not rows:
            return ""
        text = "\n## Account Rules (MUST FOLLOW):\n"
        for (rule,) in rows:
            text += f"- {rule}\n"
        return text
    except Exception:
        return ""
