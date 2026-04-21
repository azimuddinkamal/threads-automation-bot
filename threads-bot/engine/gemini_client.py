import os
import json
import httpx
import logging
from pathlib import Path

import style_learner
import preferences
import muhasabah

logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

# Load style prompt once
STYLE_PROMPT = Path("/app/style_prompt.txt").read_text(encoding="utf-8")


def _full_style_prompt() -> str:
    """Base style prompt + community voice samples + persona rules"""
    return (
        STYLE_PROMPT
        + style_learner.build_style_injection()
        + preferences.get_rules_text_sync()
        + muhasabah.build_lessons_injection()
    )


async def generate_post(
    topic: str = None,
    context: str = None,
    long_form: bool = False,
    autonomous_context: dict = None,
    avoid_recent: list = None,
    use_web_search: bool = False,
    use_threads_filter: bool = False,
    affiliate_link: dict = None,
) -> str | list[str]:
    """Generate a Threads post using Gemini Flash.
    Returns str for short post, or list[str] (chain parts) if long_form=True.
    """

    if topic:
        # Short input = topic (give Gemini creative freedom)
        # Long input = detailed instructions (follow strictly)
        is_detailed = len(topic) > 60 or "\n" in topic or "http" in topic.lower()

        if is_detailed:
            user_prompt = (
                f"User instructions (follow STRICTLY):\n---\n{topic}\n---\n\n"
                f"Write a Threads post based on the instructions above. Rules:\n"
                f"- If there's a URL/link, INCLUDE it verbatim in the post (don't shorten/omit).\n"
                f"- If there are specific requirements (price, discount, mention, etc), include them.\n"
                f"- Maintain the persona voice from the style prompt. Stay casual and human."
            )
        else:
            user_prompt = (
                f"Topic: {topic}\n\n"
                f"Write a Threads post about this topic as the persona. "
                f"Creative freedom: observation, open question, soft opinion, or relatable scenario. "
                f"Follow the Hook > Context > CTA structure. "
                f"Maintain the persona voice from the style prompt."
            )
    elif autonomous_context:
        # Autonomous mode: AI picks topic itself based on day/time context
        ctx = autonomous_context
        weekend_note = (
            "Today is a WEEKEND (Sat/Sun), vibe is more relaxed, personal time, weekend life."
            if ctx.get("is_weekend")
            else "Today is a WEEKDAY, vibe is daily grind, work-life balance, productivity."
        )
        avoid_block = ""
        if avoid_recent:
            recent_list = "\n".join(f"- {t}" for t in avoid_recent[:8] if t)
            avoid_block = (
                f"\n\nRECENT POSTS (DON'T repeat these themes):\n{recent_list}\n"
            )
        user_prompt = (
            f"## Current Posting Context:\n"
            f"- Day: {ctx.get('day_name')} ({'weekend' if ctx.get('is_weekend') else 'weekday'})\n"
            f"- Time: {ctx.get('hour'):02d}:00 ({ctx.get('time_label')})\n"
            f"- Mood: {ctx.get('mood_hint')}\n\n"
            f"{weekend_note}\n"
            f"{avoid_block}\n"
            f"## Task:\n"
            f"Write a post as the persona. You have FULL CREATIVE FREEDOM. Pick ONE format from the Content Menu "
            f"(observation / open question / empathetic acknowledgement / soft opinion / "
            f"relatable scenario / reflection / mini-tip self-care / aspirational dream / feel-good moment / "
            f"**practical tips / encouragement / humor-jokes / inspiration / storytelling / light provocation**). "
            f"MUST follow Hook > Context > CTA structure.\n\n"
            f"GUIDANCE:\n"
            f"- MUST vary content type! Don't always post observations or reflections. Mix it up with tips, humor, inspiration, stories, dreams, light provocation, etc.\n"
            f"- Practical tips that the audience can immediately apply are always welcome.\n"
            f"- Warm encouragement (not cliche motivational poster quotes).\n"
            f"- Light relatable humor about everyday life.\n"
            f"- Inspiring observations about positive trends and personal growth.\n"
            f"- Storytelling scenarios that evoke emotion (warm, funny, bittersweet).\n"
            f"- Light provocation: a question about daily habits + a follow-up that makes people want to defend themselves. Max 1-2x per day.\n"
            f"- Aspirational/feel-good content is always welcome.\n"
            f"- Frame any factual-sounding claims about the persona as dreams/observations/opinions (not real life claims).\n"
            f"- Show empathy for people facing the issues being discussed.\n\n"
            f"HOOK VARIETY (CRITICAL):\n"
            f"- MUST pick a DIFFERENT opener than the previous post.\n"
            f"- DON'T default to the same hook template. Vary it every time.\n"
            f"- Try: 'Has anyone noticed...', 'Honest question...', 'I keep thinking about...', "
            f"'There's something I observe...', 'Quick thought...', 'Imagine if...', "
            f"'Have you ever...', or jump straight into content with no template hook.\n\n"
            f"ENGAGEMENT PSYCHOLOGY (MUST APPLY):\n"
            f"- 1 Post = 1 Message = 1 Takeaway. Don't cram multiple tips, pick ONE and go deep.\n"
            f"- Write so that when someone reposts, they look smart/caring/informed to their own followers (Social Currency).\n"
            f"- Content with 'something most people don't realize' or 'exclusive insight' = high shareability.\n\n"
            f"RED LINES (DON'T BREAK):\n"
            f"- NO slander / naming specific individuals.\n"
            f"- NO harmful / explicit / discriminatory content.\n"
            f"- NO fake DM / fake named friend story (general dreams OK, fake quotes from specific people NOT OK).\n"
        )
    else:
        user_prompt = (
            "Write a Threads post as the persona. You have FULL CREATIVE FREEDOM. Pick ONE format from the Content Menu "
            "(observation / open question / empathetic acknowledgement / soft opinion / "
            "relatable scenario / reflection / mini-tip / aspirational dream / feel-good moment / "
            "practical tips / encouragement / humor-jokes / inspiration / storytelling / light provocation). "
            "Follow Hook > Context > CTA structure. "
            "VARY the hook, DON'T default to the same opener every time. "
            "Red lines: NO slander, NO harmful content, NO fake DM."
        )

    if context:
        user_prompt += f"\n\nAdditional context: {context}"

    if use_web_search:
        threads_hint = (
            "Use site:threads.com filter in search, read what's ACTUALLY trending on Threads in your community."
            if use_threads_filter
            else "Search broadly for viral/trending topics relevant to your audience."
        )
        user_prompt += (
            f"\n\n## WEB SEARCH MODE (use Google Search tool):\n"
            f"BEFORE writing the post, search for trending/viral topics relevant to your audience.\n"
            f"- {threads_hint}\n"
            f"- Focus on: lifestyle, personal growth, relationships, daily life, work-life balance, "
            f"self-care trends, relatable topics.\n"
            f"- AVOID: politics, crime, disasters, celebrity drama, specific individuals, divisive religious topics.\n"
            f"- IF search results are not interesting or all about politics/crime > IGNORE search, "
            f"write a normal persona post.\n"
            f"- IF you find an interesting & safe topic > base your post on it with the persona's observer angle.\n"
            f"- DON'T cite sources or mention 'I just read that...', just post naturally.\n"
        )

    if long_form:
        import random as _r
        num_parts = _r.randint(3, 5)
        user_prompt += (
            f"\n\nWrite a THREAD CHAIN ({num_parts} parts) as the persona. Each part should be SHORT like a normal Threads post.\n"
            f"- Each part MAX 260 characters (SHORT, punchy, standalone).\n"
            f"- Parts connected, flow from one to the next.\n"
            f"- First part: hook that grabs attention.\n"
            f"- Middle parts: develop the observation/story step by step, show empathy.\n"
            f"- Last part: CTA, question for audience.\n"
            f"Keep the persona voice, casual and human.\n\n"
            f"OUTPUT FORMAT (EXACTLY, {num_parts} parts, separated by ===BREAK===):\n"
            f"<part 1 text>\n===BREAK===\n<part 2 text>\n===BREAK===\n...\n\n"
            f"STRICT RULES:\n"
            f"- DON'T add numbering (1/{num_parts}, Part 1, 1., etc) anywhere.\n"
            f"- DON'T add headers or explanation.\n"
            f"- DON'T reference 'part 1', 'part 2' in the content.\n"
            f"- Text content only, flow naturally like a human writing a thread."
        )
        if affiliate_link:
            user_prompt += (
                f"\n\n## AFFILIATE LINK (MUST INCLUDE in this thread):\n"
                f"Link: {affiliate_link['link']}\n"
                f"About: {affiliate_link['description']}\n\n"
                f"RULES for the link:\n"
                f"- MUST include the link VERBATIM in ONE of the parts (preferably last or second-to-last).\n"
                f"- Thread content MUST be related to the product/link. Make the flow natural, not a hard sell.\n"
                f"- Can use storytelling, tips, or recommendation style.\n"
                f"- Example flow: talk about a problem > share solution > 'I found this' / 'check this out' > link.\n"
                f"- Tone stays persona-authentic, casual, like a friend recommending something.\n"
                f"- DON'T write 'affiliate link' or 'sponsored'. Just share naturally.\n"
            )
    else:
        user_prompt += "\n\nKeep the post SHORT (max 280 chars if possible)."

    user_prompt += "\n\nGIVE POST TEXT ONLY. No explanation or options."

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": f"{_full_style_prompt()}\n\n---\n\n{user_prompt}"}]
            }
        ],
        "generationConfig": {
            "temperature": 0.9,
            "topP": 0.95,
            "topK": 40,
            "maxOutputTokens": 2000,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }

    # Enable Google Search grounding for real-time trending topics
    if use_web_search:
        payload["tools"] = [{"google_search": {}}]

    # Web search calls need more time for grounding
    timeout_s = 60 if use_web_search else 30
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        resp = await client.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}",
            json=payload
        )
        resp.raise_for_status()
        data = resp.json()

    # Extract text, with Google Search grounding, parts may contain multiple types
    parts_data = data["candidates"][0]["content"].get("parts", [])
    text_parts = [p["text"] for p in parts_data if "text" in p]
    text = "\n".join(text_parts) if text_parts else ""
    # Clean up, remove quotes if Gemini wraps it
    text = text.strip().strip('"').strip("'")
    # Strip long dashes (em-dash, en-dash) — AI signature
    text = _strip_long_dashes(text)

    if long_form:
        # Split into chain parts
        parts = [p.strip() for p in text.split("===BREAK===") if p.strip()]
        # Strip numbering patterns, truncate to 280 chars (like normal post)
        parts = [_strip_numbering(p)[:280] for p in parts]
        return parts if parts else [text[:280]]

    return text


