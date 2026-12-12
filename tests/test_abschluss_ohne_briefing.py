"""Bericht + Rechnung schließen ab – auch ohne App-Briefing (Aykut 12.12.2026,
City Initiative Gelsenkirchen: Status hing auf „Dienstleister angefragt“)."""
from database import SessionLocal
from factories import make_anfrage, make_dienstleister, make_event, reload
from models import Event
from routes.admin import auto_status


def _status(eid):
    s = SessionLocal()
    try:
        return auto_status(s.get(Event, eid), s)
    finally:
        s.close()


def test_ohne_briefing_abgeschlossen():
    eid = make_event(status="Dienstleister angefragt", bericht_eingereicht_am="2026-12-07 10:00",
                     rechnung_gestellt=True)
    make_anfrage(eid, make_dienstleister(), status="Ja")
    assert _status(eid) == "Abgeschlossen"


def test_nur_bericht_bleibt_offen():
    eid = make_event(status="Briefing gesendet", bericht_eingereicht_am="2026-12-07 10:00")
    assert _status(eid) == "Briefing gesendet"


def test_nur_rechnung_bleibt_offen():
    eid = make_event(status="Dienstleister angefragt", rechnung_gestellt=True)
    make_anfrage(eid, make_dienstleister(), status="Ausstehend")
    assert _status(eid) != "Abgeschlossen"


def test_abgesagt_bleibt_abgesagt():
    eid = make_event(status="Abgesagt", bericht_eingereicht_am="2026-12-07 10:00",
                     rechnung_gestellt=True)
    assert _status(eid) == "Abgesagt"


def test_nachholen_beim_start():
    from main import bericht_und_rechnung_abschliessen
    eid = make_event(status="Planung fertig", bericht_eingereicht_am="2026-12-07 10:00",
                     rechnung_gestellt=True)
    offen = make_event(status="Planung fertig", rechnung_gestellt=True)
    bericht_und_rechnung_abschliessen()
    assert reload(Event, eid).status == "Abgeschlossen"
    assert reload(Event, offen).status == "Planung fertig"
