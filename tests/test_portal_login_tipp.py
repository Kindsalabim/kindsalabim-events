"""Portal-Login mit Adress-Tipp (Aykut 03.12.2026, Carla Abate bekam keinen Link, weil
sie vermutlich eine andere Adresse eintippte):
- Wer über einen Link aus einer Mail kommt, sieht die hinterlegte Adresse angedeutet.
- Wer die Login-Seite direkt aufruft, sieht nur den allgemeinen Hinweis."""
import pytest

from auth import tipp_token
from email_service import send_einsatz_erinnerung, send_erinnerung
from factories import make_dienstleister, make_event, reload
from models import Dienstleister, Event
from routes.portal import adresse_andeuten


@pytest.mark.parametrize("email, erwartet", [
    ("info@kinder-schminkies.de", "i…@k…-s….de"),
    ("max.muster@gmail.com", "m….m…@g….com"),
    ("", ""),
    ("kaputt", ""),
])
def test_adresse_andeuten(email, erwartet):
    assert adresse_andeuten(email) == erwartet


def test_direkt_ohne_tipp(client):
    h = client.get("/portal/login").text
    assert "Nimm die E-Mail-Adresse, an die wir dir auch die Anfragen schicken." in h
    assert "Bitte gib deine Mailadresse ein" not in h


def test_mit_tipp_aus_mail(client):
    d = make_dienstleister(email="info@kinder-schminkies.de")
    h = client.get(f"/portal/login?tipp={tipp_token(reload(Dienstleister, d))}").text
    assert "Bitte gib deine Mailadresse ein" in h
    assert "i…@k…-s….de" in h
    assert "kinder-schminkies" not in h


def test_gefaelschter_tipp_zeigt_nichts(client):
    h = client.get("/portal/login?tipp=quatsch").text
    assert "Nimm die E-Mail-Adresse" in h


def test_inaktiv_kein_tipp(client):
    d = make_dienstleister(email="weg@example.com", aktiv=False)
    h = client.get(f"/portal/login?tipp={tipp_token(reload(Dienstleister, d))}").text
    assert "Bitte gib deine Mailadresse ein" not in h


def test_nicht_eingeloggt_tipp_wird_weitergereicht(client):
    d = make_dienstleister()
    t = tipp_token(reload(Dienstleister, d))
    r = client.get(f"/portal?tipp={t}", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/portal/login?tipp={t}"


def test_abgelaufener_magic_link_mit_tipp(client, db):
    d = make_dienstleister(email="alt@beispiel.de", magic_token="abc123",
                           magic_token_expires="2000-01-01T00:00:00")
    r = client.get("/portal/auth/abc123", follow_redirects=False)
    assert r.headers["location"].startswith("/portal/login?error=1&tipp=")
    h = client.get(r.headers["location"]).text
    assert "a…@b….de" in h


def test_danach_seite_hinweis(client):
    h = client.get("/portal/login?sent=1").text
    assert "Keine Mail bekommen? Schau im Spam-Ordner nach." in h


def test_mails_haben_tipp(mails):
    d = reload(Dienstleister, make_dienstleister())
    ev = reload(Event, make_event())
    send_erinnerung(d, ev)
    send_einsatz_erinnerung(d, ev)
    assert len(mails) == 2
    for _, _, html in mails:
        assert "/portal?tipp=" in html
