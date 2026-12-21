# 🌍 Live In NBO

**Every event in Nairobi, collected, organised and ready to share, automatically.**

Live In NBO gathers event announcements from Telegram, social media, websites, RSS feeds and posters,
reads them (even the text inside images and videos), files them into a shared Notion calendar, and
prepares ready-to-post graphics for Instagram, newsletters and more. It covers the whole scene, mainstream and underground.

> Status: in development (Phase 2 of 7). Available now: `nbo setup`, `nbo doctor`, `nbo status`,
> `nbo columns`, `nbo add`, `nbo collect` and `nbo listener`. Commands marked *(coming)* arrive in the next updates. Built for Nairobi, designed to grow to more cities.

---

## Why this exists

Event information in Nairobi is scattered: a poster on Instagram, a reel on TikTok, a forwarded WhatsApp
flyer, a ticketing page. Gathering it by hand takes hours every week. Live In NBO does the gathering,
reading and filing for you, so the team can spend its time choosing and sharing.

## How it works

```
  1. COLLECT          2. READ               3. ORGANISE           4. SHARE
 ┌────────────┐     ┌──────────────┐      ┌──────────────┐      ┌──────────────┐
 │ Telegram   │     │ Poster text  │      │ Notion       │      │ Canva        │
 │ Websites   │ ──► │ (OCR)        │ ──►  │ calendar     │ ──►  │ graphics     │
 │ RSS feeds  │     │ Captions     │      │ database     │      │ Newsletter   │
 │ APIs       │     │ Video speech │      │ (no repeats) │      │ digest       │
 │ Uploads    │     │ AI tidy-up   │      │              │      │ Calendar file│
 └────────────┘     └──────────────┘      └──────────────┘      └──────────────┘
```

1. **Collect:** team members forward links, posters and videos to the **Telegram bot**, which replies "✅ Queued". The bot is always listening, so nothing is missed between runs. The system also checks your chosen websites and RSS feeds.
2. **Read:** it pulls out the text from captions, web pages, posters (image-to-text) and videos (speech-to-text), and an AI model turns it into a tidy event record: name, date, time, venue, artists, price, tickets and links.
3. **Organise:** events are added to the **Notion calendar**. The same event shared three times shows up once. Anything the system is unsure about is marked **Needs review** rather than guessed.
4. **Share:** it prepares a file for Canva's **Bulk Create**: upload it and Canva makes every graphic in one go. It also makes simple ready-made images, captions and a weekly "This Week in Nairobi" digest, for different audiences (for example nightlife, family or arts).

All of this runs **automatically twice a week**, and you can also run it any time with one command.

## What's included

| Feature | What it means for you |
|---|---|
| 📨 Telegram inbox | Just forward things to the bot. That's the whole job. |
| 🖼️ Reads posters and videos | No retyping event details from flyers. |
| 🔁 No duplicates | The same event from five sources becomes one entry. |
| 🧐 Review queue | Uncertain details wait for a human check instead of going out wrong. |
| 📅 Calendar export | Anyone can subscribe in Google Calendar or Apple Calendar. |
| 🎨 Ready-made graphics | On-brand visuals per audience and platform. |
| 📊 Run reports | After every run, a summary arrives in the team Telegram chat. |
| 🛡️ Built not to break | A bad link is set aside and retried; it never stops the rest. |
| 🔌 Plug-and-play | New sources and outputs can be added without rewriting the system. |

## Quick start

### 1. What you need
- A Windows computer (Python is installed for you in step 2; a Linux server works too)
- A **Telegram bot** (from @BotFather) and a **Telegram group** for the team
- A **Notion** integration token, with your events database shared with it
- An **Anthropic (Claude) API key**
- **Canva Pro** for Bulk Create graphics (optional)
- About 15 minutes

