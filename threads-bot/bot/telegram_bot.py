import os
import re
import json
import httpx
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes
)

# Extract full text after command (preserves newlines, links, multi-line)
_CMD_PATTERN = re.compile(r"^/\w+(?:@\w+)?\s*(.*)", re.DOTALL)


def extract_instructions(message_text: str) -> str | None:
    """Get everything after /command, preserving newlines & links. None if empty."""
    if not message_text:
        return None
    m = _CMD_PATTERN.match(message_text.strip())
    if not m:
        return None
    content = m.group(1).strip()
    return content if content else None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
ENGINE_URL = "http://engine:8585"


# ── Auth check ──────────────────────────────────────────
def _is_authorized(update: Update) -> bool:
    """Check if message/callback is from authorized chat"""
    chat_id = update.effective_chat.id if update.effective_chat else None
    user_id = update.effective_user.id if update.effective_user else None
    # Accept if either chat_id OR user_id matches
    return str(chat_id) == CHAT_ID or str(user_id) == CHAT_ID


def authorized(func):
    """Silent-deny decorator: unauthorized requests get NO reply (no info leak)"""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _is_authorized(update):
            uid = update.effective_user.id if update.effective_user else "?"
            uname = update.effective_user.username if update.effective_user else "?"
            logger.warning(f"[AUTH] Unauthorized access: user_id={uid}, username=@{uname}")
            return  # silent — no reply
        return await func(update, context)
    return wrapper


# ── Command metadata (for /help + Telegram menu) ────────
COMMANDS = [
    # (command, short_desc_for_menu, full_help_text)
    ("post", "Generate & post (short)", (
        "/post <topic|instructions>\n"
        "Generate short post (~280 chars), preview with approve button.\n"
        "Provide a short topic OR detailed instructions + link.\n\n"
        "Examples:\n"
        "• `/post monday blues`\n"
        "• `/post promote product link https://xxx 20% discount`\n"
        "• Multi-line allowed"
    )),
    ("longpost", "Generate thread chain (3-5 posts)", (
        "/longpost <topic|instructions>\n"
        "Generate thread chain (3-5 short posts, chained as replies).\n"
        "Same input flexibility as /post.\n\n"
        "Examples:\n"
        "• `/longpost work-life balance tips`\n"
        "• `/longpost reflection on turning 30`"
    )),
    ("idea", "Queue idea for autonomous bot", (
        "/idea <topic|instructions>\n"
        "Add idea to queue. Autonomous bot will consume it (FIFO) on next tick.\n"
        "Can include link + multi-line instructions.\n\n"
        "Examples:\n"
        "• `/idea rising cost of living`\n"
        "• `/idea promote blog https://example.com/post honest tone`"
    )),
    ("idealong", "Queue long-form thread idea", (
        "/idealong <topic|instructions>\n"
        "Same as /idea but generates a thread chain."
    )),
    ("ideas", "List pending ideas", (
        "/ideas\n"
        "View the ideas queue (not yet posted)."
    )),
    ("deleteidea", "Remove idea from queue", (
        "/deleteidea <id>\n"
        "Example: `/deleteidea 3`"
    )),
    ("rule", "Add preference rule (bot remembers)", (
        "/rule <preference>\n"
        "Rule will be injected into ALL future posts/replies. Persistent.\n\n"
        "Examples:\n"
        "• `/rule don't overuse ellipsis (...)`\n"
        "• `/rule avoid forced tech analogies`\n"
        "• `/rule less self-deprecating humor`"
    )),
    ("rules", "List active preference rules", (
        "/rules — Show all rules the bot remembers."
    )),
    ("removerule", "Remove a rule", (
        "/removerule <id>\n"
        "Example: `/removerule 2`"
    )),
    ("memory", "Quick memory stats", (
        "/memory — Total drafts, approved/rejected/refined counts, approval rate."
    )),
    ("analytics", "Top topics, best hours, trend", (
        "/analytics — Show top performing topics, best posting hours, engagement trend."
    )),
    ("feedback_themes", "Recurring refinement patterns", (
        "/feedback_themes — What themes emerge from your refinements."
    )),
    ("suggest_rules", "Auto-suggested rules", (
        "/suggest_rules — Rules the bot detected from patterns. Accept/skip via buttons."
    )),
    ("diary", "Daily activity summary", (
        "/diary — Today's summary\n"
        "/diary 2026-04-04 — Specific date"
    )),
    ("diary_week", "7-day digest", (
        "/diary_week — Last 7 days at-a-glance"
    )),
    ("muhasabah", "Self-reflection on post performance", (
        "/muhasabah — Trigger self-reflection: analyze recent posts, extract lessons, check target achievement.\n"
        "/muhasabah_lessons — View active self-learned lessons.\n"
        "/muhasabah_target — View current engagement target & hit rate."
    )),
    ("config", "Adjust bot settings", (
        "/config — List all settings\n"
        "/config <key> <value> — Set a value\n"
        "/config reset <key> — Reset to default\n\n"
        "Example:\n"
        "• `/config max_posts_per_day 10`\n"
        "• `/config skip_probability 0.15`\n"
        "• `/config active_hour_start 7`"
    )),
    ("reply", "Check & auto-reply to mentions", (
        "/reply\n"
        "Manually scan for new replies on your posts and auto-generate responses."
    )),
    ("status", "Show autonomous state", (
        "/status\n"
        "Show autonomous bot state: mood, posts today, replies today, recent topics, etc."
    )),
    ("schedule", "Toggle autonomous posting on/off", (
        "/schedule on — enable autonomous\n"
        "/schedule off — disable autonomous\n"
        "Manual commands (/post, /longpost) still work even when OFF."
    )),
    ("insertlink", "Store affiliate link", (
        "/insertlink <link> <description>\n"
        "Store an affiliate link for auto-embedding in longposts.\n"
        "Description can be detailed.\n\n"
        "Examples:\n"
        "• `/insertlink https://example.com/product Portable blender under $20, great for morning smoothies`\n"
        "• `/insertlink https://example.com/skincare 3-step skincare set for busy people`"
    )),
    ("links", "View all affiliate links & status", (
        "/links\n"
        "View all affiliate links: pending (not yet posted) and done (already used)."
    )),
    ("deletelink", "Remove an affiliate link", (
        "/deletelink <id>\n"
        "Example: `/deletelink 3`"
    )),
    ("help", "Show this help message", (
        "/help — Show all commands overview\n"
        "/help <command> — Show detailed help for specific command"
    )),
]


