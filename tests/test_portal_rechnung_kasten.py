"""Kasten „Für deine Rechnung“ bei vergangenen Einsätzen im Portal (Aykut 08.12.2026,
Anlass Lara Lenuweit: „Wie viel kann ich dafür nochmal berechnen?“)."""
from datetime import date, timedelta

import routes.portal as portal_routes
from conftest import login_portal
from factories import make_anfrage, make_dienstleister, make_event


def test_kuenstler_budget_und_adresse(client):
    d = make_dienstleister(rolle="Künstler")
    ev = make_event(kunde_firma="Kunde Rechnung K", datum=date.today() - timedelta(days=2),
                    marke="Knallfrosch")
    make_anfrage(ev, d, rolle="Künstler", budget=300)
    login_portal(client, d)
    h = client.get("/portal").text
    assert "Für deine Rechnung" in h
    assert "300,00 € netto pauschal, inkl. Fahrtkosten" in h
    assert "Knallfrosch Kinderevents" in h
    assert "<details class=\"px-1\" open>" in h


def test_teamer_stundensatz(client):
    d = make_dienstleister(stundensatz_teamer=20)
    ev = make_event(datum=date.today() - timedelta(days=5), startzeit="14:00", endzeit="17:00")
    make_anfrage(ev, d)
    login_portal(client, d)
    h = client.get("/portal").text
    assert "Für deine Rechnung" in h
    assert "à 20,00 €/Std.) plus Fahrzeit" in h


def test_alter_einsatz_ohne_kasten(client):
    d = make_dienstleister(stundensatz_teamer=20)
    ev = make_event(kunde_firma="Kunde Alt", datum=date.today() - timedelta(days=200))
    make_anfrage(ev, d)
    login_portal(client, d)
    h = client.get("/portal").text
    assert "Kunde Alt" in h
    assert "Für deine Rechnung" not in h


def test_bestellung_pdf_nur_eigene(client, monkeypatch):
    monkeypatch.setattr(portal_routes, "generate_presigned_url", lambda key: f"https://r2.example/{key}")
    d = make_dienstleister()
    fremd = make_dienstleister()
    ev = make_event(datum=date.today() - timedelta(days=1))
    aid = make_anfrage(ev, d, bestellung_r2_key="dienstleister/x/bestellungen/a.pdf")
    fid = make_anfrage(ev, fremd, bestellung_r2_key="dienstleister/y/bestellungen/b.pdf")
    login_portal(client, d)
    assert f'href="/portal/bestellung/{aid}.pdf"' in client.get("/portal").text
    r = client.get(f"/portal/bestellung/{aid}.pdf", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("a.pdf")
    assert client.get(f"/portal/bestellung/{fid}.pdf", follow_redirects=False).status_code == 404
