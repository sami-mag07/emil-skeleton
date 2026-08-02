"""Luma: iCal-Feed lesen, Termine abgleichen, Anmeldung nach Ja."""

from __future__ import annotations

import pytest

from core import eventsync, signup
from core.config import Config
from db import store
from integrations import luma


@pytest.fixture
def config(tmp_path):
    return Config(
        telegram_bot_token="x", allowed_user_id=1, openai_api_key="", orchestrator_model="m",
        agent_model="m", mock_llm=True, whisper_model="small", whisper_language="de",
        tts_voice="v", db_path=tmp_path / "test.db", log_level="INFO",
        log_file=tmp_path / "log.log", briefing_hour=8, timezone="Europe/Berlin",
        obsidian_vault_path=tmp_path / "vault", caldav_url="", caldav_username="u",
        caldav_app_password="p", caldav_calendar_name="", gmail_address="",
        gmail_app_password="", webde_address="", webde_app_password="",
        openwa_base_url="", openwa_api_key="", whatsapp_session="",
        whatsapp_allowed_number="", openwa_webhook_port=1, openwa_webhook_secret="",
        openwa_webhook_host="127.0.0.1", openwa_webhook_bind="127.0.0.1",
        luma_session_cookie="luma.auth-session-key=abc",
    )


ICAL = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:evt-genai@lu.ma
SUMMARY:GenAI Meetup Berlin
DTSTART:20260805T170000Z
DTEND:20260805T200000Z
LOCATION:Factory Mitte\\, Rheinsberger Str. 76
URL:https://lu.ma/genai42
END:VEVENT
BEGIN:VEVENT
UID:evt-founder@lu.ma
SUMMARY:Founder Breakfast
DTSTART;TZID=Europe/Berlin:20260807T090000
END:VEVENT
BEGIN:VEVENT
UID:evt-ganztag@lu.ma
SUMMARY:Hackathon Wochenende
DTSTART;VALUE=DATE:20260812
END:VEVENT
BEGIN:VEVENT
UID:evt-weg@lu.ma
SUMMARY:Abgesagtes Event
DTSTART:20260809T170000Z
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""


def test_ical_parser_rechnet_zeitzonen_um():
    events = luma.parse_ical(ICAL, "Europe/Berlin")
    titel = [e["title"] for e in events]
    assert "Abgesagtes Event" not in titel          # STATUS:CANCELLED fliegt raus
    assert len(events) == 3

    genai = events[0]
    assert genai["start_iso"] == "2026-08-05T19:00"  # 17:00 UTC = 19:00 Berlin
    assert genai["end_iso"] == "2026-08-05T22:00"
    assert genai["uid"] == "evt-genai@lu.ma"
    assert genai["location"] == "Factory Mitte, Rheinsberger Str. 76"

    founder = events[1]
    assert founder["start_iso"] == "2026-08-07T09:00"   # TZID, keine Verschiebung
    assert founder["end_iso"] == "2026-08-07T11:00"     # ohne DTEND: 2 Stunden

    assert events[2]["all_day"] is True


def test_umgebrochene_zeilen_werden_zusammengesetzt():
    gefaltet = ICAL.replace("SUMMARY:GenAI Meetup Berlin",
                            "SUMMARY:GenAI Meetup\r\n  Berlin")
    assert luma.parse_ical(gefaltet)[0]["title"] == "GenAI Meetup Berlin"


@pytest.fixture
def kalender(monkeypatch):
    """CalDAV durch eine Liste ersetzen, damit nichts Echtes angelegt wird."""
    angelegt: list[dict] = []
    geloescht: list[tuple] = []

    def create(config, title, start_iso, end_iso=None, location=None):
        angelegt.append({"title": title, "start": start_iso, "end": end_iso})
        return f"Termin angelegt: {title}"

    monkeypatch.setattr(eventsync.calendar_caldav, "create_event", create)
    monkeypatch.setattr(eventsync.calendar_caldav, "delete_event",
                        lambda config, title, date_iso=None: geloescht.append((title, date_iso)))
    return angelegt, geloescht


