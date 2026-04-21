# Threads Automation Bot

An AI-powered social media bot that autonomously generates, publishes, and manages content on **Threads** (by Meta) with optional cross-posting to **X/Twitter**. Controlled entirely via **Telegram**.

## Features

- **AI Content Generation** — Uses Google Gemini to generate persona-authentic posts based on a customizable style prompt
- **Autonomous Posting** — Bot decides when and what to post based on time-of-day mood, engagement patterns, and configurable rules
- **Thread Chains** — Generate multi-part thread chains (3-5 posts) for longer-form content
- **Telegram Control Panel** — Full control via Telegram bot: generate, preview, approve/reject, refine, queue ideas
- **Cross-posting to X/Twitter** — Optional automatic cross-posting of all content to X
- **Self-Learning System**:
  - **Style Learner** — Learns your community's voice from sample posts + your own published content
  - **Muhasabah (Self-Reflection)** — Analyzes post performance, extracts lessons, and injects them into future prompts
  - **Preference Rules** — Persistent rules you define that are injected into every generation
  - **Feedback Themes** — Detects patterns in your refinements and suggests rules
- **Engagement Tracking** — Fetches post insights (views, likes, replies, reposts) and sets dynamic engagement targets
- **Auto-Reply** — Automatically replies to people who engage with your posts
- **Affiliate Links** — Queue affiliate links for natural embedding in long-form threads
- **Daily Diary** — Automatic daily activity summaries
- **Idea Queue** — Queue topics/instructions for the bot to post autonomously

## Architecture

```
┌───────────��──────┐         ┌──────────────���────────────────┐
│  Telegram Bot     │ ◄─────► │  FastAPI Engine (port 8585)    │
│  (Control Panel)  │  HTTP   │                               │
│  bot/             │         │  - Content generation (Gemini) │
└──────────────────┘         │  - Publishing (Threads API)    │
                              │  - Cross-posting (X API)       │
                              │  - Autonomous brain            │
                              │  - Style learning              │
                              │  - Self-reflection (muhasabah) │
                              │  - Engagement tracking         │
                              │  - Auto-reply engine           │
                              │  engine/                       │
                              └───────────────────────────────┘
                                          │
                              ┌───────────┼───────────┐
                              ▼           ▼           ▼
                          Threads API   X API    Google Gemini
                                          │
                                    SQLite (posts.db)
```

Both services run as Docker containers on a shared network.

## Prerequisites

