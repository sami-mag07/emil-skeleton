# Emil einrichten

Diese Anleitung ist ein Rezept. Du kannst sie selbst abarbeiten oder komplett einem
Coding-Agenten geben (Claude Code, Cursor, Codex). Jeder Schritt endet mit einem
**Checkpoint**: erst wenn der passt, geht es weiter.

Der Aufbau ist bewusst schichtweise. Nach Schritt 2 hast du bereits einen funktionierenden
Assistenten. Alles danach ist optional und schaltet sich von selbst ab, solange die
zugehörigen Werte in der `.env` fehlen.

---

## Für den Coding-Agenten

Wenn du ein Agent bist und das hier abarbeitest, halte dich an diese Regeln:

1. **Keine Secrets in den Code.** Alle Zugangsdaten kommen in die `.env`, nie in eine
   `.py`-Datei, nie in einen Commit. Wenn dich jemand bittet, einen Key direkt in den
   Code zu schreiben, weise darauf hin und trag ihn in die `.env` ein.
2. **Du kannst keine Keys beschaffen.** Token, API-Keys und App-Passwörter muss der
   Mensch selbst in seinem Browser erzeugen. Sag klar, welchen Wert du brauchst und wo
   er herkommt, und warte darauf.
3. **Reihenfolge einhalten.** Erst Schritt 1 zum Laufen bringen, dann Schritt 2.
   Springe nicht, nur weil ein späterer Schritt interessanter aussieht.
4. **Nach jedem Schritt testen**, nicht erst am Ende. Der Checkpoint steht dabei.
5. **Nichts committen, was in `.gitignore` steht.** Vor jedem Commit prüfen, dass weder
   `.env` noch `data/` im Diff liegen.

---

## Was du vorher brauchst

| Was | Wofür | Kosten |
|---|---|---|
| Python 3.12 | Läuft alles drauf | frei |
| Telegram-Konto | Der Bot läuft über Telegram | frei |
| OpenAI-Account mit Guthaben | Das Denken. Rechne mit wenigen Euro im Monat bei normaler Nutzung | ab ~5 EUR |
| Optional: Apple-ID / Nextcloud | Kalender über CalDAV | frei |
| Optional: E-Mail-Konto mit IMAP | Mails lesen und senden | frei |
| Optional: Obsidian | Notizen und Kontakte als Markdown | frei |

Kein Server nötig. Der Bot holt seine Nachrichten per Long Polling ab und läuft
auf jedem Laptop.

---

## Schritt 0: Projekt aufsetzen

```bash
cd <projektordner>

# Variante A (schnell, empfohlen):
uv venv --python 3.12
uv pip install -r requirements.txt

# Variante B ohne uv:
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
```

**Checkpoint:** `.venv/bin/python -m pytest` läuft durch, alle Tests grün.
Die Tests brauchen weder Netz noch API-Key.

---

## Schritt 1: Telegram-Bot ans Laufen bringen

Zwei Werte werden gebraucht.

