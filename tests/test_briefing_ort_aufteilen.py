"""„Briefing bearbeiten“ ohne Checkliste: der Veranstaltungsort aus dem Event wird an
der PLZ in Name / Straße / PLZ & Ort geteilt, nicht am ersten Komma (Aykut 02.12.2026:
„Schlosspark Heltorf“ stand in der Straße, die Straße bei PLZ & Ort)."""
import pytest

from factories import make_event
from routes.admin import _ort_aufteilen


@pytest.mark.parametrize("ort, erwartet", [
    ("Schlosspark Heltorf, Am Froschenteich 18A, 40489 Düsseldorf",
     ("Schlosspark Heltorf", "Am Froschenteich 18A", "40489 Düsseldorf")),
    ("Musterweg 5, 45127 Essen", ("", "Musterweg 5", "45127 Essen")),
    ("Musterweg 5 45127 Essen", ("", "Musterweg 5", "45127 Essen")),
    ("Zoo, Halle 3, Musterweg 5, 45127 Essen", ("Zoo, Halle 3", "Musterweg 5", "45127 Essen")),
    ("Kita Sonne, Weg 2, Essen", ("Kita Sonne", "Weg 2", "Essen")),
    ("Weg 2, Essen", ("", "Weg 2", "Essen")),
    ("Essen", ("", "Essen", "")),
    ("", ("", "", "")),
    (None, ("", "", "")),
])
def test_ort_aufteilen(ort, erwartet):
    assert _ort_aufteilen(ort) == erwartet


def test_formular_vorbelegung(admin):
    eid = make_event(veranstaltungsort="Schlosspark Heltorf, Am Froschenteich 18A, 40489 Düsseldorf")
    h = admin.get(f"/admin/events/{eid}/checklist/edit").text
    assert 'name="ort_name" value="Schlosspark Heltorf"' in h
    assert 'name="ort_strasse" value="Am Froschenteich 18A"' in h
    assert 'name="ort_plz_ort" value="40489 Düsseldorf"' in h


def test_checklisten_werte_haben_vorrang(admin):
    eid = make_event(veranstaltungsort="Schlosspark Heltorf, Am Froschenteich 18A, 40489 Düsseldorf",
                     cl_ort_gleich=False, cl_ort_strasse="Andere Str. 1", cl_ort_plz_ort="40489 Düsseldorf")
    h = admin.get(f"/admin/events/{eid}/checklist/edit").text
    assert 'name="ort_strasse" value="Andere Str. 1"' in h
    assert 'name="ort_name" value=""' in h
