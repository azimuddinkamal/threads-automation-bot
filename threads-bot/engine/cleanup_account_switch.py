"""
Cleanup script — wipe data tied to old persona/account when switching accounts.

Default: DRY RUN (shows counts only, no writes).
Pass --confirm to actually execute.

Usage (inside container):
    docker compose exec engine python cleanup_account_switch.py            # dry run
    docker compose exec engine python cleanup_account_switch.py --confirm  # execute

What it touches:
    - posts                (DELETE all rows — bot's historical posts on old account)
    - post_engagement      (DELETE all rows — insights tied to old account post IDs)
    - topic_stats          (DELETE all rows — old topics belong to old persona)
    - preferences          (DELETE all rows — old rules were for previous persona)
    - data/my_style_samples.json  (DELETE cache — forces regeneration on next refresh)

What it KEEPS (cross-persona learning):
    - generation_attempts, refinement_log, feedback_themes, diary
    - bot_config table (runtime config like x_post_enabled)
"""
import sys
import sqlite3
from pathlib import Path

DB_PATH = "/app/data/posts.db"
CACHE_PATH = Path("/app/data/my_style_samples.json")

CONFIRM = "--confirm" in sys.argv


def count(cur, table):
    try:
        return cur.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.OperationalError:
        return None


def main():
    print("=" * 60)
    print(f"Account-switch cleanup  ({'EXECUTE' if CONFIRM else 'DRY RUN'})")
    print("=" * 60)

    db = sqlite3.connect(DB_PATH)
    cur = db.cursor()

    targets = {
        "posts": count(cur, "posts"),
        "post_engagement": count(cur, "post_engagement"),
        "topic_stats": count(cur, "topic_stats"),
        "preferences": count(cur, "preferences"),
    }

    print("\n[DB] Current row counts:")
    for t, n in targets.items():
        marker = "(table missing)" if n is None else f"{n} rows"
        print(f"  {t:20s} {marker}")

    print("\n[STYLE CACHE]")
    print(f"  {CACHE_PATH}  ->  {'EXISTS' if CACHE_PATH.exists() else 'absent'}")

    if not CONFIRM:
        print("\n" + "=" * 60)
        print("DRY RUN — no changes made.")
        print("Re-run with --confirm to execute the cleanup below:")
        print("  - DELETE FROM posts")
        print("  - DELETE FROM post_engagement")
        print("  - DELETE FROM topic_stats")
        print("  - DELETE FROM preferences")
        print("  - rm /app/data/my_style_samples.json")
        print("=" * 60)
        db.close()
        return

    # ── EXECUTE ────────────────────────────────────────────
    print("\n[EXEC] Wiping persona-specific tables...")

    if targets["posts"] is not None:
        cur.execute("DELETE FROM posts")
        print(f"  posts            -> deleted {targets['posts']} rows")

    if targets["post_engagement"] is not None:
        cur.execute("DELETE FROM post_engagement")
        print(f"  post_engagement  -> deleted {targets['post_engagement']} rows")

    if targets["topic_stats"] is not None:
        cur.execute("DELETE FROM topic_stats")
        print(f"  topic_stats      -> deleted {targets['topic_stats']} rows")

    if targets["preferences"] is not None:
        cur.execute("DELETE FROM preferences")
        print(f"  preferences      -> deleted {targets['preferences']} rows")

    db.commit()
    db.close()

    if CACHE_PATH.exists():
        CACHE_PATH.unlink()
        print(f"  style cache      -> deleted {CACHE_PATH}")

    print("\n[DONE] Account-switch cleanup complete.")
    print("       Next style refresh will rebuild voice samples from new account.")
    print("       Recommend: docker compose restart engine")


if __name__ == "__main__":
    main()