@authorized
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/help — Show all commands. /help <cmd> — Detailed help"""
    # If specific command requested
    if context.args:
        target = context.args[0].lstrip("/")
        for cmd, _, full in COMMANDS:
            if cmd == target:
                await update.message.reply_text(
                    f"*/{cmd}*\n\n{full}",
                    parse_mode="Markdown"
                )
                return
        await update.message.reply_text(f"❌ Command /{target} not found. Use /help for full list.")
        return

    # Full list
    msg = "*Threads Bot — Commands*\n\n"
    msg += "_Manual posting:_\n"
    for cmd in ("post", "longpost"):
        short = next(s for c, s, _ in COMMANDS if c == cmd)
        msg += f"• /{cmd} — {short}\n"
    msg += "\n_Autonomous queue:_\n"
    for cmd in ("idea", "idealong", "ideas", "deleteidea"):
        short = next(s for c, s, _ in COMMANDS if c == cmd)
        msg += f"• /{cmd} — {short}\n"
    msg += "\n_Memory (preferences & rules):_\n"
    for cmd in ("rule", "rules", "removerule"):
        short = next(s for c, s, _ in COMMANDS if c == cmd)
        msg += f"• /{cmd} — {short}\n"
    msg += "\n_Learning & analytics:_\n"
    for cmd in ("memory", "analytics", "feedback_themes", "suggest_rules", "diary", "diary_week", "config"):
        short = next(s for c, s, _ in COMMANDS if c == cmd)
        msg += f"• /{cmd} — {short}\n"
    msg += "\n_Control & info:_\n"
    for cmd in ("reply", "status", "schedule", "help"):
        short = next(s for c, s, _ in COMMANDS if c == cmd)
        msg += f"• /{cmd} — {short}\n"
    msg += "\n_Freestyle text:_ Send any text (no /) and bot treats it as a quick post request.\n"
    msg += "\n💡 Detailed help: `/help <command>` (e.g. `/help longpost`)"
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/start — Welcome message"""
    await update.message.reply_text(
        f"Welcome! Threads Bot is ready.\n\nUse /help to see all commands."
    )


# ── Commands ────────────────────────────────────────────

async def _generate_and_preview(update: Update, topic: str | None, long_form: bool):
    label = "long-form" if long_form else "short"
    await update.message.reply_text(f"⏳ Generating {label} content...")

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{ENGINE_URL}/generate", json={
            "mode": "telegram_request",
            "topic": topic,
            "long_form": long_form
        })
        data = resp.json()

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Post", callback_data=f"approve:{data['draft_id']}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"reject:{data['draft_id']}"),
        ],
        [
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"regen:{data['draft_id']}"),
            InlineKeyboardButton("💬 Refine", callback_data=f"refine:{data['draft_id']}"),
        ]
    ])

    if data.get("is_chain"):
        header = f"📝 *Draft Preview* (thread chain, {data.get('parts_count')} parts)*:*"
    else:
        header = f"📝 *Draft Preview* ({label}, {len(data['content'])} chars)*:*"

    await update.message.reply_text(
        f"{header}\n\n{data['content']}\n\n_Topic: {data.get('topic', 'random')}_",
        parse_mode="Markdown",
        reply_markup=keyboard
    )


