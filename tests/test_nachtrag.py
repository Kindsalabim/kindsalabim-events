"""Nachtrag-Link vom Anfrage-Assistenten (Aykut 21.12.2026, Fall Spiegelhoff AB0650):
Kunde schickt nach der AB neue Angaben per Mail, der Link öffnet das passende Event mit
den neuen Werten, Aykut prüft und speichert. Vertrag: SCHNITTSTELLEN.md 1.x / 2.2."""
from datetime import date
from urllib.parse import urlencode

import calendar_service
from database import SessionLocal
from factories import make_event, reload
from models import Event, EventDatei

TAG = date(2031, 7, 14)   # eigener Tag, damit andere Tests nicht dazwischenfunken


def _ab(eid, name):
    s = SessionLocal()
    s.add(EventDatei(event_id=eid, r2_key="ab/x.pdf", filename=name, typ="auftragsbestaetigung",
                     uploaded_at="2026-12-19T10:00:00"))
    s.commit(); s.close()


def _url(**q):
    return "/admin/events/nachtrag?" + urlencode(q)


def test_findet_per_ab_nummer_und_zeigt_alt_und_neu(admin):
    eid = make_event(datum=TAG, kunde_firma="Kita Sterntaler A", veranstaltungsort="Altweg 1, 45127 Essen")
    _ab(eid, "AB0650 Kita Sterntaler.pdf")
    h = admin.get(_url(ab_nummer="AB0650", datum=TAG.isoformat(),
                       veranstaltungsort="Zweigstraße 7D, 45355 Essen",
                       vor_ort_name="Sandy Spiegelhoff", vor_ort_telefon="0179 9770388",
                       quelle="Mail von Frau Spiegelhoff vom 19.12.2026")).text
    assert f'action="/admin/events/{eid}/nachtrag"' in h
    assert "Mail von Frau Spiegelhoff vom 19.12.2026" in h
    assert 'value="Zweigstraße 7D, 45355 Essen"' in h
    assert "Altweg 1, 45127 Essen" in h            # alter Wert sichtbar
    assert 'value="Sandy Spiegelhoff"' in h
    assert 'name="rechnungsadresse"' not in h       # nicht geschickt → kein Feld


def test_findet_per_datum_und_mail(admin):
    eid = make_event(datum=TAG, kunde_email="Mama@Example.test", kunde_firma="Familie Mail")
    h = admin.get(_url(datum=TAG.isoformat(), kunde_email="mama@example.test",
                       vor_ort_name="Herr X")).text
    assert f'action="/admin/events/{eid}/nachtrag"' in h


def test_mehrere_treffer_zeigen_auswahl(admin):
    make_event(datum=date(2031, 7, 15), kunde_firma="Doppelt GmbH")
    make_event(datum=date(2031, 7, 15), kunde_firma="Doppelt GmbH")
    h = admin.get(_url(datum="2031-07-15", kunde_firma="Doppelt GmbH", vor_ort_name="Frau Y")).text
    assert "nicht eindeutig" in h and h.count("Dieses Event") == 2
    assert "Frau Y" in h and "/nachtrag\"" not in h


def test_nichts_gefunden_zum_abschreiben(admin):
    h = admin.get(_url(ab_nummer="AB9999", datum="2031-01-02", vor_ort_name="Frau Z")).text
    assert "Kein passendes Event" in h and "Frau Z" in h


def test_speichern_serie_aber_uhrzeit_nur_ein_tag(admin, monkeypatch):
    gesynct = []
    monkeypatch.setattr(calendar_service, "sync_event_async", lambda i: gesynct.append(i))
    t1 = make_event(datum=TAG, serien_id="nachtrag-serie", startzeit="15:00", endzeit="15:45",
                    cl_ansprechpartner_name="Alt Checkliste", cl_ansprechpartner_mobil="111")
    t2 = make_event(datum=date(2031, 7, 21), serien_id="nachtrag-serie", startzeit="15:00",
                    endzeit="15:45")
    r = admin.post(f"/admin/events/{t1}/nachtrag", follow_redirects=False, data={
        "felder": ["veranstaltungsort", "rechnungsadresse", "vor_ort_name", "vor_ort_telefon", "startzeit"],
        "veranstaltungsort": "Fröbel Kindergarten Sterntaler, Zweigstraße 7D, 45355 Essen",
        "rechnungsadresse": "Sandy Spiegelhoff, Kamerunstraße 34, 45357 Essen",
        "vor_ort_name": "Sandy Spiegelhoff", "vor_ort_telefon": "0179 9770388",
        "startzeit": "16:00", "endzeit": "16:45", "alle_tage": "Ja"})
    assert r.status_code == 303
    a, b = reload(Event, t1), reload(Event, t2)
    for e in (a, b):
        assert e.veranstaltungsort == "Fröbel Kindergarten Sterntaler, Zweigstraße 7D, 45355 Essen"
        assert (e.cl_ort_name, e.cl_ort_strasse, e.cl_ort_plz_ort) == (
            "Fröbel Kindergarten Sterntaler", "Zweigstraße 7D", "45355 Essen")
        assert (e.cl_rechnung_firma, e.cl_rechnung_strasse, e.cl_rechnung_plz_ort) == (
            "Sandy Spiegelhoff", "Kamerunstraße 34", "45357 Essen")
        assert e.vor_ort_name == "Sandy Spiegelhoff"
    assert a.cl_ansprechpartner_name == "Sandy Spiegelhoff"   # Checkliste mitgeändert
    assert a.cl_ansprechpartner_mobil == "0179 9770388"
    assert (a.startzeit, a.endzeit) == ("16:00", "16:45")
    assert (b.startzeit, b.endzeit) == ("15:00", "15:45")     # Uhrzeit nie für alle Tage
    assert set(gesynct) >= {t1, t2}


def test_ohne_haken_nur_dieser_tag(admin, monkeypatch):
    monkeypatch.setattr(calendar_service, "sync_event_async", lambda i: None)
    t1 = make_event(datum=TAG, serien_id="nachtrag-serie-2")
    t2 = make_event(datum=date(2031, 7, 22), serien_id="nachtrag-serie-2")
    admin.post(f"/admin/events/{t1}/nachtrag", data={
        "felder": ["vor_ort_name"], "vor_ort_name": "Nur Tag 1"})
    assert reload(Event, t1).vor_ort_name == "Nur Tag 1"
    assert reload(Event, t2).vor_ort_name is None
