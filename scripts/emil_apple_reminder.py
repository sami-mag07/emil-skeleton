#!/usr/bin/env python3
"""Eine Erinnerungs-Datei aus der Emil-Outbox in die Apple-Erinnerungen-App eintragen.

Aufruf (durch emil_mac_bridge.sh): python3 emil_apple_reminder.py <datei.json>
Erwartetes JSON: {"text": "...", "due": "YYYY-MM-DDTHH:MM"}
Exit 0 = angelegt, Exit != 0 = fehlgeschlagen (Datei bleibt zum Retry liegen).
"""

import json
import subprocess
import sys
from datetime import datetime


def applescript_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main() -> int:
    with open(sys.argv[1], encoding="utf-8") as f:
        data = json.load(f)
    text = str(data["text"]).strip() or "Erinnerung von Emil"
    due = datetime.fromisoformat(data["due"][:16])

    # Datum über Komponenten setzen (locale-unabhängig); erst day=1, damit
    # der Monatswechsel nicht überläuft.
    script = f"""
tell application "Reminders"
    set d to current date
    set day of d to 1
    set year of d to {due.year}
    set month of d to {due.month}
    set day of d to {due.day}
    set hours of d to {due.hour}
    set minutes of d to {due.minute}
    set seconds of d to 0
    make new reminder with properties {{name:{applescript_string(text)}, remind me date:d, body:"Von Emil"}}
end tell
"""
    # 120s Timeout: beim allerersten Lauf wartet macOS ggf. auf den
    # Berechtigungs-Dialog („zsh möchte auf Erinnerungen zugreifen“).
    result = subprocess.run(["/usr/bin/osascript", "-e", script],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        print(f"osascript-Fehler: {result.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"Apple-Erinnerung angelegt: {text} @ {due:%d.%m.%Y %H:%M}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