@authorized
async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /post <instructions...> — Generate & post. Supports multi-line + links.
    /post — Random short post
    Example:
      /post promote Shopee link https://shopee.com.my/xyz
      bagi hook, mention diskaun 20%, tone casual
    """
    topic = extract_instructions(update.message.text)
    await _generate_and_preview(update, topic, long_form=False)


@authorized
async def cmd_longpost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /longpost <instructions...> — Generate thread chain (3 parts).
    Supports multi-line + links.
    """
    topic = extract_instructions(update.message.text)
    await _generate_and_preview(update, topic, long_form=True)


@authorized
async def cmd_idea(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /idea <text> — Add idea to queue. Autonomous bot will use it next.
    /idealong <text> — Same but as thread chain (long-form).
    """
    content = extract_instructions(update.message.text)
    if not content:
        await update.message.reply_text(
            "Usage: /idea <topic/instruction>\n\nExample:\n/idea rising cost of living"
        )
        return
    is_long = update.message.text.startswith("/idealong")
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/ideas", json={
            "content": content, "long_form": is_long
        })
        data = resp.json()
    kind = "thread chain" if is_long else "short post"
    await update.message.reply_text(
        f"✅ Idea #{data['id']} queued ({kind}).\n"
        f"📦 Pending: {data['pending_count']} idea(s)"
    )


@authorized
async def cmd_rule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/rule <text> — Add preference rule (injected into all future posts)"""
    content = extract_instructions(update.message.text)
    if not content:
        await update.message.reply_text(
            "Usage: /rule <preference>\n\n"
            "Examples:\n"
            "/rule don't overuse ellipsis (...)\n"
            "/rule less self-deprecating humor\n"
            "/rule avoid forced tech analogies"
        )
        return
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/rules", json={"rule": content})
        data = resp.json()
    await update.message.reply_text(
        f"✅ Rule #{data['id']} recorded. Will be injected into all future posts/replies."
    )


@authorized
async def cmd_rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/rules — List active preference rules"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/rules")
        data = resp.json()
    if not data["rules"]:
        await update.message.reply_text(
            "📭 No rules yet.\n\nAdd one with /rule <preference>"
        )
        return
    msg = f"📜 *Active Rules* ({data['count']}):\n\n"
    for r in data["rules"]:
        msg += f"*#{r['id']}*: {r['rule']}\n"
    msg += "\n_Remove: /removerule <id>_"
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_memory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/memory — Quick memory stats"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/memory/stats")
        d = resp.json()
    msg = (
        f"🧠 *Memory Stats*\n\n"
        f"Total drafts: {d['total_attempts']}\n"
        f"✅ Approved: {d['approved']}\n"
        f"❌ Rejected: {d['rejected']}\n"
        f"🔄 Refinements: {d['refinements_total']}\n"
        f"📊 Approval rate: {d['approval_rate']:.1f}%\n\n"
        f"*Today*: {d['today_attempts']} drafts, {d['today_refinements']} refinements"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_analytics(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/analytics — Top topics, best hours, trend"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/memory/analytics")
        d = resp.json()

    msg = "📊 *Analytics*\n\n"
    if d["top_topics"]:
        msg += "*Top topics:*\n"
        for t in d["top_topics"][:5]:
            msg += f"• {t['topic']} — ✅{t['approved']} ❌{t['rejected']} 🔄{t['refined']}"
            if t["avg_engagement"]:
                msg += f" (eng: {t['avg_engagement']:.1f})"
            msg += "\n"
    else:
        msg += "_Not enough topic data yet._\n"

    if d["best_hours"]:
        msg += "\n*Best posting hours (by engagement):*\n"
        for h in d["best_hours"]:
            msg += f"• {h['hour']:02d}:00 — avg eng {h['avg_engagement']:.1f} (n={h['n_posts']})\n"

    trend = d["engagement_trend"]
    arrow = "↗️" if trend["trend"] == "up" else "↘️" if trend["trend"] == "down" else "→"
    msg += f"\n*Engagement trend*: {arrow} {trend['trend']}"
    if trend["recent_avg"]:
        msg += f" (recent: {trend['recent_avg']:.1f}, older: {trend['older_avg']:.1f})"

    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_feedback_themes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/feedback_themes — Show recurring refinement patterns"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/memory/feedback_themes")
        d = resp.json()
    if not d["themes"]:
        await update.message.reply_text("_No feedback themes yet._")
        return
    msg = f"💬 *Feedback Themes* ({d['count']}):\n\n"
    for t in d["themes"]:
        badge = "✅" if t["auto_accepted"] else "⏸"
        msg += f"{badge} *{t['theme']}* — {t['occurrences']}x\n"
        if t["example"]:
            msg += f"   _e.g._ {t['example']}\n"
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_suggest_rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/suggest_rules — Show pending auto-suggested rules"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/memory/suggest_rules")
        d = resp.json()
    if not d["suggestions"]:
        await update.message.reply_text(
            "_No suggested rules yet._\n\n"
            "Bot needs ≥5 refinements with the same theme before suggesting."
        )
        return
    for s in d["suggestions"][:5]:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Accept", callback_data=f"acceptrule:{s['theme']}"),
            InlineKeyboardButton("⏸ Later", callback_data=f"skiprule:{s['theme']}"),
        ]])
        msg = (
            f"💡 *Pattern Detected* — _{s['theme']}_ ({s['occurrences']}x)\n\n"
            f"*Suggested rule*: {s['suggested_rule']}\n\n"
            f"_Example feedback_: {s['example']}"
        )
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=keyboard)


