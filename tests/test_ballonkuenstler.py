"""Kürzel „(Ballonkünstler)“: Ballons durch Personal, Aykut tritt nicht auf.

Fall Herten (Aykut 14.12.2026): Eine reine Ballon-Reservierung stand als (B) im Kalender,
der E-Mail-Assistent wertete den Tag als belegt, obwohl ein Künstler die Ballons macht.
Events: Ballon allein + „Benötigte Künstler“ > 0 → (Ballonkünstler). Reservierungen:
eigene Art „Ballonkünstler“.
"""
from datetime import date, timedelta
from types import SimpleNamespace

from calendar_service import _event_art, _reservierung_body, _title
from models import Event, Reservierung
from routes.admin import _reservierung_vorlage


def _ev(produkte, kuenstler=0):
    return SimpleNamespace(produkte=produkte, produkte_freitext="", anzahl_kuenstler=kuenstler)


def test_ballon_mit_kuenstler_ist_ballonkuenstler():
    assert _event_art(_ev("Ballonmodellage", 1)) == "Ballonkünstler"
    assert _event_art(_ev("Ballonmodellage", 2)) == "Ballonkünstler"


def test_ballon_ohne_kuenstler_bleibt_b():
    assert _event_art(_ev("Ballonmodellage", 0)) == "B"
    assert _event_art(_ev("Ballonmodellage", None)) == "B"


def test_andere_kuerzel_aendern_sich_nicht():
    # Aykut tritt mit Zaubershow/Workshop ohnehin auf, gemischte Events bleiben (div.)
    assert _event_art(_ev("Zaubershow, Ballonmodellage", 1)) == "ZB"
    assert _event_art(_ev("Ballonmodellage, Zauberworkshop", 1)) == "WORKSHOP+B"
    assert _event_art(_ev("Ballonmodellage, Kinderschminken", 2)) == "div."
    assert _event_art(_ev("Kinderschminken", 1)) == "Kischmi."


def test_titel_im_kalender():
    ev = SimpleNamespace(produkte="Ballonmodellage", produkte_freitext="", anzahl_kuenstler=1,
                         veranstaltungsort="Weg 1, 45699 Herten", kunde_firma="Jugendzentrum Nord",
                         kunde_kontakt="", anlass="Karneval", status="Gebucht")
    assert _title(ev).startswith("(Ballonkünstler) Herten, Jugendzentrum Nord")


def test_reservierung_im_kalender_und_link():
    r = SimpleNamespace(art="Ballonkünstler", veranstaltungsort="Weg 1, 45699 Herten",
                        kunde_firma="Jugendzentrum Nord", kunde_kontakt="", anlass="Karneval",
                        frist=None, kunde_telefon="", kunde_email="", notiz="",
                        datum=date(2027, 2, 7), startzeit="14:00", endzeit="17:00")
    assert _reservierung_body(r)["summary"].startswith("(Ballonkünstler) Herten")
    v = _reservierung_vorlage({"art": "Ballonkünstler", "datum": "2027-02-07", "startzeit": "14:00"})
    assert v.art == "Ballonkünstler"


def test_formulare_bieten_die_art_an(admin, db):
    assert 'value="Ballonkünstler"' in admin.get("/admin/reservierungen").text
    r = Reservierung(datum=date.today() + timedelta(days=90), kunde_firma="Ballon Edit",
                     art="Ballonkünstler", frist=date.today() + timedelta(days=80),
                     erstellt_am="2026-12-14T10:00:00")
    db.add(r); db.commit()
    h = admin.get(f"/admin/reservierungen/{r.id}/edit").text
    assert 'value="Ballonkünstler" selected' in h


def test_umwandeln_traegt_einen_kuenstler_ein(admin, db):
    tag = date.today() + timedelta(days=95)
    for firma, art in (("Ballon Umwandeln Personal", "Ballonkünstler"),
                       ("Ballon Umwandeln Selbst", "B")):
        r = Reservierung(datum=tag, kunde_firma=firma, art=art, startzeit="14:00",
                         endzeit="17:00", frist=tag - timedelta(days=10),
                         erstellt_am="2026-12-14T10:00:00")
        db.add(r); db.commit()
        assert admin.post(f"/admin/reservierungen/{r.id}/umwandeln",
                          follow_redirects=False).status_code == 303
    db.expire_all()
    personal = db.query(Event).filter_by(kunde_firma="Ballon Umwandeln Personal").one()
    selbst = db.query(Event).filter_by(kunde_firma="Ballon Umwandeln Selbst").one()
    assert personal.anzahl_kuenstler == 1
    assert (selbst.anzahl_kuenstler or 0) == 0
