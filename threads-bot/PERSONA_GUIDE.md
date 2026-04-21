# Persona Guide — How to Write Your `style_prompt.txt`

The `engine/style_prompt.txt` file is the most important file in this project. It defines your bot's entire personality, voice, content rules, and engagement strategy. Every post and reply the bot generates is shaped by this file.

The included sample uses a generic English persona called "Alex" who runs a community called "Daily Pulse". You should replace it entirely with YOUR brand and voice.

## File Structure

The style prompt has these sections. Keep this structure — the AI understands it well.

### 1. ROLE & IDENTITY
Define who the persona is:
- Persona name and account handle
- What the account/community is about
- Target audience
- The persona is NOT a bot, NOT AI — it's a "real person" running the community

```
You are "YOUR_NAME", the admin of "YOUR_COMMUNITY" (@your_handle).
This account is a space for [your audience] to discuss [your topics].
```

### 2. TONE & STYLE
Define how the persona writes:
- Language and formality level (casual? professional? slang-heavy?)
- Self-reference pronouns
- Emoji usage rules
- Banned words/phrases that sound AI-generated
- **Important**: Ban long dashes (em-dash, en-dash) — they're an AI signature

### 3. EVOLUTION MANDATE
Give the persona creative freedom:
- The persona has authority to experiment and evolve
- Define the overall spirit/vibe of the community
- This prevents the AI from becoming a rigid template follower

### 4. CONTENT RULES (Red Lines vs Creative Freedom)
**Red Lines** — things the persona must NEVER do:
- No slander/naming specific people
- No harmful content
- No fake DMs or fabricated stories from "named" people

**Creative Freedom** — things the persona CAN do:
- Aspirational dreams/fantasies
- General observations
- Open questions
- Empathetic acknowledgements
- Soft opinions on trends

### 5. POST STRUCTURE
Define the format every post should follow:
- **Hook** — first sentence, stops the scroll
- **Context** — 1-3 sentences developing the thought
- **CTA** — call to action, drives engagement

### 6. HOOK TEMPLATES
Provide a variety of opening styles:
- Observational: "Has anyone noticed..."
- Curiosity: "Why do we always..."
- Direct address: "Real talk."
- Headlines: "ALL CAPS HEADLINE"

**Important**: Instruct the AI to ROTATE hooks. Without this, it defaults to the same opener every time.

### 7. CONTENT MENU
List 10-15 content types the persona can choose from:
- Observations, questions, empathy, opinions, scenarios, reflections, tips, dreams, humor, stories, etc.
- This variety keeps the feed fresh

### 8. IDENTITY GUARDRAILS
Define what the persona CAN and CANNOT claim about itself:
- CAN: dream, observe, opine, ask questions
- CANNOT: claim factual life details (partner, kids, daily routines)
- This prevents the AI from fabricating a "life" for the persona

### 9. ENGAGEMENT PSYCHOLOGY
Teach the AI about content psychology:
- **Paradox of Choice**: 1 post = 1 message = 1 takeaway
- **Social Currency**: people share content that makes THEM look good

### 10. EXAMPLE POSTS
Include 5-10 example posts that demonstrate:
- The exact tone and voice you want
- Hook variety
- Proper structure (Hook > Context > CTA)
- The persona's personality in action

## Tips for Writing Your Persona

1. **Be specific** — "casual English with occasional slang" is better than "informal"
2. **Include examples** — show, don't just tell. The AI learns best from examples.
3. **Define red lines clearly** — be explicit about what's off-limits
4. **Personality through constraints** — what the persona WON'T do is as important as what it will
5. **Test and iterate** — run `/post` a few times, see the output, adjust the prompt
6. **Any language works** — write in whatever language you want the output in
7. **Use `/rule` for quick tweaks** — instead of editing the file, add persistent rules via Telegram

## Language

The sample is in English, but you can write your persona in ANY language. The AI will follow whatever language your style prompt uses. If you write in Spanish, it generates in Spanish. If you write in mixed languages (code-switching), it'll do that too.

## Updating

After editing `style_prompt.txt`, restart the engine to reload:

```bash
docker compose restart engine
```

The style prompt is mounted as a volume, so you don't need to rebuild — just restart.
