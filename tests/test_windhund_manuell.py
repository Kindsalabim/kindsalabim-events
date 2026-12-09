"""Windhundprinzip von Hand (Aykut 09.12.2026): Häkchen + Platzzahl im Anfrage-Formular,
für Teamer UND Künstler. Beispiel: 2 Schminkerinnen + 1 Ballonkünstler gebraucht →
3 Schminkerinnen mit Windhund (2 Plätze) anfragen, Ballonkünstler separat."""
from conftest import login_portal
from database import SessionLocal
from factories import make_dienstleister, make_event
from models import Verfuegbarkeitsanfrage

HINWEIS = "Windhundprinzip"


def _anfragen(admin, eid, ids, rolle="Künstler", **extra):
    data = {"dienstleister_ids": [str(i) for i in ids], "rolle": rolle}
    data.update(extra)
    admin.post(f"/admin/events/{eid}/anfragen", data=data)


def _anfrage(eid, did):
    s = SessionLocal()
    try:
        return s.query(Verfuegbarkeitsanfrage).filter_by(event_id=eid, dienstleister_id=did).first()
    finally:
        s.close()


def _mail_an(mails, did):
    from models import Dienstleister
    s = SessionLocal()
    try:
        adr = s.get(Dienstleister, did).email
    finally:
        s.close()
    return [html for to, _, html in mails if to == adr]


def _zusagen(client, eid, did):
    login_portal(client, did)
    a = _anfrage(eid, did)
    return client.post(f"/portal/antwort/{a.id}", data={"antwort": "Ja"}, follow_redirects=False)


def test_kuenstler_windhund_mit_platzzahl(admin, client, mails):
    eid = make_event(anzahl_teamer=0, anzahl_kuenstler=3, produkte="Kinderschminken, Ballonmodellage")
    schmink = [make_dienstleister(rolle="Künstler") for _ in range(3)]
    ballon = make_dienstleister(rolle="Künstler")
    _anfragen(admin, eid, schmink, windhund_an="1", windhund_plaetze="2")
    _anfragen(admin, eid, [ballon])

    assert all(HINWEIS in _mail_an(mails, d)[0] for d in schmink)
    assert HINWEIS not in _mail_an(mails, ballon)[0]
    gruppen = {_anfrage(eid, d).windhund_gruppe for d in schmink}
    assert len(gruppen) == 1 and None not in gruppen
    assert _anfrage(eid, ballon).windhund_gruppe is None

    # Die ersten zwei bekommen den Job, die dritte nicht – der Ballonkünstler schon
    assert _zusagen(client, eid, schmink[0]).headers["location"] == "/portal"
    assert _zusagen(client, eid, schmink[1]).headers["location"] == "/portal"
    assert "besetzt=voll" in _zusagen(client, eid, schmink[2]).headers["location"]
    assert _anfrage(eid, schmink[2]).status == "Ausstehend"
    assert _zusagen(client, eid, ballon).headers["location"] == "/portal"
    assert _anfrage(eid, ballon).status == "Ja"


def test_ohne_platzzahl_kein_windhund(admin, mails):
    eid = make_event(anzahl_teamer=0, anzahl_kuenstler=1, produkte="Kinderschminken")
    ids = [make_dienstleister(rolle="Künstler") for _ in range(2)]
    _anfragen(admin, eid, ids, windhund_an="1", windhund_plaetze="")
    assert not any(HINWEIS in _mail_an(mails, d)[0] for d in ids)
    assert _anfrage(eid, ids[0]).windhund_gruppe is None


def test_teamer_windhund_von_hand(admin, mails):
    # Ohne eingetragene Teamer-Anzahl greift die Automatik nicht – das Häkchen schon
    eid = make_event(anzahl_teamer=0, anzahl_kuenstler=0)
    ids = [make_dienstleister() for _ in range(2)]
    _anfragen(admin, eid, ids, rolle="Teamer", windhund_an="1", windhund_plaetze="1")
    assert all(HINWEIS in _mail_an(mails, d)[0] for d in ids)
    assert _anfrage(eid, ids[0]).windhund_plaetze == 1


def test_keine_erinnerung_wenn_runde_besetzt():
    from besetzung import windhund_voll
    eid = make_event()
    s = SessionLocal()
    try:
        a1 = Verfuegbarkeitsanfrage(event_id=eid, dienstleister_id=make_dienstleister(),
                                    rolle_anfrage="Künstler", status="Ja",
                                    windhund_gruppe="g-test-1", windhund_plaetze=1)
        a2 = Verfuegbarkeitsanfrage(event_id=eid, dienstleister_id=make_dienstleister(),
                                    rolle_anfrage="Künstler", status="Ausstehend",
                                    windhund_gruppe="g-test-1", windhund_plaetze=1)
        s.add_all([a1, a2]); s.commit()
        assert windhund_voll(s, a2)
        assert not windhund_voll(s, a1)
    finally:
        s.close()