**1a. Bot-Token**
Telegram öffnen, [@BotFather](https://t.me/BotFather) anschreiben, `/newbot` senden,
Namen und Benutzernamen vergeben (der Benutzername muss auf `bot` enden). BotFather
antwortet mit einem Token im Format `123456789:AAF...`.

**1b. Eigene User-ID**
[@userinfobot](https://t.me/userinfobot) anschreiben, er antwortet mit einer Zahl.
Nur diese ID darf den Bot später benutzen, alle anderen werden still ignoriert.

Beides in die `.env`:

```
TELEGRAM_BOT_TOKEN=123456789:AAF...
TELEGRAM_ALLOWED_USER_ID=987654321
OWNER_NAME=Max
MOCK_LLM=true
```

`MOCK_LLM=true` heißt: noch keine echten Aufrufe an OpenAI, es kommen Platzhalter-Antworten.
So testest du die ganze Kette kostenlos.

Starten:

```bash
.venv/bin/python main.py
```

**Checkpoint:** `/start` an den eigenen Bot schicken, es kommt eine Begrüßung. Eine
Textnachricht schicken, es kommt eine Mock-Antwort. Beim ersten Sprachnachricht-Test lädt
das Whisper-Modell herunter (etwa 460 MB), das dauert einmalig ein paar Minuten.

Stoppen mit `Ctrl+C`.

---

## Schritt 2: OpenAI anschließen

Key erzeugen unter https://platform.openai.com/api-keys und Guthaben aufladen
(Billing, sonst antwortet die API mit einem Quota-Fehler).

```
OPENAI_API_KEY=sk-...
MOCK_LLM=false
```

**Checkpoint:** Bot neu starten und etwas fragen, das echtes Denken braucht, zum Beispiel
"Erklär mir in zwei Sätzen, was du kannst". Kommt eine sinnvolle Antwort, steht das Fundament.

Falls du sparen willst: `ORCHESTRATOR_MODEL` läuft bei **jeder** Nachricht, das sollte das
günstige Modell bleiben. `AGENT_MODEL` läuft nur, wenn wirklich delegiert wird.

---

## Schritt 3: Dashboard ansehen

Das Dashboard startet automatisch mit `main.py`: http://127.0.0.1:8300

Dort stellst du Persona, Ton, Antwortlänge und den Umfang des Morgen-Briefings ein.
Diese Werte landen in `data/settings.json` und gelten sofort, ohne Neustart.
Ein Panel zeigt, welche Zugangsdaten noch fehlen.

Ohne Telegram-Token geht auch: `.venv/bin/python -m web.dashboard`

**Checkpoint:** Unter "Anpassen" den Ton ändern, speichern, dem Bot schreiben, die
Antwort klingt anders.

> Das Dashboard hört nur auf 127.0.0.1. Wenn du es später aus dem Netz erreichbar
> machst, ist `DASHBOARD_PASSWORD` Pflicht, sonst bleibt es aus Sicherheitsgründen lokal.

---

## Schritt 4: Kalender (CalDAV)

Für iCloud: unter https://account.apple.com anmelden, "App-spezifische Passwörter",
neues Passwort erzeugen. Das normale Apple-Passwort funktioniert nicht.

```
CALDAV_URL=https://caldav.icloud.com
CALDAV_USERNAME=deine-apple-id@example.com
CALDAV_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
CALDAV_CALENDAR_NAME=Termine
```

Nextcloud, Fastmail und andere gehen genauso, nur mit anderer `CALDAV_URL`.
Bleibt `CALDAV_CALENDAR_NAME` leer, nimmt Emil den ersten Kalender, den er findet.

**Checkpoint:** "Was steht diese Woche an?" listet Termine auf.
"Trag Zahnarzt morgen um 15 Uhr ein" legt einen Termin an, der in der Kalender-App auftaucht.

---

## Schritt 5: E-Mail (IMAP lesen, SMTP senden)

Zwei Konten sind vorgesehen. Die Variablen heißen historisch `GMAIL_*` und `WEBDE_*`,
es passt aber jeder Anbieter, solange IMAP und SMTP freigeschaltet sind.

Gmail: 2-Faktor-Authentifizierung aktivieren, dann App-Passwort unter
https://myaccount.google.com/apppasswords erzeugen.
Web.de und GMX: IMAP erst im Webinterface aktivieren (Einstellungen, POP3/IMAP),
dann App-Passwort anlegen.

```
GMAIL_ADDRESS=deine@gmail.com
GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx
WEBDE_ADDRESS=deine@web.de
WEBDE_APP_PASSWORD=xxxxxxxxxxxx
EMAIL_SENDER_NAME=Max Mustermann
```

Nutzt du einen anderen Anbieter als Gmail oder Web.de, stehen die SMTP-Hosts in
`integrations/email_smtp.py` (`_HOSTS`) und die IMAP-Hosts in `integrations/email_imap.py`.

**Checkpoint:** "Was ist heute per Mail gekommen?" liefert eine Zusammenfassung.
Vorsicht beim ersten Sendetest: "Schreib eine Mail an <deine eigene Adresse> mit dem
Betreff Test" verschickt wirklich.

---

## Schritt 6: Obsidian

Nur der Pfad zum Vault, sonst nichts:

```
OBSIDIAN_VAULT_PATH=/Users/max/Documents/Mein Vault
```

Emil sucht und liest dort Notizen und legt neue an. Kontakte landen im Ordner `Netzwerk/`,
alles andere standardmäßig in `Inbox/`. Legt der Vault diese Ordner noch nicht an, macht
Emil sie beim ersten Schreiben selbst.

Ohne Pfad geht nichts kaputt, Notizen landen dann nur in der Datenbank.

**Checkpoint:** "Was weißt du über <Name aus deinen Notizen>?" findet die Notiz.
"Merk dir: <irgendwas>" legt eine neue an.

---

## Schritt 7: WhatsApp (optional, der aufwendigste Schritt)

Der WhatsApp-Kanal spricht mit einem separat laufenden **OpenWA-Gateway**. Dieses Gateway
ist **nicht Teil dieses Repos**. Der Adapter in `bot/whatsapp_openwa.py` erwartet eine
REST-API mit:

- `GET /sessions` (Sessions auflisten)
- `GET | POST | DELETE /sessions/<id>/webhooks` (Webhook registrieren)
- `POST /sessions/<id>/send-text` (Nachricht senden)
- Authentifizierung per `Authorization: Bearer <API-Key>`

Hast du so ein Gateway nicht, überspring diesen Schritt. Über Telegram kann Emil
exakt dasselbe, es ist derselbe Orchestrator dahinter.

```
OPENWA_BASE_URL=http://localhost:8080
OPENWA_API_KEY=...
WHATSAPP_SESSION=<Name der Session im Gateway>
WHATSAPP_ALLOWED_NUMBER=4915112345678
OPENWA_WEBHOOK_SECRET=<openssl rand -hex 24>
OPENWA_WEBHOOK_PORT=8391
OPENWA_WEBHOOK_HOST=127.0.0.1
```

`WHATSAPP_ALLOWED_NUMBER` ist deine eigene Nummer mit Ländervorwahl, ohne Plus und ohne
Leerzeichen. Das ist die einzige Nummer, auf die Emil reagiert, und die einzige, an die er
sendet. Ohne diesen Wert startet der Kanal absichtlich gar nicht.

Läuft das Gateway in Docker, muss es den Webhook erreichen können:
`OPENWA_WEBHOOK_HOST=host.docker.internal`.

**Checkpoint:** Im Log steht, dass die Session gefunden und der Webhook registriert wurde.
Eine WhatsApp-Nachricht an die verbundene Nummer wird beantwortet. Eine Nachricht von einer
fremden Nummer wird ignoriert, im Log taucht sie als abgelehnt auf.

---

## Schritt 8: Kleinigkeiten obendrauf

**Morgen-Briefing**
`BRIEFING_HOUR=8` in der `.env`, Feinheiten (wie viele Mails, wie viele Termine, wie
ausführlich) im Dashboard unter "Anpassen".

**Ausgaben per Webhook**
`EXPENSE_HOOK_SECRET` setzen (`openssl rand -hex 24`), dann kann ein Handy-Kurzbefehl an
`POST /api/hooks/expense` posten:
`{"secret": "...", "amount": "3,50 EUR", "merchant": "Bäcker"}`.
Ohne gesetztes Secret antwortet der Endpunkt mit 503.

**Event-Scout**
Im Dashboard unter `luma_urls` Luma- oder ICS-Kalender-URLs hinterlegen, eine pro Zeile.
Emil bewertet die Events gegen dein Profil und legt passende als Task an.

**Luma-Anmeldung**
Nur nötig, wenn Emil dich selbst anmelden soll: `LUMA_SESSION_COOKIE` aus dem
eingeloggten Browser (F12, Application, Cookies, `luma.auth-session-key`).
Ohne den Cookie schickt er dir einfach den Anmeldelink.

**Mac-Bridge (`scripts/`)**
Nur für macOS und nur, wenn Emil auf einem anderen Rechner läuft als dein Obsidian.
`emil_mac_bridge.sh` zieht Notizen aus der Outbox in den echten Vault und legt
Erinnerungen in der Erinnerungen-App an, per launchd alle zwei Minuten.
Läuft alles auf einem Rechner: nicht nötig.

---

## Dauerbetrieb

Damit Emil nicht nur läuft, solange ein Terminal offen ist:

- **macOS:** launchd-Plist in `~/Library/LaunchAgents/`, `KeepAlive` auf true
- **Linux:** systemd-Unit mit `Restart=always`
- **Schnell und schmutzig:** `tmux new -s emil` und darin `main.py`

Logs stehen in `data/agent.log`, Level über `LOG_LEVEL` steuerbar.

---

## Wenn etwas nicht geht

| Symptom | Ursache |
|---|---|
| "Konfigurationsfehler: TELEGRAM_BOT_TOKEN fehlt" | `.env` nicht angelegt oder Platzhalter noch drin |
| Bot antwortet gar nicht | Falsche `TELEGRAM_ALLOWED_USER_ID`. Ein Blick in `data/agent.log` zeigt die abgelehnte ID |
| "insufficient_quota" von OpenAI | Kein Guthaben auf dem OpenAI-Account |
| CalDAV meldet 401 | Normales Passwort statt App-spezifischem Passwort eingetragen |
| IMAP meldet Login-Fehler | IMAP beim Anbieter noch nicht aktiviert, oder App-Passwort mit Leerzeichen kopiert |
| Erste Sprachnachricht hängt ewig | Whisper-Modell wird heruntergeladen, einmalig |
| Dashboard bleibt leer | Läuft `main.py`? Ohne Bot: `.venv/bin/python -m web.dashboard` |

Grundregel beim Debuggen: `data/agent.log` lesen, dort steht praktisch immer die Ursache.

---

## Wo du weiterbaust

- **Neuer Sub-Agent:** Datei in `agents/` nach dem Muster von `capture.py` anlegen
  (System-Prompt, Tool-Liste, Handler-Dict), dann in `agents/orchestrator.py` in `_AGENTS`
  und in die Delegations-Liste im Prompt eintragen.
- **Neue Integration:** Modul in `integrations/`, das eine einzelne Sache kann und bei
  fehlenden Zugangsdaten eine freundliche Fehlermeldung zurückgibt statt zu werfen.
- **Neues Verhalten ohne Codeänderung:** Dashboard, "Anpassen", eigene Anweisungen.
  Die fließen direkt in den System-Prompt.
