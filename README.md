# Emil – persönlicher KI-Assistent (Skelett)

Ein persönlicher Assistent, den du per **WhatsApp oder Telegram** anschreibst, per Text
oder Sprachnachricht. Er verwaltet Kalender, E-Mails, Notizen, To-dos und Ausgaben,
schickt dir morgens ein Briefing und denkt proaktiv mit.

Das hier ist das **Skelett**: die komplette Logik, ohne Daten von irgendwem.
Du trägst deine eigenen Zugangsdaten in eine `.env` ein und es läuft auf deinem Rechner.

> **Neu hier?** Die Schritt-für-Schritt-Einrichtung steht in **[SETUP.md](SETUP.md)** –
> geschrieben als Rezept, das du auch direkt einem Coding-Agenten (Claude Code, Cursor …)
> geben kannst.

---

## Architektur

Eine Nachricht läuft immer denselben Weg:

```
WhatsApp / Telegram
        |
   bot/*.py            Kanal-Adapter: Whitelist, Voice -> Text, Text -> Voice
        |
 agents/orchestrator   entscheidet: selbst antworten oder delegieren?
        |
   +----+----+----------------+----------------+
   |         |                |                |
sekretaer  capture         research          admin
Kalender   To-dos          Websuche          Rechnungen
E-Mail     Notizen         Links lesen       Ausgaben
Obsidian   Erinnerungen                      Fälligkeiten
        |
integrations/*.py       CalDAV, IMAP, SMTP, Obsidian, Luma, Websuche
        |
   db/store.py          SQLite (data/assistant.db)
```

| Ordner | Was drin liegt |
|---|---|
| `main.py` | Startet Bot, Dashboard und die Hintergrund-Schleifen |
| `bot/` | Telegram- und WhatsApp-Adapter (Whitelist, Medien, Audio) |
| `agents/` | Orchestrator + vier Sub-Agents, jeder mit eigenem Prompt und Tools |
| `core/` | Die eigentliche Logik: Briefing, Manager, E-Mail-Wächter, Events, Kontakte, Pakete, Einstellungen, Sprache |
| `integrations/` | Anbindung nach außen: Kalender, IMAP, SMTP, Obsidian, Luma, Websuche |
| `db/` | SQLite-Schema und Zugriff, Nachrichten-Log |
| `web/` | Dashboard (aiohttp + eine HTML-Datei, kein Build-Schritt) |
| `scripts/` | Optionale Mac-Bridge (Obsidian-Sync, Erinnerungen, Luma-Anmeldung) |
| `tests/` | 155 Tests, laufen ohne Netz und ohne API-Key |

**Zwei Konfigurationsebenen:**

- `.env` – Secrets und Infrastruktur (Keys, Passwörter, Pfade). Wird nie committed.
- `data/settings.json` – Verhalten (Persona, Ton, Briefing-Umfang, eigene Regeln).
  Änderbar im Dashboard, wird **pro Nachricht frisch geladen**, gilt sofort ohne Neustart.

---

## Was Emil kann

**Sekretär**
Termine anlegen, auflisten, löschen (CalDAV, z.B. iCloud oder Nextcloud).
E-Mails lesen und zusammenfassen (IMAP, zwei Konten), Mails in deinem Namen senden (SMTP).
Obsidian-Notizen suchen, lesen, anlegen.

**Capture**
To-dos, Ideen und Notizen merken, auflisten, abhaken. Erinnerungen setzen.

**Research**
Websuche mit Quellenangabe, einzelne Links lesen und zusammenfassen.

**Admin**
Rechnungen per Foto oder PDF erfassen (Vision), Fälligkeiten im Blick behalten,
Ausgaben erfassen (manuell oder per Webhook vom Handy).

**Automatisch im Hintergrund**
- Morgen-Briefing zur eingestellten Stunde: Termine, neue Mails, To-dos, fällige Rechnungen
- E-Mail-Wächter: prüft regelmäßig neue Mails, trägt erkannte Termine in den Kalender ein
- Paket-Radar: erkennt Sendungsnummern in Mails und meldet Statuswechsel
- Kontakt-Erfassung: Screenshot eines Profils schicken, Emil legt eine Notiz an
- Event-Scout: scannt hinterlegte Luma-/ICS-Quellen und schlägt passende Events vor
- Manager: schaut auf offene To-dos und schlägt konkrete nächste Schritte vor

Alles Optionale schaltet sich selbst ab, wenn die passenden Werte in der `.env` fehlen.
Ohne Obsidian-Pfad landen Notizen einfach in der Datenbank, ohne CalDAV sagt der
Sekretär, dass der Kalender nicht verbunden ist.

---

## Schnellstart

```bash
cp .env.example .env          # dann .env ausfüllen (mindestens Telegram + OpenAI)
uv venv --python 3.12         # oder: python3.12 -m venv .venv
uv pip install -r requirements.txt
.venv/bin/python main.py
```

Dashboard: http://127.0.0.1:8300
Tests: `.venv/bin/python -m pytest`

Zum Ausprobieren ohne Kosten: `MOCK_LLM=true` in der `.env` – dann laufen alle Wege
durch, aber es geht kein Aufruf an OpenAI raus.

Ausführlich, mit allen Zugangsdaten einzeln erklärt: **[SETUP.md](SETUP.md)**

---

## Kosten

Der einzige bezahlte Dienst ist die OpenAI API. Spracherkennung (faster-whisper) und
Sprachausgabe (edge-tts) laufen lokal und kostenlos. Es braucht keinen Server: der Bot
holt seine Nachrichten per Long Polling ab, das läuft auf jedem Laptop.

## Sicherheit

- Beide Kanäle haben eine **Whitelist**: Telegram prüft die User-ID, WhatsApp die
  Telefonnummer. Alles andere wird still ignoriert.
- Secrets stehen ausschließlich in der `.env`, nie im Code. Die `.env` ist in
  `.gitignore` – wenn doch mal ein Key im Repo landet, hilft nur: Key neu erzeugen.
- Das Dashboard hört standardmäßig nur auf `127.0.0.1`. Soll es von außen erreichbar
  sein, ist `DASHBOARD_PASSWORD` Pflicht, sonst bleibt es lokal.
- Der Ausgaben-Webhook prüft ein eigenes Secret und antwortet ohne dieses mit 503.

## Umbenennen

Der Assistent heißt hier Emil. Der Name steht in Prompts, im Dashboard und in ein paar
Dateinamen unter `scripts/`. Im Dashboard unter „Anpassen" lässt sich der Anzeigename
ohne Codeänderung setzen.
