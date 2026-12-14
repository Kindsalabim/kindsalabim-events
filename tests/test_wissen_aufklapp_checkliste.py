"""Wissensbasis wie Confluence: aufklappbare Abschnitte („>“-Zeile) und Checklisten
(Aykut 14.12.2026, Seite „Kundenpflege“ mit Weihnachtslisten je Jahr)."""
from database import SessionLocal
from models import Wissensartikel
from routes.wissen import checkliste_umschalten, render_markdown

CHECK = ('<ul><li data-list="unchecked">Karten bestellen</li>'
         '<li data-list="checked">Schokolade bestellen</li></ul>')


def _artikel(inhalt):
    s = SessionLocal()
    try:
        w = Wissensartikel(titel="Kundenpflege-Test", inhalt=inhalt, sichtbarkeit="admin",
                           veroeffentlicht=True)
        s.add(w); s.commit()
        return w.id
    finally:
        s.close()


def test_checkliste_bleibt_beim_saeubern_erhalten():
    h = render_markdown(CHECK)
    assert 'data-list="unchecked"' in h and 'data-list="checked"' in h


def test_umschalten_trifft_den_richtigen_punkt():
    assert checkliste_umschalten(CHECK, 0, "checked").count('data-list="checked"') == 2
    assert checkliste_umschalten(CHECK, 1, "unchecked").count('data-list="unchecked"') == 2
    assert checkliste_umschalten(CHECK, 2, "checked") is None
    assert checkliste_umschalten(CHECK, 0, "<script>") is None


def test_haekchen_in_der_ansicht_speichern(admin):
    aid = _artikel(CHECK)
    assert admin.post(f"/admin/wissen/{aid}/check", data={"nr": 0, "wert": "checked"}).status_code == 200
    s = SessionLocal()
    try:
        assert s.get(Wissensartikel, aid).inhalt.count('data-list="checked"') == 2
    finally:
        s.close()
    assert admin.post(f"/admin/wissen/{aid}/check", data={"nr": 9, "wert": "checked"}).status_code == 400


def test_ansicht_bindet_aufklappen_ein(admin):
    aid = _artikel("<p>&gt;Weihnachtsgrüße 2024</p><table><tr><td>KR</td></tr></table>")
    h = admin.get(f"/admin/wissen/b/{aid}").text
    assert "wissen-aufklapp" in h and f"/admin/wissen/{aid}/check" in h
    assert "&gt;Weihnachtsgrüße 2024" in h
