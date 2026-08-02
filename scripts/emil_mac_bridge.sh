#!/bin/zsh
# Emil-Mac-Bridge: verbindet den VPS (auf dem Emil läuft) mit diesem Mac.
# Läuft alle 2 Minuten per launchd (com.example.emil-bridge).
#
# 1. Apple-Erinnerungen: holt data/apple-outbox/*.json vom Server und legt sie
#    per AppleScript in der Erinnerungen-App an (synct via iCloud aufs iPhone).
# 1b. Luma: holt data/signup-outbox/*.json und meldet den Nutzer zu den Events an
#     (vom Server aus verlangt Luma eine Zusatzpruefung, von hier nicht).
# 2. Obsidian: holt data/obsidian-outbox/ (neue Notizen von Emil) in den echten
#    Vault und pusht danach den Vault als Lese-Spiegel (*.md) zurück nach
#    /opt/telegram-agent/obsidian-export, damit Emil suchen/lesen kann.
#
# Reihenfolge Pull-vor-Push ist Absicht: so löscht der Push mit --delete nie
# eine Notiz, die noch nicht im Vault angekommen ist (Outbox ist der Puffer).

set -u

VPS="root@5.45.109.195"
REMOTE="/opt/telegram-agent"
# Pfad zum eigenen Obsidian-Vault (gleicher Wert wie OBSIDIAN_VAULT_PATH in der .env)
VAULT="${OBSIDIAN_VAULT_PATH:-$HOME/Documents/Obsidian}"
WORK="$HOME/.emil-bridge"
LOG="$WORK/bridge.log"
SCRIPT_DIR="${0:a:h}"
SSH_CMD="ssh -o BatchMode=yes -o ConnectTimeout=10"

mkdir -p "$WORK/spool"
# Log klein halten (max ~200 KB)
if [[ -f "$LOG" && $(wc -c < "$LOG") -gt 200000 ]]; then
    tail -c 100000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
exec >> "$LOG" 2>&1
echo "== $(date '+%F %T') Bridge-Lauf"

if [[ ! -d "$VAULT" ]]; then
    echo "FEHLER: Vault nicht gefunden: $VAULT"
    exit 1
fi

# ---------------------------------------------------------- 1) Erinnerungen
rsync -a --remove-source-files -e "$SSH_CMD" \
    "$VPS:$REMOTE/data/apple-outbox/" "$WORK/spool/" 2>/dev/null || true

for f in "$WORK"/spool/*.json(N); do
    if /usr/bin/python3 "$SCRIPT_DIR/emil_apple_reminder.py" "$f"; then
        rm -f "$f"
    else
        echo "Erinnerung fehlgeschlagen (bleibt zum Retry): $f"
    fi
done

# ------------------------------------------------- 1b) Luma-Anmeldungen
# Luma lehnt Anmeldungen aus dem Rechenzentrum ab ("additional verification"),
# vom gewohnten Anschluss gehen sie durch. Der Server legt darum nur Auftraege ab.
mkdir -p "$WORK/luma"
# Braucht httpx: eine Verbindung fuer Abfrage und Anmeldung, sonst will Luma
# eine Zusatzpruefung. Faellt auf das System-Python zurueck, wenn das venv fehlt.
LUMA_PY="$HOME/Desktop/APP/telegram-agent/.venv/bin/python"
[[ -x "$LUMA_PY" ]] || LUMA_PY="/usr/bin/python3"
rsync -a --remove-source-files -e "$SSH_CMD" \
    "$VPS:$REMOTE/data/signup-outbox/" "$WORK/luma/" 2>/dev/null || true

for f in "$WORK"/luma/*.json(N); do
    if "$LUMA_PY" "$SCRIPT_DIR/emil_luma_signup.py" "$f"; then
        rm -f "$f"
    else
        echo "Luma-Anmeldung fehlgeschlagen (bleibt zum Retry): $f"
    fi
done

# ------------------------------------------------------------- 2) Obsidian
# Neue Emil-Notizen in den Vault (nie bestehende Dateien überschreiben)
rsync -a --ignore-existing --remove-source-files -e "$SSH_CMD" \
    "$VPS:$REMOTE/data/obsidian-outbox/" "$VAULT/" 2>/dev/null || true

# Namens-Kollisionen (übersprungene Dateien) nach 24h serverseitig wegräumen
${=SSH_CMD} "$VPS" \
    "find $REMOTE/data/obsidian-outbox -type f -mtime +1 -delete 2>/dev/null; true" || true

# Vault als Lese-Spiegel auf den Server (nur Markdown, ohne Obsidian-Interna)
rsync -az --delete --prune-empty-dirs -e "$SSH_CMD" \
    --exclude='.obsidian/' --exclude='.trash/' --exclude='.git/' \
    --include='*/' --include='*.md' --exclude='*' \
    "$VAULT/" "$VPS:$REMOTE/obsidian-export/" || echo "FEHLER: Vault-Push fehlgeschlagen"

echo "Bridge-Lauf fertig."
