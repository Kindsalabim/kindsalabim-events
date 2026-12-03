"""Rückmeldung der Social-App an die Events-App (Vertrag 1.3a, Aykut 04.12.2026).

Bis dahin erfuhr die Events-App nie, ob aus einem übergebenen Foto ein Post wurde.
Die Social-App meldet jetzt freigegeben / veroeffentlicht / verworfen mit Link; die
Foto-Kachel unter „Abschluss" zeigt das. Jeder Aufruf landet im Verbindungs-Monitor.
"""
from datetime import date, datetime, timedelta

import pytest

import routes.admin as admin_routes
from database import SessionLocal
from factories import make_event, reload
from models import EventDatei, Verbindungslog

TAG = date.today() - timedelta(days=3)
URL = "/admin/api/social/status"
SECRET = {"X-Social-Secret": "geheim"}


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(admin_routes, "get_config", lambda: {"social_api_secret": "geheim"})


def _foto(event_id, name="bild.jpg"):
    s = SessionLocal()
    try:
        d = EventDatei(event_id=event_id, r2_key=f"berichte/{event_id}/{name}",
                       filename=name, typ="bericht_foto",
                       uploaded_at=datetime.now().isoformat(timespec="seconds"),
                       social_gesendet_am=datetime.now().isoformat(timespec="seconds"))
        s.add(d); s.commit()
        return d.id
    finally:
        s.close()


def _letzter_log(db):
    return (db.query(Verbindungslog).filter(Verbindungslog.schnittstelle == "social.status")
            .order_by(Verbindungslog.id.desc()).first())


def test_veroeffentlicht_speichert_link_und_plattform(client, db):
    eid = make_event(datum=TAG)
    fid = _foto(eid)
    r = client.post(URL, headers=SECRET, json={
        "quelle_id": f"event-{eid}-datei-{fid}", "status": "veroeffentlicht",
        "link": "https://www.facebook.com/kindsalabim/posts/1", "plattform": "facebook"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    d = reload(EventDatei, fid)
    assert d.social_status == "veroeffentlicht"
    assert d.social_link == "https://www.facebook.com/kindsalabim/posts/1"
    assert d.social_plattform == "facebook" and d.social_status_am
    log = _letzter_log(db)
    assert log.ok and log.status_code == 200 and log.bezug == f"event-{eid}"


def test_spaetere_meldung_ueberschreibt(client):
    eid = make_event(datum=TAG)
    fid = _foto(eid)
    q = f"event-{eid}-datei-{fid}"
    client.post(URL, headers=SECRET, json={"quelle_id": q, "status": "freigegeben"})
    assert reload(EventDatei, fid).social_status == "freigegeben"
    client.post(URL, headers=SECRET, json={"quelle_id": q, "status": "verworfen"})
    d = reload(EventDatei, fid)
    assert d.social_status == "verworfen" and d.social_link is None


def test_link_ohne_http_wird_ignoriert(client):
    eid = make_event(datum=TAG)
    fid = _foto(eid)
    r = client.post(URL, headers=SECRET, json={
        "quelle_id": f"event-{eid}-datei-{fid}", "status": "veroeffentlicht",
        "link": "javascript:alert(1)"})
    assert r.status_code == 200
    assert reload(EventDatei, fid).social_link is None


@pytest.mark.parametrize("kopf", [{}, {"X-Social-Secret": "falsch"}])
def test_ohne_richtiges_secret_401(client, db, kopf):
    eid = make_event(datum=TAG)
    fid = _foto(eid)
    r = client.post(URL, headers=kopf, json={
        "quelle_id": f"event-{eid}-datei-{fid}", "status": "freigegeben"})
    assert r.status_code == 401
    assert reload(EventDatei, fid).social_status is None
    log = _letzter_log(db)
    assert not log.ok and log.status_code == 401


def test_ohne_secret_in_der_events_app_401(client, monkeypatch):
    monkeypatch.setattr(admin_routes, "get_config", lambda: {})
    r = client.post(URL, headers={"X-Social-Secret": ""},
                    json={"quelle_id": "event-1-datei-1", "status": "freigegeben"})
    assert r.status_code == 401


@pytest.mark.parametrize("daten", [
    {"quelle_id": "event-1-datei-1", "status": "gepostet"},
    {"quelle_id": "datei-1", "status": "freigegeben"},
    {"status": "freigegeben"},
    ["kein", "objekt"],
])
def test_ungueltige_daten_422(client, daten):
    assert client.post(URL, headers=SECRET, json=daten).status_code == 422


def test_kein_json_422(client):
    r = client.post(URL, headers={**SECRET, "Content-Type": "application/json"}, content=b"{kaputt")
    assert r.status_code == 422


def test_unbekanntes_foto_oder_falsches_event_404(client, db):
    eid = make_event(datum=TAG)
    fid = _foto(eid)
    r = client.post(URL, headers=SECRET,
                    json={"quelle_id": f"event-{eid + 1}-datei-{fid}", "status": "freigegeben"})
    assert r.status_code == 404
    assert reload(EventDatei, fid).social_status is None
    assert "gibt es in der Events-App nicht" in _letzter_log(db).fehler


def test_kachel_zeigt_status_und_link(admin, monkeypatch):
    monkeypatch.setattr(admin_routes, "generate_presigned_url", lambda key: f"https://r2.example/{key}")
    eid = make_event(datum=TAG)
    f1, f2, f3 = _foto(eid, "a.jpg"), _foto(eid, "b.jpg"), _foto(eid, "c.jpg")
    admin.post(URL, headers=SECRET, json={
        "quelle_id": f"event-{eid}-datei-{f1}", "status": "veroeffentlicht",
        "link": "https://www.instagram.com/p/abc/", "plattform": "instagram"})
    admin.post(URL, headers=SECRET, json={"quelle_id": f"event-{eid}-datei-{f2}",
                                          "status": "freigegeben"})
    html = admin.get(f"/admin/events/{eid}").text
    assert 'href="https://www.instagram.com/p/abc/"' in html and "veröffentlicht ↗" in html
    assert "auf instagram" in html
    assert ">freigegeben</span>" in html
    assert ">gesendet</span>" in html   # f3: nur gesendet, noch keine Meldung


def test_schnittstelle_steht_im_monitor():
    import verbindungen
    assert verbindungen.SCHNITTSTELLEN["social.status"][1] == "ein"
