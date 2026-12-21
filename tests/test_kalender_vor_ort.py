"""Ansprechpartner vor Ort in der Kalenderbeschreibung (Aykut 21.12.2026: fehlte, v. a. bei
reinen Zaubershows). Reihenfolge wie Event-Seite/Briefing: Checkliste → Feld „Vor Ort“.
„Briefing bearbeiten“ und die Kunden-Checkliste schreiben den Kalender danach neu."""
from datetime import date, timedelta
from types import SimpleNamespace

import calendar_service
from calendar_service import _description
from factories import make_event, reload
from models import Event


def _ev(**kw):
    basis = dict(id=1, kunde_firma="Kita Sonne", kunde_kontakt="Frau Buchung", kunde_telefon="0201 1",
                 produkte="Zaubershow", anzahl_teamer=0, anzahl_kuenstler=0, hinweise="",
                 vor_ort_name=None, vor_ort_telefon=None,
                 cl_ansprechpartner_name=None, cl_ansprechpartner_mobil=None)
    basis.update(kw)
    return SimpleNamespace(**basis)


def test_vor_ort_aus_dem_event():
    d = _description(_ev(vor_ort_name="Sandy Spiegelhoff", vor_ort_telefon="01799770388"))
    assert "Vor Ort: Sandy Spiegelhoff · 01799770388" in d


def test_checkliste_hat_vorrang():
    d = _description(_ev(vor_ort_name="Alt", vor_ort_telefon="111",
                         cl_ansprechpartner_name="Neu", cl_ansprechpartner_mobil="222"))
    assert "Vor Ort: Neu · 222" in d and "Alt" not in d


def test_ohne_angabe_keine_zeile():
    assert "Vor Ort" not in _description(_ev())
    assert "Vor Ort: 0170" in _description(_ev(vor_ort_telefon="0170"))


def _sync_mitschreiben(monkeypatch):
    gesynct = []
    monkeypatch.setattr(calendar_service, "sync_event_async", lambda eid: gesynct.append(eid))
    return gesynct


def test_briefing_bearbeiten_schreibt_kalender_neu(admin, monkeypatch):
    gesynct = _sync_mitschreiben(monkeypatch)
    eid = make_event()
    r = admin.post(f"/admin/events/{eid}/checklist/edit", follow_redirects=False,
                   data={"ansprechpartner_name": "Sandy Spiegelhoff",
                         "ansprechpartner_mobil": "01799770388", "ort_gleich": "Ja"})
    assert r.status_code == 303 and eid in gesynct
    assert reload(Event, eid).cl_ansprechpartner_name == "Sandy Spiegelhoff"


def test_kunden_checkliste_schreibt_kalender_neu(client, admin, monkeypatch):
    gesynct = _sync_mitschreiben(monkeypatch)
    eid = make_event(datum=date.today() + timedelta(days=14), kunde_email="k@x.test")
    admin.post(f"/admin/events/{eid}/checklist", follow_redirects=False)
    tok = reload(Event, eid).checklist_token
    client.post(f"/checklist/{tok}", data={
        "ansprechpartner_name": "Herr Vorort", "ansprechpartner_mobil": "0170 5",
        "verpflegung": "Ja", "teamkleidung": "Ja", "ort_gleich": "Ja"})
    assert eid in gesynct
