"""
Helper script to:
1. Exchange short-lived token -> long-lived token (60 days)
2. Extract USER_ID
3. Display values ready to paste into .env

Run: py engine/setup_threads_token.py <SHORT_LIVED_TOKEN>
"""
import sys
import os
import httpx
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).parent.parent / ".env")

APP_SECRET = os.getenv("THREADS_APP_SECRET")


def exchange_token(short_token: str) -> str:
    """Exchange short-lived token for long-lived (60 days)"""
    url = "https://graph.threads.net/access_token"
    params = {
        "grant_type": "th_exchange_token",
        "client_secret": APP_SECRET,
        "access_token": short_token,
    }
    r = httpx.get(url, params=params, timeout=30)
    if r.status_code != 200:
        print(f"[ERROR] Exchange failed: {r.status_code}")
        print(r.text)
        sys.exit(1)
    return r.json()["access_token"]


def get_user_id(token: str) -> dict:
    """Get Threads user ID + username"""
    url = "https://graph.threads.net/v1.0/me"
    params = {
        "fields": "id,username",
        "access_token": token,
    }
    r = httpx.get(url, params=params, timeout=30)
    if r.status_code != 200:
        print(f"[ERROR] Get user failed: {r.status_code}")
        print(r.text)
        sys.exit(1)
    return r.json()


def main():
    if len(sys.argv) < 2:
        print("Usage: py engine/setup_threads_token.py <SHORT_LIVED_TOKEN>")
        sys.exit(1)

    short_token = sys.argv[1]

    if not APP_SECRET or APP_SECRET == "your_app_secret":
        print("[ERROR] THREADS_APP_SECRET not set in .env yet")
        sys.exit(1)

    print("[1/3] Exchanging short-lived -> long-lived token...")
    long_token = exchange_token(short_token)
    print(f"      [OK] Long-lived token: {long_token[:20]}...{long_token[-10:]}")

    print("[2/3] Fetching user info...")
    user = get_user_id(long_token)
    print(f"      [OK] Username: @{user['username']}")
    print(f"      [OK] User ID: {user['id']}")

    print("\n" + "=" * 60)
    print("[3/3] Paste these into .env:")
    print("=" * 60)
    print(f"THREADS_ACCESS_TOKEN={long_token}")
    print(f"THREADS_USER_ID={user['id']}")
    print("=" * 60)


if __name__ == "__main__":
    main()