@authorized
async def cmd_diary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/diary [YYYY-MM-DD] — Show diary entry"""
    date = context.args[0] if context.args else None
    params = {"date": date} if date else {}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{ENGINE_URL}/diary", params=params)
        d = resp.json()
    await update.message.reply_text(d["summary"], parse_mode="Markdown")


@authorized
async def cmd_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/config — list all, /config <key> <value> — set, /config reset <key> — reset"""
    args = context.args
    if not args:
        # List all
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{ENGINE_URL}/config")
            data = resp.json()
        msg = "⚙️ *Bot Config*\n\n"
        for item in data["items"]:
            mark = "🔧" if item["is_custom"] else "  "
            msg += f"{mark} `{item['key']}` = *{item['current']}*"
            if item["is_custom"]:
                msg += f" _(default: {item['default']})_"
            msg += f"\n     _{item['desc']}_\n"
        msg += "\n*Commands:*\n"
        msg += "`/config <key> <value>` — set\n"
        msg += "`/config reset <key>` — reset to default"
        await update.message.reply_text(msg, parse_mode="Markdown")
        return

    if args[0] == "reset" and len(args) >= 2:
        key = args[1]
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{ENGINE_URL}/config/reset", json={"key": key})
            data = resp.json()
        if data.get("ok"):
            await update.message.reply_text(
                f"🔄 Reset `{key}` → *{data['reverted_to']}* (default)",
                parse_mode="Markdown"
            )
        else:
            await update.message.reply_text(f"❌ {data}")
        return

    if len(args) < 2:
        await update.message.reply_text(
            "Usage:\n`/config` — list\n`/config <key> <value>` — set\n`/config reset <key>` — reset",
            parse_mode="Markdown"
        )
        return

    key = args[0]
    value = args[1]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/config/set", json={"key": key, "value": value})
        data = resp.json()
    if data.get("ok"):
        await update.message.reply_text(
            f"✅ `{key}` → *{data['value']}*",
            parse_mode="Markdown"
        )
    else:
        await update.message.reply_text(f"❌ {data.get('error')}")


@authorized
async def cmd_insertlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/insertlink <link> <description> — store affiliate link"""
    raw = extract_instructions(update.message.text)
    if not raw:
        await update.message.reply_text(
            "Usage: `/insertlink <link> <description>`\n"
            "Example: `/insertlink https://example.com/product Portable blender under $20`",
            parse_mode="Markdown"
        )
        return

    parts = raw.split(None, 1)
    if len(parts) < 2:
        await update.message.reply_text(
            "❌ Need both link and description.\n"
            "`/insertlink <link> <description>`",
            parse_mode="Markdown"
        )
        return

    link, description = parts[0], parts[1]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{ENGINE_URL}/links",
            json={"link": link, "description": description}
        )
        data = resp.json()
    await update.message.reply_text(
        f"✅ Link #{data['id']} saved\n"
        f"🔗 `{link}`\n"
        f"📝 {description}",
        parse_mode="Markdown"
    )


@authorized
async def cmd_links(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/links — list all affiliate links with status"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/links")
        data = resp.json()

    if not data["links"]:
        await update.message.reply_text("📭 No affiliate links yet. Use /insertlink to add.")
        return

    msg = f"🔗 *Affiliate Links* ({data['count']})\n\n"
    for item in data["links"]:
        icon = "✅" if item["status"] == "done" else "⏳"
        msg += f"{icon} *#{item['id']}* [{item['status']}]\n"
        msg += f"   {item['link']}\n"
        msg += f"   _{item['description'][:80]}_\n\n"
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_deletelink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/deletelink <id> — remove affiliate link"""
    args = context.args
    if not args:
        await update.message.reply_text("Usage: `/deletelink <id>`", parse_mode="Markdown")
        return
    try:
        link_id = int(args[0])
    except ValueError:
        await update.message.reply_text("❌ ID must be a number.")
        return
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/links/delete", json={"id": link_id})
        data = resp.json()
    if data.get("deleted"):
        await update.message.reply_text(f"🗑️ Link #{link_id} deleted.")
    else:
        await update.message.reply_text(f"❌ Link #{link_id} not found.")


