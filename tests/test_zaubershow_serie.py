"""Mehrtägige reine Zaubershow (Aykut 08.12.2026): „Rechnung gestellt“ für alle Tage
schloss nur den ersten Tag ab, weil die weiteren Tage das Kennzeichen
„Zaubershow-Event“ beim Anlegen nicht bekamen."""
import uuid
from datetime import date

from database import SessionLocal
from factories import make_event, reload
from main import zaubershow_serien_angleichen
from models import Event


def test_weitere_tage_erben_zaubershow(admin):
    anlass = f"Zauber-{uuid.uuid4().hex[:6]}"
    admin.post("/admin/events/new", data={
        "anlass": anlass, "datum": "2027-03-06", "startzeit": "15:00", "endzeit": "16:00",
        "veranstaltungsort": "Musterweg 1, 45127 Essen", "produkte": "Zaubershow",
        "zaubershow_event": "true", "marke": "Kindsalabim", "status": "Gebucht",
        "extra_datum": ["2027-03-07", "2027-03-08"],
        "extra_startzeit": ["15:00", "15:00"], "extra_endzeit": ["16:00", "16:00"],
    })
    s = SessionLocal()
    try:
        tage = s.query(Event).filter(Event.anlass == anlass).all()
        assert len(tage) == 3
        assert all(t.zaubershow_event for t in tage)
    finally:
        s.close()


def test_rechnung_schliesst_alle_tage(admin):
    sid = str(uuid.uuid4())
    a = make_event(datum=date(2026, 11, 1), serien_id=sid, zaubershow_event=True)
    b = make_event(datum=date(2026, 11, 2), serien_id=sid, zaubershow_event=True)
    admin.post(f"/admin/events/{a}/rechnung-gestellt", data={"gestellt": "1", "serie": "1"})
    assert reload(Event, a).status == "Abgeschlossen"
    assert reload(Event, b).status == "Abgeschlossen"


def test_bestandsserie_wird_angeglichen():
    sid = str(uuid.uuid4())
    a = make_event(datum=date(2026, 11, 1), serien_id=sid, zaubershow_event=True,
                   rechnung_gestellt=True, status="Abgeschlossen")
    b = make_event(datum=date(2026, 11, 2), serien_id=sid, zaubershow_event=False,
                   rechnung_gestellt=True, status="Gebucht")
    c = make_event(datum=date(2026, 11, 3), serien_id=sid, zaubershow_event=False,
                   rechnung_gestellt=False, status="Gebucht")
    andere = make_event(serien_id=str(uuid.uuid4()), zaubershow_event=False,
                        rechnung_gestellt=True, status="Gebucht")
    zaubershow_serien_angleichen()
    assert reload(Event, b).zaubershow_event and reload(Event, b).status == "Abgeschlossen"
    assert reload(Event, c).zaubershow_event and reload(Event, c).status == "Gebucht"
    assert not reload(Event, andere).zaubershow_event
    assert reload(Event, andere).status == "Gebucht"
