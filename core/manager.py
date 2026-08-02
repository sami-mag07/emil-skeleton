"""Der Manager: denkt proaktiv mit.

Zwei Jobs:
1. generate_tasks() — schaut auf offene To-dos, Notizen und das Profil des Nutzers und
   schlägt konkrete nächste Schritte als Tasks vor (Tabelle `tasks`).
2. scan_events() — liest Luma-/ICS-Kalender (settings: luma_urls), bewertet
   per LLM, ob ein Event zum Nutzer passt, und legt passende Events als Tasks an.
   Je nach manager_autonomy formuliert er eine Empfehlung (erst fragen) oder
   eine klare Handlungsansage. Selbst anmelden kann er sich bei Luma nicht —
   der Task enthält immer den Link.

Alle Funktionen blockierend — über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from core.llm import get_client
from db import store

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0 (Macintosh) PersonalAgent/1.0"


def _chat_json(config: Config, system: str, user: str) -> dict:
    """Ein LLM-Call mit erzwungener JSON-Antwort."""
    client = get_client(config)
    s = runtime_settings.load(config)
    response = client.chat.completions.create(
        model=runtime_settings.agent_model(config, s),
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object"},
    )
    try:
        return json.loads(response.choices[0].message.content or "{}")
    except json.JSONDecodeError:
        logger.warning("Manager: LLM lieferte kein JSON")
        return {}


def _open_task_keys(config: Config) -> set[str]:
    return {t["title"].strip().lower() for t in store.list_tasks(config.db_path, "open")}


# ------------------------------------------------------------ Tasks aus To-dos

_TASKS_SYSTEM = """Du bist der persönliche Manager deines Nutzers. Du bekommst seine offenen
To-dos, seine letzten Notizen und sein Profil. Mach daraus maximal 5 konkrete,
sofort machbare Tasks (nächste Schritte) — keine vagen Ziele.

Regeln:
- Ein Task = ein konkreter Schritt ("Anruf bei X", "Entwurf für Y schreiben"), auf Deutsch.
- Nichts vorschlagen, was in der Liste "bereits vorgeschlagen" steht.
- why = 1 kurzer Satz, warum JETZT sinnvoll (Priorität, Deadline, Momentum).
- Wenn ein Task direkt aus einem To-do entsteht, gib dessen todo_id an, sonst null.
- Antworte NUR als JSON: {"tasks":[{"title":"...","why":"...","todo_id":123}]}
- Nichts Sinnvolles zu tun? {"tasks":[]}"""


def generate_tasks(config: Config) -> list[dict]:
    """To-dos & Notizen anschauen -> neue Tasks anlegen. Gibt die neuen Tasks zurück."""
    s = runtime_settings.load(config)
    todos = store.list_todos(config.db_path)
    notes = store.list_notes(config.db_path, limit=10)
    existing = _open_task_keys(config)

    if config.mock_llm or (not todos and not notes):
        return []

    user = json.dumps({
        "profil": s.get("interests") or "unbekannt",
        "todos": [{"id": t["id"], "text": t["text"]} for t in todos[:25]],
        "notizen": [n["text"][:200] for n in notes],
        "bereits_vorgeschlagen": sorted(existing),
    }, ensure_ascii=False)

    data = _chat_json(config, _TASKS_SYSTEM, user)
    created: list[dict] = []
    for t in (data.get("tasks") or [])[:5]:
        title = str(t.get("title", "")).strip()[:200]
        if not title or title.lower() in existing:
            continue
        todo_id = t.get("todo_id")
        source = f"todo:{todo_id}" if isinstance(todo_id, int) else "manager"
        task_id = store.add_task(
            config.db_path, title, why=str(t.get("why", "")).strip()[:400], source=source,
        )
        existing.add(title.lower())
        created.append({"id": task_id, "title": title, "why": t.get("why", "")})
    logger.info("Manager: %d neue Tasks", len(created))
    return created


# ------------------------------------------------------- Kennenlern-Interview

_PROFILE_SYSTEM = """Du bist der persönliche Manager deines Nutzers. Er hat dir gerade in einem
Interview Fragen über sich beantwortet. Verdichte die Antworten zu einem kompakten
Profil (max 150 Wörter, Fließtext, dritte Person, Deutsch), das dir künftig hilft,
passende Tasks, Events und Empfehlungen auszuwählen. Konkret bleiben: Namen,
Projekte, Ziele, Interessen, No-Gos. Antworte NUR als JSON: {"profile": "..."}"""


def build_profile(config: Config, answers: list[dict]) -> str:
    """Interview-Antworten -> kompaktes Profil; wird in settings.interests gespeichert
    und (falls Vault konfiguriert) als Notiz in Obsidian abgelegt."""
    qa = "\n".join(
        f"F: {str(a.get('q', ''))[:200]}\nA: {str(a.get('a', ''))[:600]}"
        for a in answers[:15] if str(a.get("a", "")).strip()
    )
    if not qa:
        return ""
    if config.mock_llm:
        profile = qa[:600]
    else:
        data = _chat_json(config, _PROFILE_SYSTEM, qa)
        profile = str(data.get("profile", "")).strip()[:2000]
    if not profile:
        return ""

    runtime_settings.save({"interests": profile}, config)

    if config.obsidian_vault_path:
        try:
            from integrations import obsidian

            obsidian.create_note(
                config, "Emil – Profil",
                "# Emil – Was ich über meinen Nutzer weiß\n\n" + profile +
                "\n\n## Interview-Antworten\n" + qa,
                folder="Emil",
            )
        except Exception:
            logger.exception("Profil-Notiz in Obsidian fehlgeschlagen (Profil ist gespeichert)")
    return profile


# ------------------------------------------------------------ Event-Scout (Luma)

def _fetch(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _unfold_ics(text: str) -> str:
    return text.replace("\r\n ", "").replace("\r\n\t", "").replace("\n ", "").replace("\n\t", "")


def _fmt_dt(raw: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2}))?", raw)
    if not m:
        return raw
    y, mo, d, h, mi = m.groups()
    return f"{y}-{mo}-{d}" + (f" {h}:{mi}" if h else "")


def _parse_ics(text: str) -> list[dict]:
    events = []
    for block in _unfold_ics(text).split("BEGIN:VEVENT")[1:]:
        block = block.split("END:VEVENT")[0]
        def field(name: str) -> str:
            m = re.search(rf"^{name}[^:\n]*:(.*)$", block, re.MULTILINE)
            return m.group(1).strip() if m else ""
        title = field("SUMMARY")
        if not title:
            continue
        events.append({
            "title": title[:200],
            "when": _fmt_dt(field("DTSTART")),
            "url": field("URL"),
            "location": field("LOCATION")[:120],
            "description": field("DESCRIPTION")[:300],
        })
    return events


def _parse_jsonld_events(html: str) -> list[dict]:
    """Luma-Seiten (und viele andere) betten Events als JSON-LD ein."""
    events = []
    for m in re.finditer(
        r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.DOTALL
    ):
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict) or "Event" not in str(item.get("@type", "")):
                continue
            loc = item.get("location") or {}
            events.append({
                "title": str(item.get("name", ""))[:200],
                "when": str(item.get("startDate", ""))[:25].replace("T", " "),
                "url": str(item.get("url", "")),
                "location": str(loc.get("name", "") if isinstance(loc, dict) else loc)[:120],
                "description": str(item.get("description", ""))[:300],
            })
    return [e for e in events if e["title"]]


def _parse_luma_next(html: str) -> list[dict]:
    """Luma-Discover-/Kalender-Seiten (z.B. lu.ma/berlin): Events stecken im
    __NEXT_DATA__-JSON, nicht mehr in JSON-LD. Event-url ist nur ein Slug."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []

    events: list[dict] = []

    def walk(obj) -> None:
        if isinstance(obj, dict):
            ev = obj.get("event")
            if isinstance(ev, dict) and ev.get("name") and ev.get("start_at"):
                geo = ev.get("geo_address_info") or {}
                slug = str(ev.get("url", ""))
                events.append({
                    "title": str(ev["name"])[:200],
                    "when": str(ev["start_at"])[:16].replace("T", " ") + " UTC",
                    "url": f"https://lu.ma/{slug}" if slug and not slug.startswith("http") else slug,
                    "location": str(geo.get("full_address") or geo.get("city_state") or "")[:120],
                    "description": "",
                })
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(data)
    # Duplikate (gleicher Titel + Zeit) rausfiltern
    seen: set[tuple] = set()
    unique = []
    for e in events:
        key = (e["title"], e["when"])
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return unique