@authorized
async def cmd_diary_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/diary_week — 7-day digest"""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{ENGINE_URL}/diary/week")
        d = resp.json()
    await update.message.reply_text(d["summary"], parse_mode="Markdown")


@authorized
async def cmd_muhasabah(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/muhasabah — Trigger self-reflection analysis"""
    await update.message.reply_text("🔍 Running muhasabah... (analyzing recent posts)")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{ENGINE_URL}/muhasabah")
            data = resp.json()
    except Exception as e:
        await update.message.reply_text(f"❌ Muhasabah failed: {e}")
        return

    if data.get("status") == "skip":
        await update.message.reply_text("📭 No engagement data to analyze. Try again after a few days of posting.")
        return
    if data.get("status") == "error":
        await update.message.reply_text(f"❌ Error: {data.get('reason')}")
        return

    ach = data.get("achievement", {})
    total = ach.get("total", 0)
    hit = ach.get("hit_target", 0)
    hit_rate = (hit / total * 100) if total > 0 else 0

    analysis = data.get("analysis", "")
    # Sanitize Gemini markdown for Telegram compatibility
    # Telegram Markdown doesn't support ### headers or ``` blocks
    import re
    analysis = re.sub(r"^#{1,3}\s*", "", analysis, flags=re.MULTILINE)  # strip # headers
    analysis = analysis.replace("```", "")  # strip code blocks
    analysis = analysis.replace("**", "*")  # Gemini **bold** → Telegram *bold*

    msg = (
        f"*Muhasabah Complete*\n\n"
        f"*Target Achievement:*\n"
        f"Hit: {hit}/{total} ({hit_rate:.0f}%)\n"
        f"Avg score: {ach.get('avg_score', 0)} (target: {ach.get('avg_target', 0)})\n"
        f"Next target: {data.get('current_target', 0)}\n"
        f"Lessons extracted: {data.get('lessons_extracted', 0)}\n\n"
        f"*Analysis:*\n{analysis}"
    )

    # Telegram limit 4096 chars — chunk if needed
    chunks = [msg[i:i+3900] for i in range(0, len(msg), 3900)]
    for chunk in chunks:
        try:
            await update.message.reply_text(chunk, parse_mode="Markdown")
        except Exception:
            await update.message.reply_text(chunk)


