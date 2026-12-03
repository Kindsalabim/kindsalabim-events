"""Wissensartikel als Anleitung zu einer gebuchten Aktion (Aykut 03.12.2026,
Beispielaufbau „Lebkuchenherzen gestalten“): steht im Briefing und im Portal beim Job."""
import uuid
from datetime import date, timedelta

import email_service
from conftest import login_portal
from database import SessionLocal
from factories import briefing_dl_ns, briefing_event_ns, make_anfrage, make_dienstleister, make_event, reload
from models import Event, Wissensartikel
from routes.wissen import anleitungen_fuer


def _artikel(aktion, **kw):
    s = SessionLocal()
    try:
        w = Wissensartikel(titel=kw.pop("titel", "Lebkuchenherzen gestalten"), inhalt="Aufbau",
                           aktion=aktion, sichtbarkeit=kw.pop("sichtbarkeit", "beide"),
                           veroeffentlicht=kw.pop("veroeffentlicht", True))
        s.add(w); s.commit()
        return w.id
    finally:
        s.close()


def test_formular_speichert_aktion(admin):
    admin.post("/admin/wissen/new", data={"titel": "Anleitung X", "aktion": "Lebkuchenherzen",
                                          "sichtbarkeit": "beide", "veroeffentlicht": "true"})
    s = SessionLocal()
    try:
        w = s.query(Wissensartikel).filter(Wissensartikel.titel == "Anleitung X").first()
        assert w.aktion == "Lebkuchenherzen"
        h = admin.get(f"/admin/wissen/{w.id}/edit").text
        assert '<option value="Lebkuchenherzen" selected>' in h
    finally:
        s.close()


def test_nur_gebuchte_und_freigegebene():
    akt = f"Aktion-{uuid.uuid4().hex[:6]}"
    sichtbar = _artikel(akt)
    _artikel(akt, titel="Nur intern", sichtbarkeit="admin")
    _artikel(akt, titel="Entwurf", veroeffentlicht=False)
    s = SessionLocal()
    try:
        ev = s.get(Event, make_event(produkte=f"Kinderschminken, {akt}"))
        assert [w.id for w in anleitungen_fuer(s, ev)] == [sichtbar]
        anders = s.get(Event, make_event(produkte="Kinderschminken"))
        assert sichtbar not in [w.id for w in anleitungen_fuer(s, anders)]
    finally:
        s.close()


def test_briefing_mail_hat_karte(mails):
    ev = briefing_event_ns()
    email_service.send_briefing([briefing_dl_ns()], ev, "https://x",
                                anleitungen=[(101, "Lebkuchenherzen gestalten")])
    html = mails[-1][2]
    assert "Anleitung zu deiner Aktion" in html
    assert "https://x/portal/wissen/101" in html
    assert "Lebkuchenherzen gestalten ansehen" in html
    # direkt nach der Karte „Aktionen“, nicht oben (Aykut 03.12.2026)
    assert html.index(">Aktionen<") < html.index("Anleitung zu deiner Aktion")
    assert "__ANLEITUNG__" not in html


def test_briefing_kuenstler_ohne_karte(mails):
    dl = briefing_dl_ns()
    email_service.send_briefing([dl], briefing_event_ns(), "https://x", rollen={dl.id: "Künstler"},
                                anleitungen=[(101, "Lebkuchenherzen gestalten")])
    html = mails[-1][2]
    assert "Anleitung zu deiner Aktion" not in html
    assert "__ANLEITUNG__" not in html


def test_briefing_ohne_anleitung_keine_karte(mails):
    email_service.send_briefing([briefing_dl_ns()], briefing_event_ns(), "https://x")
    assert "Anleitung zu deiner Aktion" not in mails[-1][2]


def test_portal_job_zeigt_anleitung(client):
    akt = f"Aktion-{uuid.uuid4().hex[:6]}"
    wid = _artikel(akt, titel="Aufbau Test")
    d = make_dienstleister()
    ev = make_event(produkte=akt, datum=date.today() + timedelta(days=3))
    make_anfrage(ev, d, status="Ja")
    login_portal(client, d)
    h = client.get("/portal").text
    assert f'href="/portal/wissen/{wid}"' in h
    assert "Anleitung ansehen: Aufbau Test" in h


def test_portal_kuenstler_ohne_anleitung(client):
    akt = f"Aktion-{uuid.uuid4().hex[:6]}"
    _artikel(akt, titel="Aufbau Kuenstler")
    d = make_dienstleister()
    ev = make_event(produkte=akt, datum=date.today() + timedelta(days=3))
    make_anfrage(ev, d, status="Ja", rolle="Künstler")
    login_portal(client, d)
    assert "Anleitung ansehen: Aufbau Kuenstler" not in client.get("/portal").text