_EVENTS_SYSTEM = """Du bist der persönliche Manager deines Nutzers und scoutest Events für ihn.
Du bekommst sein Profil und eine Event-Liste. Bewerte jedes Event: Passt es zu ihm?

Regeln:
- fit = 0-10 (10 = perfekt). Nur Events mit fit >= 7 zurückgeben, maximal 5.
- why = 1 Satz, warum das Event für ihn relevant ist.
- Nichts zurückgeben, was in "bereits_vorgeschlagen" steht.
- Antworte NUR als JSON:
  {"events":[{"title":"...","when":"...","url":"...","fit":8,"why":"..."}]}"""


def scan_events(config: Config) -> list[dict]:
    """Luma-/ICS-Quellen scannen -> passende Events als Tasks anlegen."""
    s = runtime_settings.load(config)
    urls = [u.strip() for u in s.get("luma_urls", "").splitlines() if u.strip()]
    if not urls:
        return []

    found: list[dict] = []
    for url in urls[:5]:
        try:
            text = _fetch(url)
            if "BEGIN:VCALENDAR" in text:
                found += _parse_ics(text)
            else:
                found += _parse_jsonld_events(text) or _parse_luma_next(text)
        except Exception as e:
            logger.warning("Event-Scout: %s nicht lesbar: %s", url, e)
    if not found:
        return []

    existing = _open_task_keys(config)
    if config.mock_llm:
        return []

    user = json.dumps({
        "profil": s.get("interests") or "unbekannt",
        "events": found[:40],
        "bereits_vorgeschlagen": sorted(existing),
    }, ensure_ascii=False)

    data = _chat_json(config, _EVENTS_SYSTEM, user)
    auto = s.get("manager_autonomy") == "auto"
    created: list[dict] = []
    for e in (data.get("events") or [])[:5]:
        title = str(e.get("title", "")).strip()[:200]
        if not title or title.lower() in existing:
            continue
        why = str(e.get("why", "")).strip()[:400]
        advice = "Anmeldung empfohlen — Link öffnen und eintragen." if auto \
            else "Schau es dir an und entscheide, ob du hingehst."
        task_id = store.add_task(
            config.db_path,
            f"Event: {title}" + (f" ({e.get('when')})" if e.get("when") else ""),
            why=f"{why} {advice}".strip(),
            kind="event",
            url=str(e.get("url", ""))[:500],
            source="event-scout",
        )
        existing.add(title.lower())
        created.append({"id": task_id, "title": title,
                        "url": str(e.get("url", ""))[:500],
                        "when": str(e.get("when", ""))[:60]})
    logger.info("Event-Scout: %d passende Events", len(created))
    return created