def test_sync_traegt_ein_und_wiederholt_sich_nicht(config, kalender, monkeypatch):
    angelegt, _ = kalender
    monkeypatch.setattr(luma, "fetch_registrations",
                        lambda url, tz="Europe/Berlin": luma.parse_ical(ICAL, tz))
    s = {"luma_ical_url": "https://api.lu.ma/ics/get?abc"}

    result = eventsync.sync(config, s)
    assert len(result["neu"]) == 3 and result["fehler"] is None
    assert len(angelegt) == 3

    result2 = eventsync.sync(config, s)
    assert result2["neu"] == [] and result2["geprueft"] == 3
    assert len(angelegt) == 3                     # nichts doppelt


def test_verschobenes_event_ersetzt_den_alten_termin(config, kalender, monkeypatch):
    angelegt, geloescht = kalender
    monkeypatch.setattr(luma, "fetch_registrations",
                        lambda url, tz="Europe/Berlin": luma.parse_ical(ICAL, tz))
    s = {"luma_ical_url": "u"}
    eventsync.sync(config, s)

    spaeter = ICAL.replace("DTSTART:20260805T170000Z", "DTSTART:20260805T180000Z")
    monkeypatch.setattr(luma, "fetch_registrations",
                        lambda url, tz="Europe/Berlin": luma.parse_ical(spaeter, tz))
    result = eventsync.sync(config, s)

    assert len(result["verschoben"]) == 1 and result["neu"] == []
    assert geloescht == [("GenAI Meetup Berlin", "2026-08-05")]
    assert angelegt[-1]["start"] == "2026-08-05T20:00"


def test_ohne_url_kein_abgleich(config):
    assert eventsync.sync(config, {"luma_ical_url": ""})["fehler"]


def test_anmeldung_ohne_cookie(config):
    ohne = Config(**{**config.__dict__, "luma_session_cookie": ""})
    assert luma.register(ohne, "https://lu.ma/genai42") == {"ok": False, "reason": "kein_cookie"}


def test_anmeldung_meldet_abgelaufenes_cookie(config, monkeypatch):
    class FakeAntwort:
        status_code = 401
        text = "unauthorized"

        def json(self):
            return {}

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **k):
            return FakeAntwort()

        def post(self, *a, **k):
            return FakeAntwort()

    monkeypatch.setattr(luma, "_client", lambda config: FakeClient())
    assert luma.register(config, "https://lu.ma/genai42")["reason"] == "cookie_abgelaufen"


def test_blockierende_faelle_aus_echter_api_antwort():
    """Feldnamen stammen aus einer echten Antwort von api.lu.ma/event/get."""
    frei = {"ticket_info": {"require_approval": False, "is_sold_out": False, "price": None},
            "registration_availability": "open", "waitlist_active": False,
            "ticket_types": [{"api_id": "ttype-1", "cents": None}],
            "registration_questions": []}
    assert luma._blocked_reason(frei) is None

    # Freigabe und Warteliste blockieren NICHT: das Formular geht trotzdem raus
    assert luma._blocked_reason({**frei, "ticket_info": {"require_approval": True}}) is None
    assert luma._blocked_reason({**frei, "waitlist_active": True}) is None
    assert luma._blocked_reason({**frei, "registration_availability": "closed"}) == "geschlossen"
    assert luma._blocked_reason({**frei, "ticket_types": [{"cents": 1500}]}) == "kostenpflichtig"
    # Pflichtfragen blocken nur, wenn Emil keine Antworten mitschickt
    mit_fragen = {**frei, "registration_questions": [{"label": "Wer bist du?", "required": True}]}
    assert luma._blocked_reason(mit_fragen) == "fragen"
    assert luma._blocked_reason(mit_fragen, hat_antworten=True) is None


def test_ticket_auswahl_nimmt_das_sichtbare_ticket():
    data = {"ticket_types": [{"api_id": "ttype-hidden", "is_hidden": True},
                             {"api_id": "ttype-frei", "cents": None}]}
    assert luma._ticket_selection(data) == {"ttype-frei": {"count": 1, "amount": 0}}


