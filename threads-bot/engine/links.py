"""
Affiliate Links — store, retrieve, and manage affiliate links for embedding in posts.
Links are inserted via Telegram, embedded in autonomous longposts, and marked done after posting.
"""
import aiosqlite
from datetime import datetime, timezone

DB_PATH = "/app/data/posts.db"


async def init_table():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS affiliate_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                link TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                posted_at TEXT
            )
        """)
        await db.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def add_link(link: str, description: str) -> int:
    """Insert a new affiliate link. Returns the new row id."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO affiliate_links (link, description, status, created_at) "
            "VALUES (?, ?, 'pending', ?)",
            (link, description, _now())
        )
        await db.commit()
        return cursor.lastrowid


async def list_all() -> list[dict]:
    """Return all links with status."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, link, description, status, created_at, posted_at "
            "FROM affiliate_links ORDER BY id"
        )
        rows = await cursor.fetchall()
    return [
        {
            "id": r[0], "link": r[1], "description": r[2],
            "status": r[3], "created_at": r[4], "posted_at": r[5],
        }
        for r in rows
    ]


async def get_random_pending() -> dict | None:
    """Pick one random pending link for embedding in a longpost."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, link, description FROM affiliate_links "
            "WHERE status = 'pending' ORDER BY RANDOM() LIMIT 1"
        )
        row = await cursor.fetchone()
    if not row:
        return None
    return {"id": row[0], "link": row[1], "description": row[2]}


async def mark_done(link_id: int):
    """Mark a link as done after it has been posted."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE affiliate_links SET status = 'done', posted_at = ? WHERE id = ?",
            (_now(), link_id)
        )
        await db.commit()


async def delete_link(link_id: int) -> bool:
    """Delete a link by id. Returns True if deleted."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM affiliate_links WHERE id = ?", (link_id,)
        )
        await db.commit()
        return cursor.rowcount > 0
