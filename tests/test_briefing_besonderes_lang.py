"""Langes „Besonderes“ im Briefing-PDF (Aykut 01.12.2026): Vorher rutschte die Box allein
in die rechte Spalte von Seite 2, links blieb alles leer. Jetzt volle Breite und
fortgesetzt über die Seite."""
import io

import fitz

from briefing_pdf import build_briefing_pdf
from factories import briefing_event_ns, briefing_dl_ns

LANG = "\n\n".join([
    "Es kommt täglich eine dritte Person für 1 Std. zur Pausenvertretung.",
    "Aktionsfläche ist im Erdgeschoss direkt vor New Yorker, im Lageplan auf Seite 2 haben "
    "wir sie orange markiert. Strom ist an der Fläche vorhanden. Bei Ankunft meldet sich "
    "Vessa bei Sascha oder Moritz kurz an.",
    "Die Anzahl der gleichzeitig teilnehmenden Kinder steuert ihr vor Ort, als Richtwert "
    "gelten etwa 10 Kinder gleichzeitig. (Letztes Jahr haben wir zu viele Kinder gleichzeitig "
    "basteln lassen und es war sehr stressig.)",
    "Eingeplant sind 100 Lebkuchenherzen am Freitag und 200 am Samstag.",
    "Zwei Tische mit Bestuhlung stehen bereit.",
    "Unseren Müll müssen wir im Anschluss selbst mitnehmen. (Mülleimer und Tüten legen wir dazu.)",
    "Am Sonntag kommt Maja 14:30-16:30 zur Entlastung und Pausenablösung.",
    "Team-Tshirts packen wir zum Material dazu. Zieht euch gerne ein Longsleeve darunter an, "
    "für den Fall dass es kühl ist im Center.",
] * 2)


def _seiten(ev):
    pdf = build_briefing_pdf(ev, [briefing_dl_ns()])
    return [s.get_text() for s in fitz.open(stream=io.BytesIO(pdf), filetype="pdf")]


def test_langes_besonderes_beginnt_auf_seite_1_und_geht_weiter():
    seiten = _seiten(briefing_event_ns(hinweise=LANG, cl_teamkleidung="Team-Shirt",
                                       cl_verpflegung="Getränke vor Ort"))
    assert "Besonderes" in seiten[0]
    assert "Pausenvertretung" in seiten[0]
    assert "Besonderes (Fortsetzung)" in "".join(seiten[1:])
    text = "".join(seiten).replace("\n", " ")
    assert text.count("kühl ist im Center") == 2          # nichts verloren, nichts doppelt
    assert "Rechnung senden an" in "".join(seiten)


def test_kurzes_besonderes_bleibt_rechts():
    seiten = _seiten(briefing_event_ns(hinweise="Bitte pünktlich sein."))
    assert len(seiten) == 1
    assert "Besonderes" in seiten[0] and "Fortsetzung" not in seiten[0]
