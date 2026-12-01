"""„Briefing bearbeiten“ bei mehrtägigen Events: mit Haken „Für alle Tage übernehmen“
(Standard) gelten die Angaben für alle Termintage der Serie, ohne Haken nur für den
einen Tag (Aykut 02.12.2026)."""
import uuid
from datetime import date

from factories import make_event, reload
from models import Event

DATEN = {"ansprechpartner_name": "Frau Vorort", "ort_gleich": "", "ort_name": "Schlosspark",
         "ort_strasse": "Am Teich 1", "ort_plz_ort": "40489 Düsseldorf",
         "parkplatz": "Hinter dem Schloss", "weitere_details": "Strom an der Bühne"}


def _serie():
    sid = str(uuid.uuid4())
    a = make_event(datum=date(2027, 6, 5), serien_id=sid)
    b = make_event(datum=date(2027, 6, 6), serien_id=sid)
    return a, b


def test_haken_nur_bei_serie(admin):
    a, _ = _serie()
    h = admin.get(f"/admin/events/{a}/checklist/edit").text
    assert 'name="alle_tage" value="Ja" checked' in h
    assert "Für alle 2 Tage übernehmen" in h
    einzeln = make_event()
    assert 'name="alle_tage"' not in admin.get(f"/admin/events/{einzeln}/checklist/edit").text


def test_mit_haken_alle_tage(admin):
    a, b = _serie()
    admin.post(f"/admin/events/{a}/checklist/edit", data={**DATEN, "alle_tage": "Ja"})
    for eid in (a, b):
        ev = reload(Event, eid)
        assert ev.cl_ort_strasse == "Am Teich 1"
        assert ev.cl_parkplatz == "Hinter dem Schloss"
        assert ev.cl_weitere_details == "Strom an der Bühne"
        assert ev.cl_eingereicht_am


def test_ohne_haken_nur_dieser_tag(admin):
    a, b = _serie()
    admin.post(f"/admin/events/{b}/checklist/edit", data=DATEN)
    assert reload(Event, b).cl_ort_strasse == "Am Teich 1"
    assert reload(Event, a).cl_ort_strasse is None
