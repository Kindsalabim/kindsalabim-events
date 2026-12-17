"""PDFs an Wissensartikeln (Aykut 17.12.2026): hochladen, öffnen, löschen; Portal nur,
wenn der Artikel dort sichtbar ist. R2 ist hier ein Ersatz im Speicher, nie der echte."""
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
        w = Wissensartikel(titel=kw.pop("titel", "PDF-Artikel"), inhalt="Text",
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


def test_hochladen_und_anzeigen(admin, r2):
    aid = _artikel()
    r = admin.post(f"/admin/wissen/{aid}/dateien", follow_redirects=False,
                   files=[("dateien", ("Ablauf.pdf", PDF, "application/pdf")),
                          ("dateien", ("Lageplan.pdf", PDF, "application/pdf"))])
    assert r.status_code == 303 and "datei_fehler" not in r.headers["location"]
    d = _dateien(aid)
    assert [x[1] for x in d] == ["Ablauf.pdf", "Lageplan.pdf"]
    assert all(x[2].startswith(f"wissen/{aid}/") and x[2] in r2.objekte for x in d)
    h = admin.get(f"/admin/wissen/b/{aid}").text
    assert "Ablauf.pdf" in h and f"/admin/wissen/datei/{d[0][0]}" in h
    o = admin.get(f"/admin/wissen/datei/{d[0][0]}", follow_redirects=False)
    assert o.status_code == 303 and o.headers["location"] == f"https://r2.example/{d[0][2]}"


def test_kein_pdf_wird_abgelehnt(admin, r2):
    aid = _artikel()
    r = admin.post(f"/admin/wissen/{aid}/dateien", follow_redirects=False,
                   files=[("dateien", ("bild.pdf", b"\x89PNG....", "application/pdf"))])
    assert "datei_fehler=kein_pdf" in r.headers["location"]
    assert _dateien(aid) == [] and r2.objekte == {}
    assert "Nur PDF-Dateien" in admin.get(f"/admin/wissen/b/{aid}?datei_fehler=kein_pdf").text


def test_zu_gross(admin, r2, monkeypatch):
    monkeypatch.setattr(wissen, "PDF_MAX_MB", 0)
    aid = _artikel()
    r = admin.post(f"/admin/wissen/{aid}/dateien", follow_redirects=False,
                   files=[("dateien", ("gross.pdf", PDF, "application/pdf"))])
    assert "datei_fehler=zu_gross" in r.headers["location"] and _dateien(aid) == []


def test_ohne_speicher_klare_meldung(admin, monkeypatch):
    monkeypatch.setattr(fotos, "_r2_client", lambda: None)
    aid = _artikel()
    r = admin.post(f"/admin/wissen/{aid}/dateien", follow_redirects=False,
                   files=[("dateien", ("a.pdf", PDF, "application/pdf"))])
    assert "datei_fehler=speicher" in r.headers["location"] and _dateien(aid) == []


def test_loeschen_entfernt_auch_im_speicher(admin, r2):
    aid = _artikel()
    admin.post(f"/admin/wissen/{aid}/dateien",
               files=[("dateien", ("weg.pdf", PDF, "application/pdf"))])
    did, _, key = _dateien(aid)[0]
    admin.post(f"/admin/wissen/datei/{did}/delete")
    assert _dateien(aid) == [] and key in r2.geloescht


def test_artikel_loeschen_raeumt_pdfs_der_unterseiten_auf(admin, r2):
    oben = _artikel(titel="Oben")
    unten = _artikel(titel="Unten", parent_id=oben)
    for aid in (oben, unten):
        admin.post(f"/admin/wissen/{aid}/dateien",
                   files=[("dateien", (f"{aid}.pdf", PDF, "application/pdf"))])
    keys = [_dateien(oben)[0][2], _dateien(unten)[0][2]]
    admin.post(f"/admin/wissen/{oben}/delete")
    assert _dateien(oben) == [] and _dateien(unten) == []
    assert set(keys) <= set(r2.geloescht)


def test_portal_nur_wenn_artikel_sichtbar(client, admin, r2):
    sichtbar = _artikel(titel="Für alle")
    intern = _artikel(titel="Intern", sichtbarkeit="admin")
    for aid in (sichtbar, intern):
        admin.post(f"/admin/wissen/{aid}/dateien",
                   files=[("dateien", ("info.pdf", PDF, "application/pdf"))])
    d_sichtbar, d_intern = _dateien(sichtbar)[0][0], _dateien(intern)[0][0]
    admin.cookies.clear()
    login_portal(client, make_dienstleister())
    assert f"/portal/wissen/datei/{d_sichtbar}" in client.get(f"/portal/wissen/{sichtbar}").text
    assert client.get(f"/portal/wissen/datei/{d_sichtbar}",
                      follow_redirects=False).status_code == 303
    assert client.get(f"/portal/wissen/datei/{d_intern}",
                      follow_redirects=False).status_code == 404
