#!/usr/bin/env python3
"""Eine Luma-Anmeldung vom eigenen Rechner aus abschicken.

Warum vom Mac und nicht vom Server: Luma antwortet auf Anmeldungen aus dem
Rechenzentrum mit „additional verification required" (die Sitzung wird von einer
fremden IP benutzt). Vom gewohnten Anschluss geht dieselbe Anfrage durch.

Der Server legt darum nur einen Auftrag in data/signup-outbox ab, die Bridge
holt ihn ab und ruft dieses Skript auf. Aufruf: emil_luma_signup.py <auftrag.json>

Auftragsformat: {"url": "https://lu.ma/…", "title": "…", "answers": [...],
                 "cookie": "luma.auth-session-key=…"}
Rückgabe über den Exit-Code: 0 = erledigt (Auftrag darf weg), 1 = später nochmal.
"""

import json
import sys

API = "https://api.lu.ma"
UA = "Mozilla/5.0 (Macintosh) PersonalAgent/1.0"


def _client(cookie):
    import httpx

    return httpx.Client(
        timeout=30.0, follow_redirects=True,
        headers={"User-Agent": UA, "Cookie": cookie, "Content-Type": "application/json"},
    )


def main(pfad):
    auftrag = json.loads(open(pfad, encoding="utf-8").read())
    url = auftrag["url"]
    slug = url.rstrip("/").split("/")[-1].split("?")[0]
    cookie = auftrag.get("cookie") or ""
    titel = auftrag.get("title", slug)
    if not cookie:
        print("Kein Cookie im Auftrag")
        return 1

    # GET und POST über dieselbe Verbindung: getrennte Verbindungen lassen Luma
    # eine Zusatzprüfung verlangen (am 28.07.2026 nachgemessen).
    with _client(cookie) as client:
        info = client.get(f"{API}/event/get", params={"event_api_id": slug})
        if info.status_code != 200:
            print(f"{titel}: Event nicht lesbar ({info.status_code})")
            return 1
        daten = info.json()

        tickets = [t for t in (daten.get("ticket_types") or []) if not t.get("is_hidden")]
        auswahl = {tickets[0]["api_id"]: {"count": 1, "amount": 0}} if tickets else {}
        payload = {
            "name": None, "first_name": None, "last_name": None, "email": None,
            "event_api_id": (daten.get("event") or {}).get("api_id") or slug,
            "for_waitlist": False,
            "payment_method": None, "payment_currency": None,
            "registration_answers": auftrag.get("answers") or [],
            "coupon_code": None, "token_gate_info": None,
            "eth_address_info": None, "phone_number": None, "solana_address_info": None,
            "expected_amount_cents": 0, "expected_amount_tax": 0, "currency": None,
            "event_invite_api_id": None, "ticket_type_to_selection": auswahl,
            "solana_address": None, "solana_wallet_type": None, "opened_from": None,
        }
        antwort = client.post(f"{API}/event/register", json=payload,
                              headers={"Origin": "https://lu.ma", "Referer": url})

    if antwort.status_code == 200:
        zustand = str((antwort.json() or {}).get("approval_status", "")).lower()
        print(f"{titel}: {'beantragt' if 'pending' in zustand else 'angemeldet'}")
        return 0
    if antwort.status_code == 400 and "already registered" in antwort.text.lower():
        print(f"{titel}: war schon angemeldet")
        return 0
    print(f"{titel}: fehlgeschlagen ({antwort.status_code}) {antwort.text[:160]}")
    return 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Aufruf: emil_luma_signup.py <auftrag.json>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
