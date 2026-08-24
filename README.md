# Emil – personal AI assistant (skeleton)

A personal assistant you message via **WhatsApp or Telegram**, by text or
voice message. It manages calendar, emails, notes, to-dos, and expenses,
sends you a briefing in the morning, and thinks along proactively.

This is the **skeleton**: the complete logic, without anyone's data.
You put your own credentials into a `.env` and it runs on your machine.

> **New here?** The step-by-step setup is in **[SETUP.md](SETUP.md)** –
> written as a recipe you can also hand directly to a coding agent (Claude Code, Cursor …).

---

## Architecture

A message always takes the same path:

```
WhatsApp / Telegram
        |
   bot/*.py            channel adapters: whitelist, voice -> text, text -> voice
        |
 agents/orchestrator   decides: answer directly or delegate?
        |
   +----+----+----------------+----------------+
   |         |                |                |
sekretaer  capture         research          admin
Calendar   To-dos          Web search        Invoices
Email      Notes           Read links        Expenses
Obsidian   Reminders                         Due dates
        |
integrations/*.py       CalDAV, IMAP, SMTP, Obsidian, Luma, web search
        |
   db/store.py          SQLite (data/assistant.db)
```

| Folder | What lives there |
|---|---|
| `main.py` | Starts the bot, the dashboard, and the background loops |
| `bot/` | Telegram and WhatsApp adapters (whitelist, media, audio) |
| `agents/` | Orchestrator + four sub-agents, each with its own prompt and tools |
| `core/` | The actual logic: briefing, manager, email watcher, events, contacts, packages, settings, language |
| `integrations/` | Connections to the outside: calendar, IMAP, SMTP, Obsidian, Luma, web search |
| `db/` | SQLite schema and access, message log |
| `web/` | Dashboard (aiohttp + one HTML file, no build step) |
| `scripts/` | Optional Mac bridge (Obsidian sync, reminders, Luma signup) |
| `tests/` | 155 tests, run without network and without an API key |

**Two configuration layers:**

- `.env` – secrets and infrastructure (keys, passwords, paths). Never committed.
- `data/settings.json` – behavior (persona, tone, briefing scope, custom rules).
  Editable in the dashboard, **reloaded fresh for every message**, takes effect immediately without a restart.

---

## What Emil can do

**Sekretär**
Create, list, and delete appointments (CalDAV, e.g. iCloud or Nextcloud).
Read and summarize emails (IMAP, two accounts), send mail on your behalf (SMTP).
Search, read, and create Obsidian notes.

**Capture**
Remember, list, and check off to-dos, ideas, and notes. Set reminders.

**Research**
Web search with sources cited, read and summarize individual links.

**Admin**
Capture invoices from a photo or PDF (vision), keep an eye on due dates,
track expenses (manually or via webhook from your phone).

**Automatically in the background**
- Morning briefing at the configured hour: appointments, new emails, to-dos, invoices due
- Email watcher: regularly checks for new mail, adds detected appointments to the calendar
- Package radar: detects tracking numbers in emails and reports status changes
- Contact capture: send a screenshot of a profile, Emil creates a note
- Event scout: scans configured Luma/ICS sources and suggests matching events
- Manager: looks at open to-dos and suggests concrete next steps

Everything optional switches itself off when the matching values are missing from the `.env`.
Without an Obsidian path, notes simply go into the database; without CalDAV, the
Sekretär says the calendar is not connected.

---

## Quick start

```bash
cp .env.example .env          # then fill in .env (at least Telegram + OpenAI)
uv venv --python 3.12         # or: python3.12 -m venv .venv
uv pip install -r requirements.txt
.venv/bin/python main.py
```

Dashboard: http://127.0.0.1:8300
Tests: `.venv/bin/python -m pytest`

To try it out at no cost: set `MOCK_LLM=true` in the `.env` – all paths then run
through, but no call goes out to OpenAI.

In detail, with every credential explained one by one: **[SETUP.md](SETUP.md)**

---

## Costs

The only paid service is the OpenAI API. Speech recognition (faster-whisper) and
speech output (edge-tts) run locally and for free. No server is needed: the bot
fetches its messages via long polling, which runs on any laptop.

## Security

- Both channels have a **whitelist**: Telegram checks the user ID, WhatsApp the
  phone number. Everything else is silently ignored.
- Secrets live exclusively in the `.env`, never in the code. The `.env` is in
  `.gitignore` – if a key does end up in the repo, the only fix is to generate a new key.
- The dashboard listens only on `127.0.0.1` by default. If it is meant to be reachable
  from outside, `DASHBOARD_PASSWORD` is mandatory, otherwise it stays local.
- The expenses webhook checks its own secret and responds with 503 without it.

## Renaming

The assistant is called Emil here. The name appears in prompts, in the dashboard, and
in a few file names under `scripts/`. In the dashboard under "Anpassen", the display
name can be set without changing code.