- **Docker** and **Docker Compose**
- **Telegram** account (to create a bot via [@BotFather](https://t.me/BotFather))
- **Google Gemini API key** (free tier available at [Google AI Studio](https://aistudio.google.com/apikey))
- **Meta/Threads Developer App** (for Threads API access)
- (Optional) **X/Twitter Developer Account** (for cross-posting)

## Quick Start

### 1. Clone the repository

```bash
git clone https://github.com/YOUR_USERNAME/threads-automation.git
cd threads-automation/threads-bot
```

### 2. Get your API credentials

#### Telegram Bot Token
1. Open Telegram, search for [@BotFather](https://t.me/BotFather)
2. Send `/newbot`, follow the prompts
3. Copy the bot token
4. To get your chat ID: send a message to your bot, then visit `https://api.telegram.org/bot<TOKEN>/getUpdates` and find `chat.id`

#### Google Gemini API Key
1. Go to [Google AI Studio](https://aistudio.google.com/apikey)
2. Click "Create API Key"
3. Copy the key

#### Threads (Meta) API
1. Go to [Meta for Developers](https://developers.facebook.com/)
2. Create a new app, add the "Threads API" product
3. Note your App ID and App Secret
4. Generate a short-lived token, then exchange it for a long-lived token:

```bash
# Inside the engine container (after first deploy), or locally with Python:
docker compose exec engine python setup_threads_token.py
```

The script will guide you through the token exchange process. Long-lived tokens last 60 days.

#### X/Twitter API (Optional)
1. Go to [X Developer Portal](https://developer.x.com/en/portal/dashboard)
2. Create a project and app with OAuth 1.0a (read + write)
3. Generate API Key, API Secret, Access Token, and Access Token Secret

### 3. Configure environment

```bash
cp .env.example .env
# Edit .env with your credentials
```

### 4. Customize your persona

Edit `engine/style_prompt.txt` — this is the most important file. It defines your bot's entire personality, voice, content rules, and engagement strategy.

See [PERSONA_GUIDE.md](PERSONA_GUIDE.md) for a detailed walkthrough.

### 5. Deploy

```bash
docker compose up -d --build
```

That's it. The bot will:
- Start the Telegram control panel
- Begin autonomous posting on your schedule
- Auto-reply to engagement on your posts

### 6. Verify

Send `/start` to your Telegram bot. You should see a welcome message. Use `/help` to see all available commands.

## Telegram Commands

| Command | Description |
|---------|-------------|
| `/post <topic>` | Generate & preview a short post |
| `/longpost <topic>` | Generate a thread chain (3-5 parts) |
| `/idea <topic>` | Queue an idea for autonomous posting |
| `/idealong <topic>` | Queue a long-form thread idea |
| `/ideas` | List pending ideas |
| `/rule <text>` | Add a persistent preference rule |
| `/rules` | List active rules |
| `/config` | View/adjust bot settings |
| `/status` | Show autonomous bot state |
| `/schedule on\|off` | Toggle autonomous posting |
| `/analytics` | Top topics, best hours, engagement trend |
| `/muhasabah` | Trigger self-reflection analysis |
| `/diary` | Today's activity summary |
| `/reply` | Manually trigger reply scan |
| `/insertlink <url> <desc>` | Store affiliate link |
| `/help` | Show all commands |

**Freestyle text**: Send any text without a `/` command and the bot treats it as a quick post request.

## Customization

### Persona (`engine/style_prompt.txt`)
This file controls everything about the bot's voice. See [PERSONA_GUIDE.md](PERSONA_GUIDE.md).

### Schedule & Timezone
In `.env`:
```
POST_TIMES=09:00,13:00,20:00
TIMEZONE=America/New_York
```

### Bot Config (Runtime)
Use `/config` in Telegram to adjust settings like:
- `max_posts_per_day` — Maximum autonomous posts per day
- `skip_probability` — Chance of skipping a post slot (for authenticity)
- `active_hour_start` / `active_hour_end` — Active posting hours
- `x_post_enabled` — Toggle X/Twitter cross-posting
- `web_search_chance` — Probability of using Google Search for trending topics

### Affiliate Links
Use `/insertlink <url> <description>` to queue affiliate links. The bot will naturally embed them in long-form thread chains at a configurable frequency.

## How the Learning System Works

1. **Style Learner** — On startup and weekly, the bot fetches your published posts from the Threads API + loads samples from `data/samples/`. These are used as voice reference in generation prompts.

2. **Preference Rules** — You add rules via `/rule` (e.g., "don't overuse ellipsis"). Rules are injected into every generation prompt persistently.

3. **Feedback Themes** — When you refine drafts, the bot detects recurring patterns. After 5+ refinements with the same theme, it suggests a rule via `/suggest_rules`.

4. **Muhasabah (Self-Reflection)** — Daily at 02:00 (your timezone), the bot analyzes its top and bottom performing posts, extracts actionable lessons (e.g., "daily habit questions get 3x replies"), and injects them into future prompts.

5. **Engagement Tracking** — Every 6 hours, the bot fetches insights (views, likes, replies, reposts) for recent posts. Dynamic targets are set at 110% of the rolling 7-day average.

## Troubleshooting

### Token expired
Threads long-lived tokens last 60 days. Run `setup_threads_token.py` to refresh:
```bash
docker compose exec engine python setup_threads_token.py
```

### Rate limits
Gemini free tier has rate limits. If you see 429 errors, the bot will automatically retry on the next scheduled run. Consider reducing `max_posts_per_day` or increasing `min_hours_between_posts`.

### Docker networking
The Telegram bot connects to the engine via Docker service name (`http://engine:8585`). If you see connection errors, verify both containers are on the same network:
```bash
docker compose ps
docker network inspect threads-bot_threads-net
```

### Logs
```bash
docker compose logs -f engine
docker compose logs -f telegram-bot
```

## License

MIT License. See [LICENSE](LICENSE).