def test_event_slug():
    assert luma.event_slug("https://lu.ma/genai42?utm=x") == "genai42"
    assert luma.event_slug("Schau mal: lu.ma/e/abc-123") == "abc-123"
    assert luma.event_slug("https://example.com/foo") == ""


def test_bestaetigungsmail_wird_erkannt():
    mail = {"from": "Luma <no-reply@lu.ma>", "subject": "You're in: GenAI Meetup",
            "snippet": "Details unter https://lu.ma/genai42"}
    assert luma.is_confirmation(mail)
    assert luma.event_from_mail(mail)["url"] == "https://lu.ma/genai42"
    assert not luma.is_confirmation({"from": "Anne <anne@web.de>",
                                     "subject": "You're in", "snippet": ""})


# ------------------------------------------------------------ Anmelde-Dialog

def test_stage_und_auswahl():
    zustand: dict = {}
    events = [{"title": "GenAI Meetup", "url": "https://lu.ma/a", "when": "05.08. 19:00"},
              {"title": "Founder Breakfast", "url": "https://lu.ma/b"}]
    frage = signup.stage(zustand, "chat", events)
    assert "1." in frage and "2." in frage

    assert signup.parse_choice("2", 2) == [1]
    assert signup.parse_choice("alle", 2) == [0, 1]
    assert signup.parse_choice("nein danke", 2) == []
    assert signup.parse_choice("ja", 2) is None            # bei mehreren unklar
    assert signup.parse_choice("ja", 1) == [0]
    assert signup.parse_choice("👍", 1) == [0]
    assert signup.parse_choice("was gibts zum essen?", 2) is None


def test_register_and_sync_meldet_grund_bei_genehmigung(config, monkeypatch):
    monkeypatch.setattr(luma, "event_info", lambda config, url: {"registration_questions": []})
    monkeypatch.setattr(luma, "register",
                        lambda config, url, answers=None: {"ok": False, "reason": "genehmigung"})
    antwort = signup.register_and_sync(config, {"title": "GenAI Meetup",
                                                "url": "https://lu.ma/a"})
    assert "freigeben" in antwort and "https://lu.ma/a" in antwort


def test_register_and_sync_holt_termin_nach(config, monkeypatch):
    monkeypatch.setattr(luma, "event_info", lambda config, url: {"registration_questions": []})
    monkeypatch.setattr(luma, "register",
                        lambda config, url, answers=None: {"ok": True, "reason": "angemeldet"})
    monkeypatch.setattr(eventsync, "sync",
                        lambda config, s=None: {"neu": ["05.08. 19:00 GenAI Meetup"],
                                                "verschoben": [], "geprueft": 1, "fehler": None})
    antwort = signup.register_and_sync(config, {"title": "GenAI Meetup", "url": "https://lu.ma/a"})
    assert "angemeldet" in antwort and "Kalender" in antwort


def test_synced_events_tabelle(config):
    store.mark_synced(config.db_path, "uid1", "Event", "2026-08-05T19:00")
    assert store.synced_event(config.db_path, "uid1")["start_iso"] == "2026-08-05T19:00"
    store.mark_synced(config.db_path, "uid1", "Event", "2026-08-05T20:00")
    assert store.synced_event(config.db_path, "uid1")["start_iso"] == "2026-08-05T20:00"
    assert store.synced_event(config.db_path, "gibtsnicht") is None


def test_vergangene_events_bleiben_draussen(config, kalender, monkeypatch):
    """Der Feed enthält die ganze Historie, die gehört nicht in den Kalender."""
    angelegt, _ = kalender
    alt = ICAL.replace("DTSTART:20260805T170000Z", "DTSTART:20200101T170000Z")
    monkeypatch.setattr(luma, "fetch_registrations",
                        lambda url, tz="Europe/Berlin": luma.parse_ical(alt, tz))
    result = eventsync.sync(config, {"luma_ical_url": "u"})
    titel = [e["title"] for e in angelegt]
    assert "GenAI Meetup Berlin" not in titel
    assert result["geprueft"] == 2


