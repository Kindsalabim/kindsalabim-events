"""Interne Notiz am Event (Aykut 11.12.2026): nur fürs Büro, nie im Briefing/Portal.
Und: „Besondere Hinweise“ sind unter „Briefing bearbeiten“ zum Lesen sichtbar."""
from datetime import date, timedelta

import email_service
from conftest import login_portal
from database import SessionLocal
from factories import briefing_dl_ns, make_anfrage, make_dienstleister, make_event, reload
from models import Event

INTERN = "Bestellnummer 4701180149 bei der Rechnung angeben"


def test_anlegen_und_detail(admin):
    r = admin.post("/admin/events/new", data={
        "anlass": "Fest", "datum": "2026-12-20", "startzeit": "12:00", "endzeit": "17:00",
        "kunde_firma": "Intern-Test GmbH", "kunde_adresse": "Markt 1, 45127 Essen",
        "produkte": ["Zaubershow"], "marke": "Kindsalabim", "status": "Gebucht",
        "hinweise": "Genügend Speicherkarten einpacken", "interne_notiz": INTERN},
        follow_redirects=False)
    eid = int(r.headers["location"].rsplit("/", 1)[1])
    assert reload(Event, eid).interne_notiz == INTERN
    h = admin.get(f"/admin/events/{eid}").text
    assert INTERN in h and "Interne Notiz" in h
    assert INTERN in admin.get(f"/admin/events/{eid}/edit").text


def test_nicht_im_briefing_und_portal(client, mails):
    eid = make_event(hinweise="Speicherkarten einpacken", interne_notiz=INTERN,
                     datum=date.today() + timedelta(days=5))
    s = SessionLocal()
    try:
        ev = s.get(Event, eid)
        email_service.send_briefing([briefing_dl_ns()], ev, "https://x")
    finally:
        s.close()
    html = mails[-1][2]
    assert "Speicherkarten einpacken" in html
    assert "4701180149" not in html
    d = make_dienstleister()
    make_anfrage(eid, d, status="Ja")
    login_portal(client, d)
    p = client.get("/portal").text
    assert "Speicherkarten einpacken" in p and "4701180149" not in p


def test_briefing_bearbeiten_zeigt_hinweise_zum_lesen(admin):
    eid = make_event(hinweise="Passepartouts mitnehmen")
    h = admin.get(f"/admin/events/{eid}/checklist/edit").text
    assert "Passepartouts mitnehmen" in h and "Steht schon im Briefing" in h
    assert 'name="hinweise"' not in h          # nur Lesetext, geändert wird am Event
    admin.post(f"/admin/events/{eid}/checklist/edit", data={"weitere_details": "Teamleitung verteilt"})
    assert reload(Event, eid).hinweise == "Passepartouts mitnehmen"