def _strip_long_dashes(text: str) -> str:
    """Replace em-dash (U+2014) and en-dash (U+2013) with comma.
    Long dashes are an AI signature that should not appear in output."""
    if not text:
        return text
    # ' [em-dash] ' (with spaces) becomes ', '
    text = text.replace(" \u2014 ", ", ").replace(" \u2013 ", ", ")
    # bare em/en dash becomes ','
    text = text.replace("\u2014", ",").replace("\u2013", ",")
    return text


def _strip_numbering(text: str) -> str:
    """Remove leading numbering markers: '1/3', '1/3:', 'Part 1:', '1.', '1)'"""
    import re
    patterns = [
        r"^\s*\d+\s*/\s*\d+\s*[:\-\.]?\s*",   # 1/3, 1/3:, 1 / 3 -
        r"^\s*\[\d+\s*/\s*\d+\]\s*",          # [1/3]
        r"^\s*Part\s*\d+\s*[:\-\.]?\s*",      # Part 1:, Part 1 -
        r"^\s*\d+\s*[.\)]\s+",                # 1. , 1)
    ]
    for p in patterns:
        text = re.sub(p, "", text, flags=re.IGNORECASE)
    return text.strip()


async def generate_reply(
    original_post: str,
    original_author: str,
    thread_context: str = None
) -> str:
    """Generate a reply to someone's post"""

    user_prompt = (
        f"Someone (@{original_author}) wrote this on Threads:\n"
        f'"{original_post}"\n\n'
    )

    if thread_context:
        user_prompt += f"Thread context: {thread_context}\n\n"

    user_prompt += (
        "Write a reply as the persona, natural, like you're scrolling and want to respond.\n"
        "Keep it short. 1-2 sentences is enough.\n"
        "Empathetic, supportive, validate feelings if they shared something heavy.\n"
        "Don't be sycophantic, be real.\n"
        "DON'T use hook templates (Observational/Direct address/HEADLINE). "
        "A reply is not a post, just respond naturally like a chat message.\n"
        "GIVE REPLY TEXT ONLY."
    )

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": f"{_full_style_prompt()}\n\n---\n\n{user_prompt}"}]
            }
        ],
        "generationConfig": {
            "temperature": 0.95,
            "topP": 0.95,
            "maxOutputTokens": 1000,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}",
            json=payload
        )
        resp.raise_for_status()
        data = resp.json()

    text = data["candidates"][0]["content"]["parts"][0]["text"]
    text = text.strip().strip('"').strip("'")
    return _strip_long_dashes(text)