def test_anmelde_payload_entspricht_dem_formular():
    """Feldnamen aus dem echten onSubmit von lu.ma (geprüft 27.07.2026)."""
    data = {"ticket_types": [{"api_id": "ttype-1", "cents": None}]}
    p = luma._register_payload("evt-1", data)
    assert p["event_api_id"] == "evt-1"
    assert p["for_waitlist"] is False
    assert p["ticket_type_to_selection"] == {"ttype-1": {"count": 1, "amount": 0}}
    assert p["expected_amount_cents"] == 0 and p["currency"] is None
    assert p["registration_answers"] == []
    # Nichts Kostenpflichtiges und nichts Krypto darf gesetzt sein
    assert all(p[k] is None for k in ("payment_method", "payment_currency", "coupon_code",
                                      "eth_address_info", "solana_address_info",
                                      "solana_address", "token_gate_info"))


def test_erfolgreiche_anmeldung(config, monkeypatch):
    gesendet = {}

    class Antwort:
        def __init__(self, code, payload=None):
            self.status_code = code
            self._payload = payload or {}
            self.text = "ok"

        def json(self):
            return self._payload

    class FakeClient:
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def get(self, url, params=None, **k):
            return Antwort(200, {"event": {"api_id": "evt-1"},
                                 "ticket_info": {}, "registration_availability": "open",
                                 "ticket_types": [{"api_id": "ttype-1"}],
                                 "registration_questions": []})

        def post(self, url, json=None, headers=None, **k):
            gesendet["url"] = url
            gesendet["json"] = json
            return Antwort(200, {"approval_status": "approved"})

    monkeypatch.setattr(luma, "_client", lambda config: FakeClient())
    assert luma.register(config, "https://lu.ma/abc") == {"ok": True, "reason": "angemeldet"}
    assert gesendet["url"].endswith("/event/register")
    assert gesendet["json"]["event_api_id"] == "evt-1"


def test_freigabepflichtiges_event_wird_beantragt(config, monkeypatch):
    """Gastgeber-Freigabe: Emil schickt das Formular ab und meldet „beantragt"."""
    gesendet = {}

    class Antwort:
        def __init__(self, code, payload):
            self.status_code, self._p, self.text = code, payload, "ok"

        def json(self):
            return self._p

    class FakeClient:
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def get(self, url, params=None, **k):
            return Antwort(200, {"event": {"api_id": "evt-1"},
                                 "ticket_info": {"require_approval": True},
                                 "registration_availability": "open",
                                 "ticket_types": [{"api_id": "ttype-1"}],
                                 "registration_questions": []})

        def post(self, url, json=None, headers=None, **k):
            gesendet.update(json)
            return Antwort(200, {"approval_status": "pending_approval"})

    monkeypatch.setattr(luma, "_client", lambda config: FakeClient())
    r = luma.register(config, "https://lu.ma/abc")
    assert r == {"ok": True, "reason": "beantragt"}
    assert gesendet["for_waitlist"] is False
    assert "Anfrage ist raus" in luma.REASON_TEXT["beantragt"]


def test_volles_event_landet_auf_der_warteliste(config, monkeypatch):
    gesendet = {}

    class Antwort:
        def __init__(self, code, payload):
            self.status_code, self._p, self.text = code, payload, "ok"

        def json(self):
            return self._p

    class FakeClient:
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def get(self, url, params=None, **k):
            return Antwort(200, {"event": {"api_id": "evt-1"}, "ticket_info": {},
                                 "registration_availability": "open",
                                 "waitlist_active": True,
                                 "ticket_types": [{"api_id": "ttype-1"}],
                                 "registration_questions": []})

        def post(self, url, json=None, headers=None, **k):
            gesendet.update(json)
            return Antwort(200, {"approval_status": "approved"})

    monkeypatch.setattr(luma, "_client", lambda config: FakeClient())
    assert luma.register(config, "https://lu.ma/abc")["reason"] == "warteliste_eingetragen"
    assert gesendet["for_waitlist"] is True


