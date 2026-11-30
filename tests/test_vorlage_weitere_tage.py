"""AB-Fenster-Link des Assistenten mit `weitere_tage` (Vertrag 1.1a, 30.11.2026, Fall
Regenbogenhaus: zwei Zaubershows 18.04. und 29.08.2027)."""
from urllib.parse import urlencode

from routes.admin import _weitere_tage

BASIS = {"vorlage": "1", "datum": "2027-04-18", "startzeit": "15:30", "anlass": "Zaubershow",
         "kunde_firma": "Regenbogenhaus", "art": "Z", "ab_nummer": "AB0700"}


def _seite(admin, **extra):
    return admin.get("/admin/events/new?" + urlencode({**BASIS, **extra})).text


def test_ein_weiterer_tag_mit_uhrzeit(admin):
    h = _seite(admin, weitere_tage="2027-08-29 15:30")
    assert 'name="extra_datum" value="2027-08-29"' in h
    assert "2 Termintage erkannt" in h


def test_zwei_weitere_tage_mit_und_ohne_uhrzeit(admin):
    h = _seite(admin, weitere_tage="2027-08-29 15:30-16:15;2027-09-05")
    assert 'name="extra_datum" value="2027-08-29"' in h
    assert 'name="extra_datum" value="2027-09-05"' in h
    assert "3 Termintage erkannt" in h


def test_parser():
    assert _weitere_tage("2027-08-29 15:30-16:15;2027-09-05") == [
        {"datum": "2027-08-29", "start": "15:30", "ende": "16:15", "teamer": None, "kuenstler": None},
        {"datum": "2027-09-05", "start": "", "ende": "", "teamer": None, "kuenstler": None}]
    # Zeit außerhalb des Rasters → leer; kaputte Einträge still weg
    assert _weitere_tage("2027-08-29 15:31;29.08.2027;2027-02-30;quatsch;") == [
        {"datum": "2027-08-29", "start": "", "ende": "", "teamer": None, "kuenstler": None}]


def test_kaputter_eintrag_wird_uebersprungen(admin):
    h = _seite(admin, weitere_tage="morgen;2027-08-29")
    assert 'name="extra_datum" value="2027-08-29"' in h
    assert "2 Termintage erkannt" in h


def test_ohne_weitere_tage_wie_bisher(admin):
    h = _seite(admin)
    assert 'name="extra_datum" value="2' not in h
    assert "Termintage erkannt" not in h
    assert "Vorausgefüllt aus der Auftragsbestätigung" in h


def test_nur_mit_vorlage(admin):
    h = admin.get("/admin/events/new?" + urlencode({"weitere_tage": "2027-08-29"})).text
    assert 'name="extra_datum" value="2027-08-29"' not in h
