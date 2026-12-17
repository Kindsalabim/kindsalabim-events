"""PDFs in Wissensartikeln (Aykut 17.12.2026): Knopf „PDF“ im Editor lädt sofort hoch und
setzt einen Link in den Text. Steht der Link beim Speichern nicht mehr im Text, wird das PDF
gelöscht. Portal nur, wenn der Artikel dort sichtbar ist. R2 ist hier ein Ersatz im Speicher."""
import pytest

from conftest import login_portal
from database import SessionLocal
from factories import make_dienstleister
from models import WissenDatei, Wissensartikel
from routes import fotos, wissen

PDF = b"%PDF-1.4\n% Test\n"


class _R2:
    def __init__(self):
        self.objekte, self.geloescht = {}, []

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objekte[Key] = Body

    def delete_object(self, Bucket, Key):
        self.geloescht.append(Key)
        self.objekte.pop(Key, None)


@pytest.fixture
def r2(monkeypatch):
    fake = _R2()
    monkeypatch.setattr(fotos, "_r2_client", lambda: fake)
    monkeypatch.setattr(fotos, "generate_presigned_url",
                        lambda key, expires=3600: f"https://r2.example/{key}")
    return fake


def _artikel(**kw):
    s = SessionLocal()
    try:
        w = Wissensartikel(titel=kw.pop("titel", "PDF-Artikel"), inhalt=kw.pop("inhalt", "Text"),
                           sichtbarkeit=kw.pop("sichtbarkeit", "beide"),
                           veroeffentlicht=True, parent_id=kw.pop("parent_id", None))
        s.add(w); s.commit()
        return w.id
    finally:
        s.close()


def _dateien(aid):
    s = SessionLocal()
    try:
        return [(d.id, d.filename, d.r2_key) for d in
                s.query(WissenDatei).filter(WissenDatei.artikel_id == aid).all()]
    finally:
        s.close()


def _hoch(admin, aid, name="Ablauf.pdf", data=PDF):
    return admin.post(f"/admin/wissen/{aid}/datei", files={"datei": (name, data, "application/pdf")})


def _speichern(admin, aid, inhalt):
    return admin.post(f"/admin/wissen/{aid}/edit", follow_redirects=False,
                      data={"titel": "PDF-Artikel", "inhalt": inhalt, "sichtbarkeit": "beide",
                            "veroeffentlicht": "true"})


def test_hochladen_gibt_link_fuer_den_editor(admin, r2):
    aid = _artikel()
    r = _hoch(admin, aid)
    assert r.status_code == 200
    j = r.json()
    assert j["name"] == "Ablauf.pdf" and j["url"] == f"/admin/wissen/datei/{j['id']}"
    (did, _, key), = _dateien(aid)
    assert did == j["id"] and key.startswith(f"wissen/{aid}/") and key in r2.objekte
    o = admin.get(j["url"], follow_redirects=False)
    assert o.status_code == 303 and o.headers["location"] == f"https://r2.example/{key}"


def test_editor_hat_den_knopf(admin):
    aid = _artikel()
    h = admin.get(f"/admin/wissen/{aid}/edit").text
    assert "'pdf'" in h and f"/admin/wissen/{aid}/datei" in h
    assert "zuerst einmal speichern" in admin.get("/admin/wissen/new").text


def test_kein_pdf_zu_gross_kein_speicher(admin, r2, monkeypatch):
    aid = _artikel()
    r = _hoch(admin, aid, "bild.pdf", b"\x89PNG....")
    assert r.status_code == 400 and "Nur PDF" in r.json()["fehler"]
    monkeypatch.setattr(wissen, "PDF_MAX_MB", 0)
    assert "zu groß" in _hoch(admin, aid).json()["fehler"]
    monkeypatch.setattr(wissen, "PDF_MAX_MB", 20)
    monkeypatch.setattr(fotos, "_r2_client", lambda: None)
    assert _hoch(admin, aid).status_code == 503
    assert _dateien(aid) == [] and r2.objekte == {}


def test_link_weg_beim_speichern_loescht_das_pdf(admin, r2):
    aid = _artikel()
    bleibt, weg = _hoch(admin, aid, "bleibt.pdf").json(), _hoch(admin, aid, "weg.pdf").json()
    key_weg = [k for i, _, k in _dateien(aid) if i == weg["id"]][0]
    _speichern(admin, aid, f'<p><a href="{bleibt["url"]}">📄 bleibt.pdf</a></p>')
    assert [x[0] for x in _dateien(aid)] == [bleibt["id"]]
    assert key_weg in r2.geloescht


def test_artikel_loeschen_raeumt_pdfs_der_unterseiten_auf(admin, r2):
    oben = _artikel(titel="Oben")
    unten = _artikel(titel="Unten", parent_id=oben)
    for aid in (oben, unten):
        _hoch(admin, aid, f"{aid}.pdf")
    keys = [_dateien(oben)[0][2], _dateien(unten)[0][2]]
    admin.post(f"/admin/wissen/{oben}/delete")
    assert _dateien(oben) == [] and _dateien(unten) == []
    assert set(keys) <= set(r2.geloescht)


def test_portal_link_und_sichtbarkeit(client, admin, r2):
    sichtbar = _artikel(titel="Für alle")
    intern = _artikel(titel="Intern", sichtbarkeit="admin")
    d_s, d_i = _hoch(admin, sichtbar).json(), _hoch(admin, intern).json()
    _speichern(admin, sichtbar, f'<p><a href="{d_s["url"]}">📄 Ablauf.pdf</a></p>')
    admin.cookies.clear()
    login_portal(client, make_dienstleister())
    h = client.get(f"/portal/wissen/{sichtbar}").text
    assert f"/portal/wissen/datei/{d_s['id']}" in h and "/admin/wissen/datei/" not in h
    assert client.get(f"/portal/wissen/datei/{d_s['id']}", follow_redirects=False).status_code == 303
    assert client.get(f"/portal/wissen/datei/{d_i['id']}", follow_redirects=False).status_code == 404
