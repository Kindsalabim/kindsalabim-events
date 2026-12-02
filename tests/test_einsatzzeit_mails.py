"""Eigenes Zeitfenster einer Person (einsatz_von/bis) auch in der Erinnerung 2 Tage
vorher und in der Briefing-Mail, nicht nur in Anfrage-Mail/PDF (Aykut 02.12.2026)."""
from datetime import date, timedelta
from types import SimpleNamespace

import email_service


def _ev(**over):
    base = dict(id=1, marke="Kindsalabim", anlass="Weihnachtsfeier", kunde_firma="DZ HYP AG",
                datum=date.today() + timedelta(days=2), startzeit="15:00", endzeit="18:00",
                veranstaltungsort="Sentmaringer Weg 1, 48151 Münster", produkte="Kinderschminken",
                teamleiter_id=None, logistiker_id=None, hinweise="", kunde_kontakt="",
                kunde_telefon="", ankunft_modus="auto", treffpunkt=None)
    base.update(over)
    return SimpleNamespace(**base)


DL = SimpleNamespace(id=7, vorname="Birgit", nachname="B", telefon="0151", email="b@x.de")


def test_erinnerung_mit_eigener_zeit(mails):
    a = SimpleNamespace(einsatz_von="16:00", einsatz_bis="17:00")
    email_service.send_einsatz_erinnerung(DL, _ev(), a)
    html = mails[-1][2]
    assert "15:00 – 18:00 Uhr" in html
    assert "Deine Einsatzzeit" in html and "16:00 – 17:00 Uhr" in html


def test_erinnerung_ohne_eigene_zeit_wie_bisher(mails):
    email_service.send_einsatz_erinnerung(DL, _ev(), SimpleNamespace(einsatz_von=None))
    html = mails[-1][2]
    assert ">Uhrzeit<" in html and "Deine Einsatzzeit" not in html


def test_briefing_mail_mit_eigener_zeit(mails):
    andere = SimpleNamespace(id=8, vorname="Max", nachname="M", telefon="0152", email="m@x.de")
    email_service.send_briefing([DL, andere], _ev(), "https://x", zeiten={7: "16:00–17:00 Uhr"})
    html_birgit = next(m[2] for m in mails if m[0] == "b@x.de")
    html_max = next(m[2] for m in mails if m[0] == "m@x.de")
    assert "Deine Einsatzzeit: 16:00–17:00 Uhr" in html_birgit
    assert "Deine Einsatzzeit" not in html_max
    # im Team steht die Zeit bei Birgit, für alle sichtbar
    assert "16:00–17:00 Uhr" in html_max
