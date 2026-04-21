"""
End-to-end test: Gemini generate -> Post Threads -> Notify Telegram
Run: py engine/test_full_flow.py
"""
import os
import asyncio
import httpx
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

# Gemini
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
STYLE_PROMPT = (Path(__file__).parent / "style_prompt.txt").read_text(encoding="utf-8")

# Threads
THREADS_TOKEN = os.getenv("THREADS_ACCESS_TOKEN")
THREADS_USER_ID = os.getenv("THREADS_USER_ID")
THREADS_BASE = "https://graph.threads.net/v1.0"

# Telegram
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")


async def gemini_generate(topic: str = None) -> str:
    if topic:
        user_prompt = f"Write a Threads post about: {topic}"
    else:
        user_prompt = "Write an engaging Threads post. Pick a topic from the style prompt."
    user_prompt += "\n\nGIVE POST TEXT ONLY. No explanation or options."

    payload = {
        "contents": [
            {"role": "user", "parts": [{"text": f"{STYLE_PROMPT}\n\n---\n\n{user_prompt}"}]}
        ],
        "generationConfig": {
            "temperature": 0.9,
            "topP": 0.95,
            "topK": 40,
            "maxOutputTokens": 2000,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{GEMINI_URL}?key={GEMINI_API_KEY}", json=payload)
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        return text.strip().strip('"').strip("'")


async def threads_post(text: str) -> dict:
    async with httpx.AsyncClient(timeout=30) as c:
        # Step 1: Create container
        r1 = await c.post(
            f"{THREADS_BASE}/{THREADS_USER_ID}/threads",
            params={"media_type": "TEXT", "text": text, "access_token": THREADS_TOKEN}
        )
        r1.raise_for_status()
        container_id = r1.json()["id"]

        # Wait before publish
        await asyncio.sleep(2)

        # Step 2: Publish
        r2 = await c.post(
            f"{THREADS_BASE}/{THREADS_USER_ID}/threads_publish",
            params={"creation_id": container_id, "access_token": THREADS_TOKEN}
        )
        r2.raise_for_status()
        return {"post_id": r2.json()["id"], "container_id": container_id}


async def telegram_notify(text: str):
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "Markdown"}
        )
        return r.json()


async def main():
    print("=" * 60)
    print("END-TO-END FLOW TEST")
    print("=" * 60)

    # Step 1: Generate
    print("\n[1/3] Generating content with Gemini 2.5 Flash...")
    content = await gemini_generate()
    print(f"      [OK] Generated ({len(content)} chars):")
    print(f"      > {content}")

    # Step 2: Post to Threads
    print("\n[2/3] Publishing to Threads...")
    result = await threads_post(content)
    username = os.getenv("THREADS_USERNAME", "your_handle")
    post_url = f"https://www.threads.net/@{username}/post/{result['post_id']}"
    print(f"      [OK] Posted! ID: {result['post_id']}")
    print(f"      URL: {post_url}")

    # Step 3: Notify Telegram
    print("\n[3/3] Notifying Telegram...")
    tg_msg = (
        f"*Threads Auto-Post Published!*\n\n"
        f"_{content}_\n\n"
        f"[View Post]({post_url})"
    )
    tg_result = await telegram_notify(tg_msg)
    print(f"      [OK] Telegram notified: {tg_result.get('ok')}")

    print("\n" + "=" * 60)
    print("[SUCCESS] Full flow completed!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