### 2. Install
Open **PowerShell** in the `live-in-nbo` folder and run these one at a time:
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```
```powershell
uv venv --python 3.11
```
```powershell
uv pip install -e .
```
Close and reopen PowerShell after the first command so it finds `uv`.
From now on, **double-click `Live In NBO.bat`** to open the menu, or type `.venv\Scripts\nbo` followed by a command.

### 3. Set up (guided)
```bash
nbo setup
```
The setup wizard asks for each key one at a time, tests it, and saves it safely on your machine.
It also checks your Notion database and offers to add any missing columns.

### 4. Check everything works
```bash
nbo doctor
```
You'll see a ✅ or ❌ next to each item, with instructions for anything that needs fixing.

### 5. Start the Telegram listener
```bash
nbo listener start
```
This keeps running in the background (no window) and saves everything the team sends the bot.
Telegram only keeps messages for about **24 hours**, so start it again after the laptop restarts
(automatic start at log-on comes in a later update). Check on it any time with `nbo listener status`.

### 6. Run it
```bash
nbo
```
Running `nbo` on its own opens a simple menu. Pick a number and press Enter.
On Windows you can also double-click **`Live In NBO.bat`**.

## Sending events in

**Telegram (the main way).** Share to the team group, or message the bot privately:
- a link to an event post (Instagram, TikTok, X, Facebook, YouTube, a ticket site…)
- a poster or video (photos sent as an album are kept together as one event)
- a forwarded post, or a typed description (mention the bot or start with `/add` in the group)
- reply `/add` to any message in the group to save that message

In the group the bot reacts **👍** when it has saved something and **👌** if it already had it. Normal
chat in the group is ignored. Files over 20 MB can't be downloaded by bots, so it will ask for the
link instead. You can change the reactions to short messages, or silence, in `config.yaml`.

**From the computer.** Links, posters, videos, PDFs, a `.txt` list of links, or a whole folder:
```bash
nbo add https://www.instagram.com/p/... poster.jpg "C:\Users\me\Desktop\Posters"
```
Each link or file becomes its own lead. Add `--together` if they're all about one event, and
`--note "Saturday, 8pm"` to keep extra details with them. Just `nbo add` asks you step by step
(you can drag files into the window).

**Websites and RSS feeds.** List them in `config.yaml` (examples are in the file), then:
```bash
nbo collect
```
The same post shared twice, even as different links (`/reel/…` vs `/p/…`, with or without
`?igsh=…`), is recognised and saved only once.

## Who can use the bot

Anyone in the team's **Telegram group**. Add a person to the group and they can send things to the bot, in
the group or in a private chat. Remove them and they can't. There's no other list to keep up to date.

## Your Notion database

Live In NBO fills in your existing columns: **Date** (the calendar uses this), **Start date and time**,
**End date and time**, **Organizer**, **Lineup**, **Media**, **Source Link**, **Ticket links**,
**Starting Ticket Price** (in KES; 0 means free) and **About**.

`nbo setup` also offers to add a few columns it needs: **Venue**, **Area**, **Category**, **Status**,
**Confidence**, **Event ID** and **Platform**. Use **Status** to approve or reject events right inside Notion.

## Everyday commands

| I want to… | Type |
|---|---|
| Open the menu | `nbo` |
| Add a link or poster myself | `nbo add https://…` or `nbo add poster.jpg` |
| Check websites and RSS feeds now | `nbo collect` |
| Start / stop / check the Telegram bot | `nbo listener start` · `stop` · `status` |
| Watch the bot work in this window | `nbo listener run` (Ctrl+C to stop) |
| See what's happening | `nbo status` |
| Check my Notion columns match | `nbo columns` |
| Process everything now | `nbo run` *(coming)* |
| Preview without changing anything | `nbo run --dry-run` *(coming)* |
| Check uncertain events | `nbo review` *(coming)* |
| Retry things that failed | `nbo retry` *(coming)* |
| See this weekend's events | `nbo events --this-weekend` *(coming)* |
| Make graphics for an audience | `nbo graphics --audience nightlife` *(coming)* |
| Get the weekly digest | `nbo digest` *(coming)* |
| Export to a spreadsheet or calendar | `nbo export --format csv` or `--format ics` *(coming)* |

From Telegram, team members can also send the bot `/status` and `/help` (`/upcoming` and `/review` are coming).

## Settings

There are two settings files:

- **`.env`**: your private keys. Created by `nbo setup`. **Never share it or upload it to GitHub.**
- **`config.yaml`**: everyday settings anyone can edit, such as which websites and RSS feeds to watch, the schedule, audiences and Canva templates.

Venue and artist nicknames (for example `KICC` → *Kenyatta International Convention Centre*) live in
`data/venue_aliases.yaml` and `data/artist_aliases.yaml`. Adding entries makes the results cleaner over time.

