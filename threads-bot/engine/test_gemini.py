"""
Standalone test for Gemini API key & content generation.
Run: python engine/test_gemini.py
"""
import os
import asyncio
import httpx
from pathlib import Path
from dotenv import load_dotenv

# Load .env from parent dir
load_dotenv(Path(__file__).parent.parent / ".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

# Load style prompt from local path
STYLE_PROMPT = (Path(__file__).parent / "style_prompt.txt").read_text(encoding="utf-8")


async def generate_post(topic: str = None) -> str:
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

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{GEMINI_URL}?key={GEMINI_API_KEY}", json=payload)
        if resp.status_code != 200:
            print(f"[ERROR] Status: {resp.status_code}")
            print(f"[ERROR] Body: {resp.text}")
            resp.raise_for_status()
        data = resp.json()

    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return text.strip().strip('"').strip("'")


async def main():
    print(f"[TEST] Gemini API Key: {GEMINI_API_KEY[:10]}...{GEMINI_API_KEY[-4:]}")
    print(f"[TEST] Model: gemini-2.0-flash")
    print("=" * 60)

    # Test 1: Random topic
    print("\n[TEST 1] Auto-pick topic:")
    post1 = await generate_post()
    print(f">>> {post1}")

    # Test 2: Specific topic
    print("\n[TEST 2] Topic: 'Monday morning meeting':")
    post2 = await generate_post("unproductive Monday morning meetings")
    print(f">>> {post2}")

    # Test 3: Specific topic
    print("\n[TEST 3] Topic: 'freelance client':")
    post3 = await generate_post("clients who demand a lot but don't want to pay")
    print(f">>> {post3}")

    print("\n" + "=" * 60)
    print("[SUCCESS] Gemini API working! Content generation OK.")


if __name__ == "__main__":
    asyncio.run(main())
