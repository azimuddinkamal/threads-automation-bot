"""
Ideas Queue — User feeds ideas/instructions, autonomous bot consumes them.
FIFO queue stored in SQLite.
"""
import aiosqlite
from datetime import datetime

DB_PATH = "/app/data/posts.db"


async def init_table():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ideas_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                long_form INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                used_at TEXT
            )
        """)
        await db.commit()


async def add_idea(content: str, long_form: bool = False) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO ideas_queue (content, long_form, created_at) VALUES (?, ?, ?)",
            (content, 1 if long_form else 0, datetime.now().isoformat())
        )
        await db.commit()
        return cursor.lastrowid


async def list_pending() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, content, long_form, created_at FROM ideas_queue WHERE used_at IS NULL ORDER BY id ASC"
        )
        rows = await cursor.fetchall()
        return [
            {"id": r[0], "content": r[1], "long_form": bool(r[2]), "created_at": r[3]}
            for r in rows
        ]


async def pop_next() -> dict | None:
    """Get next unused idea (FIFO) and mark as used"""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, content, long_form FROM ideas_queue WHERE used_at IS NULL ORDER BY id ASC LIMIT 1"
        )
        row = await cursor.fetchone()
        if not row:
            return None
        idea_id = row[0]
        await db.execute(
            "UPDATE ideas_queue SET used_at = ? WHERE id = ?",
            (datetime.now().isoformat(), idea_id)
        )
        await db.commit()
        return {"id": idea_id, "content": row[1], "long_form": bool(row[2])}


async def delete_idea(idea_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM ideas_queue WHERE id = ? AND used_at IS NULL",
            (idea_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def pending_count() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM ideas_queue WHERE used_at IS NULL"
        )
        row = await cursor.fetchone()
        return row[0] if row else 0