## Automatic schedule

By default the pipeline runs **Mondays and Thursdays at 6:00 AM (Nairobi time)**. See or change it with:
```bash
nbo schedule
```
For now it runs on the team laptop using **Windows Task Scheduler**, which `nbo setup` configures for you.
Keep the laptop from sleeping while it's plugged in. Telegram only holds messages for about 24 hours,
so the bot needs to be running at least once a day. Later it moves to a small cloud server (VPS) that never
sleeps. See `docs/DEPLOYMENT.md`.

## Project scope

**In scope (version 1)**
- Collecting from Telegram, websites, RSS, APIs, manual uploads, and links from Instagram, TikTok, X and Facebook
- Reading posters, captions and videos
- Storing in Notion with duplicate handling and a review step
- Canva graphics (or a built-in fallback design), captions and a weekly digest
- Twice-weekly automation with Telegram reports

**Not yet (future ideas)**
- Posting to social media automatically
- A public website or app for event-goers
- Cities beyond Nairobi
- Maps and "events near me"
- Spotting cancellations and date changes automatically

## Good to know

- **Social media limits:** Instagram, TikTok and Facebook restrict automated access. The most reliable route is to forward the post itself (the poster or video, with its caption) to the bot, not just the link. If a link can't be read, the bot will ask you for a screenshot.
- **Canva plans:** fully automatic Canva design needs Canva Enterprise. On Free or Pro, Live In NBO prepares a Bulk Create file instead (Pro), plus its own simple image designs.
- **AI costs:** each run reports roughly what the AI processing cost, and a spending cap can be set in `config.yaml`.
- **Accuracy:** AI and image-to-text reading are good but not perfect. That's what the review queue is for.

## For developers

The system is built from interchangeable **plugins**:

| Plugin type | Job | Examples |
|---|---|---|
| Source | Finds new leads | Telegram, RSS, Web, Instagram, Upload |
| Extractor | Reads a lead | OCR, Transcription, HTML, AI structurer |
| Sink | Saves events | Notion, CSV, ICS |
| Renderer | Makes graphics | Canva, local fallback |
| Notifier | Sends reports | Telegram, email |

To add one, see `docs/ADDING_A_PLUGIN.md`. Run tests with `pytest`. Secrets go in `.env` only, never in code.

## Troubleshooting

| Problem | Try |
|---|---|
| Something's not working | `nbo doctor` |
| The bot doesn't react to messages | `nbo listener status`, then `nbo listener start` |
| "Another program is already receiving this bot's messages" | The listener is already running (maybe on another computer). Run `nbo listener stop` there, or wait a minute and retry |
| The bot only answers commands in the group | Message @BotFather → `/setprivacy` → your bot → **Disable**, then remove and re-add the bot to the group |
| An event is missing | `nbo status`: it may be in **review** or **failed** |
| An event has wrong details | Fix it in `nbo review` or directly in Notion |
| Lots of failures | Check the latest file in `logs/` or send it to the maintainer |

More help: `docs/TROUBLESHOOTING.md`

## Updating to a new version

From the project folder:
```powershell
git stash
```
```powershell
git pull
```
```powershell
git stash pop
```
```powershell
uv pip install -e .
```
`git stash` sets aside your own edits to `config.yaml` (like your column names) so the update can
come in, and `git stash pop` puts them back. If you're running the listener, run
`nbo listener restart` afterwards so it uses the new version.

## Contributing and contact

Maintainer: [your name / team]. Ideas, bugs and new event sources are welcome: open an issue or message the team.

## License

[Choose a license, e.g. MIT]

## For developers

```powershell
uv pip install -e ".[dev]"
```
```powershell
uv run pytest -q
```
```powershell
uv run ruff check .
```
```powershell
uv run mypy
```

Code layout: `src/nbo/core` (models, settings, plugin registry, health checks, link cleaning and
ingest), `src/nbo/storage` (SQLite queue, with versioned upgrades), `src/nbo/listener` (the Telegram
listener and its start/stop control), `src/nbo/plugins` (one folder per plugin kind, e.g. the `rss`
and `web` sources), `src/nbo/cli` (the `nbo` command).
Optional: `pip install pre-commit` then `pre-commit install` to block secrets from being committed.