def test_offene_pflichtfrage_stoppt_die_anmeldung(config, monkeypatch):
    """Was Emil nicht aus dem Profil weiß, denkt er sich nicht aus."""
    monkeypatch.setattr(luma, "event_info", lambda config, url: {"registration_questions": [
        {"id": "q1", "label": "Wie viele Mitarbeiter hat deine Firma?",
         "question_type": "number", "required": True}]})
    monkeypatch.setattr(luma, "register",
                        lambda *a, **k: pytest.fail("darf nicht abgeschickt werden"))
    antwort = signup.register_and_sync(config, {"title": "Event", "url": "https://lu.ma/a"})
    assert "kann ich nicht" in antwort and "Mitarbeiter" in antwort


def test_profilfragen_werden_ausgefuellt():
    s = {"signup_linkedin": "https://linkedin.com/in/max-mustermann", "signup_website": "https://example.com",
         "signup_city": "Berlin", "signup_role": "Founder", "signup_about": "Baue NTA und Emil",
         "signup_motivation": "meet people, knowledge", "signup_accept_terms": True}
    fragen = [
        {"id": "a", "label": "Please share your LinkedIn profile", "question_type": "url", "required": True},
        {"id": "b", "label": "How would you describe yourself?", "question_type": "dropdown",
         "required": True, "options": ["Founder", "Engineer", "Investor"]},
        {"id": "c", "label": "Website URL of the company you work for", "question_type": "text", "required": True},
        {"id": "d", "label": "Country and City", "question_type": "text", "required": True},
        {"id": "e", "label": "Newsletter?", "question_type": "agree-check", "required": False},
        {"id": "f", "label": "Terms and Conditions", "question_type": "terms", "required": True},
    ]
    antworten, offen = signup.build_answers(fragen, s)
    werte = {a["question_id"]: a["value"] for a in antworten}
    assert offen == []
    assert werte["a"] == "https://linkedin.com/in/max-mustermann"
    assert werte["b"] == "Founder"
    assert werte["c"] == "https://example.com"
    assert werte["d"] == "Berlin"
    assert werte["e"] is False          # Newsletter bleibt aus
    assert werte["f"] is True           # Teilnahmebedingungen, vom Nutzer erlaubt


def test_ohne_erlaubnis_kein_agb_haken():
    s = {"signup_accept_terms": False}
    antworten, offen = signup.build_answers(
        [{"id": "f", "label": "Terms", "question_type": "terms", "required": True}], s)
    assert antworten == [] and offen == ["Terms"]


def test_zusatzpruefung_wird_an_den_mac_weitergereicht(config, monkeypatch, tmp_path):
    """Luma lehnt Anmeldungen aus dem Rechenzentrum ab, dann übernimmt die Bridge."""
    monkeypatch.setattr(luma, "event_info", lambda config, url: {"registration_questions": []})
    monkeypatch.setattr(luma, "register",
                        lambda config, url, answers=None: {"ok": False, "reason": "vom_mac"})
    antwort = signup.register_and_sync(config, {"title": "GenAI Meetup",
                                                "url": "https://lu.ma/genai42"})
    assert "an deinen Mac" in antwort

    auftraege = list((config.db_path.parent / "signup-outbox").glob("*.json"))
    assert len(auftraege) == 1
    import json
    inhalt = json.loads(auftraege[0].read_text(encoding="utf-8"))
    assert inhalt["url"] == "https://lu.ma/genai42"
    assert inhalt["cookie"] == config.luma_session_cookie
    assert oct(auftraege[0].stat().st_mode)[-3:] == "600"   # Cookie liegt geschützt


def test_schon_angemeldet_ist_kein_fehler(config, monkeypatch):
    class Antwort:
        def __init__(self, code, payload, text=""):
            self.status_code, self._p, self.text = code, payload, text

        def json(self):
            return self._p

    class FakeClient:
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def get(self, url, params=None, **k):
            return Antwort(200, {"event": {"api_id": "evt-1"}, "ticket_info": {},
                                 "registration_availability": "open",
                                 "ticket_types": [{"api_id": "ttype-1"}],
                                 "registration_questions": []})

        def post(self, url, json=None, headers=None, **k):
            return Antwort(400, {}, '{"message":"You have already registered for this event."}')

    monkeypatch.setattr(luma, "_client", lambda config: FakeClient())
    assert luma.register(config, "https://lu.ma/abc") == {"ok": True, "reason": "schon_angemeldet"}
