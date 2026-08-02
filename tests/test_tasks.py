"""Tests für die Tasks-Tabelle (Manager-Vorschläge) und den ICS-Parser."""

from __future__ import annotations

from core import manager
from db import store


def test_task_lebenszyklus(tmp_path):
    db = tmp_path / "test.db"
    task_id = store.add_task(db, "Pitch-Deck fertigstellen", why="Deadline Freitag",
                             source="manager")
    assert task_id > 0

    open_tasks = store.list_tasks(db, "open")
    assert len(open_tasks) == 1
    assert open_tasks[0]["title"] == "Pitch-Deck fertigstellen"
    assert open_tasks[0]["status"] == "open"

    assert store.set_task_status(db, task_id, "done") is True
    assert store.list_tasks(db, "open") == []
    assert len(store.list_tasks(db, "done")) == 1

    assert store.set_task_status(db, task_id, "quatsch") is False


def test_event_task_mit_url(tmp_path):
    db = tmp_path / "test.db"
    store.add_task(db, "Event: KI-Meetup", kind="event",
                   url="https://lu.ma/abc", source="event-scout")
    t = store.list_tasks(db, "open")[0]
    assert t["kind"] == "event"
    assert t["url"] == "https://lu.ma/abc"


def test_ics_parser():
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:KI-Meet\r\n up Berlin\r\n"         # gefaltete Zeile (RFC 5545)
        "DTSTART;TZID=Europe/Berlin:20260801T190000\r\n"
        "LOCATION:Factory Berlin\r\n"
        "URL:https://lu.ma/ki-meetup\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    events = manager._parse_ics(ics)
    assert len(events) == 1
    assert events[0]["title"] == "KI-Meetup Berlin"
    assert events[0]["when"] == "2026-08-01 19:00"
    assert events[0]["url"] == "https://lu.ma/ki-meetup"


def test_jsonld_parser():
    html = (
        '<html><script type="application/ld+json">'
        '{"@type":"Event","name":"Founder Dinner","startDate":"2026-08-02T18:00:00+02:00",'
        '"url":"https://lu.ma/founder-dinner","location":{"name":"Mitte"}}'
        "</script></html>"
    )
    events = manager._parse_jsonld_events(html)
    assert len(events) == 1
    assert events[0]["title"] == "Founder Dinner"
    assert events[0]["location"] == "Mitte"


def test_kontakt_notiz():
    from core import contacts
    note = contacts.build_note(
        {"name": "Max Muster", "headline": "CTO", "company": "Acme", "location": "Berlin",
         "details": "Hat vorher bei X gearbeitet."},
        "Kennengelernt auf dem AI-Meetup, will Intro zu NTA.",
    )
    assert "# Max Muster" in note
    assert "CTO" in note and "Acme" in note
    assert "## Kontext" in note
    assert "AI-Meetup" in note
