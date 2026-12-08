"""Windhundprinzip (Aykut 08.12.2026): Sind für eine Rolle mehr Personen offen
angefragt als Plätze frei, steht in der Anfrage-Mail ein deutlicher Hinweis."""
from factories import make_anfrage, make_dienstleister, make_event

HINWEIS = "Windhundprinzip"


def _anfragen(admin, eid, ids, rolle="Teamer"):
    admin.post(f"/admin/events/{eid}/anfragen",
               data={"dienstleister_ids": [str(i) for i in ids], "rolle": rolle})


def _mails_an(mails, ids):
    from database import SessionLocal
    from models import Dienstleister
    s = SessionLocal()
    try:
        adressen = {s.get(Dienstleister, i).email for i in ids}
    finally:
        s.close()
    return [html for to, _, html in mails if to in adressen]


def test_mehr_angefragt_als_plaetze(admin, mails):
    eid = make_event(anzahl_teamer=1, anzahl_kuenstler=0)
    ids = [make_dienstleister() for _ in range(3)]
    _anfragen(admin, eid, ids)
    htmls = _mails_an(mails, ids)
    assert len(htmls) == 3
    assert all(HINWEIS in h for h in htmls)


def test_genau_so_viele_wie_plaetze(admin, mails):
    eid = make_event(anzahl_teamer=2, anzahl_kuenstler=0)
    ids = [make_dienstleister() for _ in range(2)]
    _anfragen(admin, eid, ids)
    htmls = _mails_an(mails, ids)
    assert len(htmls) == 2
    assert not any(HINWEIS in h for h in htmls)


def test_offene_anfrage_von_vorher_zaehlt_mit(admin, mails):
    eid = make_event(anzahl_teamer=1, anzahl_kuenstler=0)
    make_anfrage(eid, make_dienstleister(), status="Ausstehend")
    neu = make_dienstleister()
    _anfragen(admin, eid, [neu])
    assert HINWEIS in _mails_an(mails, [neu])[0]


def test_ohne_bedarf_kein_hinweis(admin, mails):
    eid = make_event(anzahl_teamer=0, anzahl_kuenstler=0)
    ids = [make_dienstleister() for _ in range(2)]
    _anfragen(admin, eid, ids)
    assert not any(HINWEIS in h for h in _mails_an(mails, ids))


def test_kuenstler_nie(admin, mails):
    eid = make_event(anzahl_teamer=0, anzahl_kuenstler=1, produkte="Kinderschminken")
    ids = [make_dienstleister(rolle="Künstler") for _ in range(3)]
    _anfragen(admin, eid, ids, rolle="Künstler")
    htmls = _mails_an(mails, ids)
    assert len(htmls) == 3
    assert not any(HINWEIS in h for h in htmls)