@authorized
async def cmd_muhasabah_lessons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/muhasabah_lessons — View active self-learned lessons"""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{ENGINE_URL}/muhasabah/lessons")
        data = resp.json()

    lessons = data.get("lessons", [])
    if not lessons:
        await update.message.reply_text("📭 No lessons yet. Run /muhasabah first.")
        return

    type_labels = {"success": "✅", "avoid": "🚫", "timing": "⏰", "hook": "🪝"}
    lines = [f"*Active Lessons ({len(lessons)}):*\n"]
    for l in lessons:
        icon = type_labels.get(l["type"], "📝")
        lines.append(f"{icon} {l['lesson']}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


@authorized
async def cmd_muhasabah_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/muhasabah_target — View current target & hit rate"""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{ENGINE_URL}/muhasabah/target")
        data = resp.json()

    ach = data.get("achievement", {})
    total = ach.get("total", 0)
    hit = ach.get("hit_target", 0)
    hit_rate = (hit / total * 100) if total > 0 else 0
    msg = (
        f"*Engagement Target*\n\n"
        f"Current target: *{data.get('current_target', 0)}*\n"
        f"(Rolling 7-day avg x 1.1, min 5.0)\n\n"
        f"*Last 7 days:*\n"
        f"Posts: {total}\n"
        f"Hit target: {hit}/{total} ({hit_rate:.0f}%)\n"
        f"Avg score: {ach.get('avg_score', 0)}\n"
        f"Avg target: {ach.get('avg_target', 0)}"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_removerule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/removerule <id> — Remove rule"""
    if not context.args:
        await update.message.reply_text("Usage: /removerule <id>")
        return
    try:
        rule_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid id")
        return
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/rules/delete", json={"id": rule_id})
        data = resp.json()
    if data.get("deleted"):
        await update.message.reply_text(f"🗑️ Rule #{rule_id} removed")
    else:
        await update.message.reply_text(f"❌ Rule #{rule_id} not found")


@authorized
async def cmd_ideas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ideas — List pending ideas queue"""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{ENGINE_URL}/ideas")
        data = resp.json()
    if not data["ideas"]:
        await update.message.reply_text("📭 No pending ideas.")
        return
    msg = f"📦 *Pending Ideas* ({data['count']}):\n\n"
    for item in data["ideas"]:
        kind = "🧵" if item["long_form"] else "📝"
        preview = item["content"][:80] + ("..." if len(item["content"]) > 80 else "")
        msg += f"{kind} *#{item['id']}*: {preview}\n"
    msg += "\n_Delete: /deleteidea <id>_"
    await update.message.reply_text(msg, parse_mode="Markdown")


@authorized
async def cmd_deleteidea(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/deleteidea <id> — Remove idea from queue"""
    if not context.args:
        await update.message.reply_text("Usage: /deleteidea <id>")
        return
    try:
        idea_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid id")
        return
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{ENGINE_URL}/ideas/delete", json={"id": idea_id})
        data = resp.json()
    if data.get("deleted"):
        await update.message.reply_text(f"🗑️ Idea #{idea_id} deleted")
    else:
        await update.message.reply_text(f"❌ Idea #{idea_id} not found or already used")


@authorized
async def cmd_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /reply — Check & auto-reply to recent mentions/replies (manual trigger).
    Uses same guards as scheduled engage_new_repliers (own-username, owner-replied,
    daily rate limit). Per-reply dedup via replied_to table.
    """
    await update.message.reply_text("🔍 Checking mentions...")

    # Long timeout: each reply ~15-30s (Gemini + Threads API + 3s sleep), up to 10/day cap
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            resp = await client.post(f"{ENGINE_URL}/auto_reply")
            data = resp.json()
    except Exception as e:
        await update.message.reply_text(f"❌ Engine error: {e}")
        return

    # Surface engine errors
    if data.get("error"):
        await update.message.reply_text(f"❌ Auto-reply failed: {data['error']}")
        return

    replies = data.get("replies") or []
    skipped = data.get("skipped") or []
    failed = data.get("failed") or []

    if not replies and not skipped and not failed:
        await update.message.reply_text("No new mentions to reply to.")
        return

    # Build summary message
    lines = []
    if replies:
        lines.append(f"📨 Replies sent ({len(replies)}):")
        for r in replies:
            user = r.get("to_user", "?")
            content = (r.get("content") or "")[:100]
            lines.append(f"-> @{user}: {content}")
    if failed:
        lines.append(f"\n⚠️ Failed ({len(failed)}) — will retry next run:")
        for f in failed[:10]:
            lines.append(f"- @{f.get('user','?')}: {f.get('reason','?')}")
        if len(failed) > 10:
            lines.append(f"...and {len(failed)-10} more")
    if skipped:
        lines.append(f"\nSkipped ({len(skipped)}):")
        for s in skipped[:10]:
            lines.append(f"- @{s.get('user','?')}: {s.get('reason','?')}")
        if len(skipped) > 10:
            lines.append(f"...and {len(skipped)-10} more")

    msg = "\n".join(lines)

    # Send as plain text (no parse_mode) to avoid Markdown parse errors from
    # underscores/asterisks in dynamic reply content or usernames.
    try:
        await update.message.reply_text(msg)
    except Exception as e:
        logger.error(f"[cmd_reply] send failed: {e}")
        await update.message.reply_text(f"❌ Send failed: {e}")


@authorized
async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/status — Show today's post count & stats"""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{ENGINE_URL}/status")
        data = resp.json()

    await update.message.reply_text(
        f"📊 *Status*\n\n"
        f"Posts today: {data['posts_today']}\n"
        f"Replies today: {data['replies_today']}\n"
        f"Next auto-post: {data['next_post_time']}\n"
        f"Token usage: {data['tokens_used']} (free tier)",
        parse_mode="Markdown"
    )


@authorized
async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/schedule on|off — Toggle auto-posting"""
    if not context.args:
        await update.message.reply_text("Usage: /schedule on|off")
        return

    action = context.args[0].lower()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{ENGINE_URL}/schedule", json={"enabled": action == "on"})

    status = "✅ ON" if action == "on" else "⛔ OFF"
    await update.message.reply_text(f"Auto-posting: {status}")


@authorized
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Freestyle text = quick post request. If pending refine, treat as feedback."""
    text = update.message.text

    # Check if this is feedback for a pending refine
    pending_draft = context.user_data.pop("refine_draft_id", None)
    if pending_draft:
        await update.message.reply_text("⏳ Refining draft with your feedback...")
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{ENGINE_URL}/regen", json={
                "draft_id": pending_draft,
                "feedback": text
            })
            data = resp.json()
        if data.get("error"):
            await update.message.reply_text(f"❌ {data['error']}")
            return
        # Render new draft with buttons
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Post", callback_data=f"approve:{pending_draft}"),
                InlineKeyboardButton("❌ Cancel", callback_data=f"reject:{pending_draft}"),
            ],
            [
                InlineKeyboardButton("🔄 Regenerate", callback_data=f"regen:{pending_draft}"),
                InlineKeyboardButton("💬 Refine", callback_data=f"refine:{pending_draft}"),
            ]
        ])
        if data.get("is_chain"):
            header = f"📝 *Refined Draft* (thread chain, {data.get('parts_count')} parts)*:*"
        else:
            label = "long-form" if data.get("long_form") else "short"
            header = f"📝 *Refined Draft* ({label}, {len(data['content'])} chars)*:*"
        await update.message.reply_text(
            f"{header}\n\n{data['content']}\n\n_Feedback applied: {text[:80]}_",
            parse_mode="Markdown",
            reply_markup=keyboard
        )
        return

    # Default: freestyle post request
    await update.message.reply_text("⏳ Generating from your input...")
    await _generate_and_preview(update, text, long_form=False)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle approve/reject/regen buttons"""
    # Auth check
    if not _is_authorized(update):
        uid = update.effective_user.id if update.effective_user else "?"
        logger.warning(f"[AUTH] Unauthorized callback: user_id={uid}")
        return
    query = update.callback_query
    await query.answer()

    action, value = query.data.split(":", 1)

    if action == "approve":
        await query.edit_message_text("⏳ Publishing...")
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(f"{ENGINE_URL}/publish", json={"draft_id": value})
            data = resp.json()

        if data.get("success"):
            x_info = f"\n{data['x_status']}" if data.get("x_status") else ""
            link = data.get("permalink", "")
            # Wrap URL in backticks so Markdown doesn't parse `_` in post short-codes as italic
            link_line = f"\n\nThreads: `{link}`" if link else ""
            pids = data.get("post_ids")
            if pids and len(pids) > 1:
                msg = f"✅ *Thread Posted!* ({len(pids)} parts){link_line}{x_info}"
            else:
                msg = f"✅ *Posted!*\n\n{data['content']}{link_line}{x_info}"
            try:
                await query.edit_message_text(msg, parse_mode="Markdown")
            except Exception as e:
                # Fallback: send as plain text if Markdown parse fails (e.g. unmatched _ or *)
                logger.warning(f"[approve] Markdown parse failed, falling back to plain: {e}")
                plain = msg.replace("`", "").replace("*", "")
                try:
                    await query.edit_message_text(plain)
                except Exception as e2:
                    logger.error(f"[approve] plain text edit also failed: {e2}")
        else:
            await query.edit_message_text(f"❌ Failed: {data.get('error')}")

    elif action == "reject":
        # Track rejection
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    f"{ENGINE_URL}/track_action",
                    json={"draft_id": value, "action": "rejected"}
                )
        except Exception:
            pass
        await query.edit_message_text("❌ Cancelled.")

    elif action == "acceptrule":
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{ENGINE_URL}/memory/accept_rule",
                json={"theme": value}
            )
            d = resp.json()
        if d.get("ok"):
            await query.edit_message_text(
                f"✅ Rule accepted: _{d['rule']}_\n\n"
                f"Will be injected into all future posts.",
                parse_mode="Markdown"
            )
        else:
            await query.edit_message_text(f"❌ {d.get('error')}")

    elif action == "skiprule":
        await query.edit_message_text(f"⏸ Rule skipped ({value})")

    elif action == "regen":
        await query.edit_message_text("⏳ Regenerating...")
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{ENGINE_URL}/regen", json={"draft_id": value})
            data = resp.json()
        await _render_draft(query, value, data, long_form_hint=data.get("long_form"))

    elif action == "refine":
        # Store draft_id in user_data, wait for next text message as feedback
        context.user_data["refine_draft_id"] = value
        await query.message.reply_text(
            "💬 Send your feedback to refine this draft.\n\n"
            "_Examples: less sarcasm, add a personal angle, make it shorter, etc_",
            parse_mode="Markdown"
        )


async def _render_draft(query, draft_id: str, data: dict, long_form_hint=None):
    """Render draft preview with buttons (used by regen + refine)"""
    if data.get("error"):
        await query.edit_message_text(f"❌ {data['error']}")
        return
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Post", callback_data=f"approve:{draft_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"reject:{draft_id}"),
        ],
        [
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"regen:{draft_id}"),
            InlineKeyboardButton("💬 Refine", callback_data=f"refine:{draft_id}"),
        ]
    ])
    if data.get("is_chain"):
        header = f"📝 *New Draft* (thread chain, {data.get('parts_count')} parts)*:*"
    else:
        label = "long-form" if (long_form_hint if long_form_hint is not None else data.get("long_form")) else "short"
        header = f"📝 *New Draft* ({label}, {len(data['content'])} chars)*:*"
    msg = f"{header}\n\n{data['content']}"
    try:
        await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=keyboard)
    except Exception as e:
        # Fallback: dynamic content may contain unmatched _ or * — send plain
        logger.warning(f"[render_draft] Markdown parse failed, falling back to plain: {e}")
        plain = msg.replace("*", "").replace("_", "")
        try:
            await query.edit_message_text(plain, reply_markup=keyboard)
        except Exception as e2:
            logger.error(f"[render_draft] plain text edit also failed: {e2}")


# ── Notification handler (engine calls this) ───────────
async def send_notification(app, message: str):
    """Called by engine to notify about auto-posts"""
    try:
        await app.bot.send_message(chat_id=CHAT_ID, text=message, parse_mode="Markdown")
    except Exception as e:
        # Fallback: message may contain unmatched _ or * (e.g. URL with underscore in post short-code)
        logger.warning(f"[notify] Markdown parse failed, falling back to plain: {e}")
        plain = message.replace("*", "").replace("_", "")
        try:
            await app.bot.send_message(chat_id=CHAT_ID, text=plain)
        except Exception as e2:
            logger.error(f"[notify] plain text send also failed: {e2}")


# ── Main ────────────────────────────────────────────────
def main():
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CommandHandler("longpost", cmd_longpost))
    app.add_handler(CommandHandler("idea", cmd_idea))
    app.add_handler(CommandHandler("idealong", cmd_idea))
    app.add_handler(CommandHandler("ideas", cmd_ideas))
    app.add_handler(CommandHandler("deleteidea", cmd_deleteidea))
    app.add_handler(CommandHandler("rule", cmd_rule))
    app.add_handler(CommandHandler("rules", cmd_rules))
    app.add_handler(CommandHandler("removerule", cmd_removerule))
    app.add_handler(CommandHandler("memory", cmd_memory))
    app.add_handler(CommandHandler("analytics", cmd_analytics))
    app.add_handler(CommandHandler("feedback_themes", cmd_feedback_themes))
    app.add_handler(CommandHandler("suggest_rules", cmd_suggest_rules))
    app.add_handler(CommandHandler("diary", cmd_diary))
    app.add_handler(CommandHandler("diary_week", cmd_diary_week))
    app.add_handler(CommandHandler("muhasabah", cmd_muhasabah))
    app.add_handler(CommandHandler("muhasabah_lessons", cmd_muhasabah_lessons))
    app.add_handler(CommandHandler("muhasabah_target", cmd_muhasabah_target))
    app.add_handler(CommandHandler("config", cmd_config))
    app.add_handler(CommandHandler("insertlink", cmd_insertlink))
    app.add_handler(CommandHandler("links", cmd_links))
    app.add_handler(CommandHandler("deletelink", cmd_deletelink))
    app.add_handler(CommandHandler("reply", cmd_reply))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    # Register commands ONLY visible to authorized chat (scoped).
    # Default scope set to empty — unauthorized users see no menu.
    async def _register_commands(application):
        bot_commands = [BotCommand(cmd, short) for cmd, short, _ in COMMANDS]
        # Clear global default (unauthorized users)
        await application.bot.delete_my_commands(scope=BotCommandScopeDefault())
        # Set only for authorized chat
        await application.bot.set_my_commands(
            bot_commands,
            scope=BotCommandScopeChat(chat_id=int(CHAT_ID))
        )
        logger.info(f"Registered {len(bot_commands)} commands (scoped to chat {CHAT_ID} only)")

    app.post_init = _register_commands

    logger.info("🤖 Telegram bot started")
    app.run_polling()


if __name__ == "__main__":
    main()
