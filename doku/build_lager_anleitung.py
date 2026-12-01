# -*- coding: utf-8 -*-
"""Lager-Anleitung für Logistiker (static/lager-zugang-logistiker.pdf).

Eine A4-Seite: Lageplan + Zugang mit dem digitalen Schlüssel. Geht automatisch mit
dem Briefing an den eingeteilten Logistiker, bei beiden Marken (Aykut 01.12.2026).
Inhalt aus „Öffnen mit digitalem Zugangsschlüssel.docx“ und „Lageplan Stellplatz.png“.

Aufruf aus dem Repo-Wurzelverzeichnis:
    PYTHONUTF8=1 python doku/build_lager_anleitung.py
"""
import os

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "static", "lager-zugang-logistiker.pdf")
IMG = os.path.join(REPO, "static", "img")

W, H = A4
M = 16 * mm
NAVY = (0 / 255, 56 / 255, 100 / 255)
GRUEN = (26 / 255, 122 / 255, 26 / 255)
INK = (0.09, 0.11, 0.15)
GRAU = (0.42, 0.45, 0.50)
HELL = (0.95, 0.96, 0.98)


def umbrechen(text, font, size, breite):
    zeilen, zeile = [], ""
    for wort in text.split():
        probe = f"{zeile} {wort}".strip()
        if stringWidth(probe, font, size) <= breite:
            zeile = probe
        else:
            zeilen.append(zeile)
            zeile = wort
    if zeile:
        zeilen.append(zeile)
    return zeilen


def bild(c, pfad, x, y, hoehe):
    r = ImageReader(pfad)
    iw, ih = r.getSize()
    breite = hoehe * iw / ih
    c.drawImage(r, x, y, breite, hoehe, mask="auto")
    return breite


def schritt(c, y, nr, titel, punkte, farbe, icon=None):
    """Karte mit Nummer, Titel und Stichpunkten; gibt das neue y zurück. `icon` steht
    rechts in der Karte (App-Symbol, damit niemand die falsche App lädt)."""
    textbreite = W - 2 * M - 22 * mm - (24 * mm if icon else 0)
    zeilen = []
    for p in punkte:
        z = umbrechen(p, "Helvetica", 10.5, textbreite - 5 * mm)
        zeilen.append(z)
    hoehe = 12 * mm + sum(len(z) for z in zeilen) * 5.2 * mm
    if icon:
        hoehe = max(hoehe, 30 * mm)
    c.setFillColorRGB(*HELL)
    c.roundRect(M, y - hoehe, W - 2 * M, hoehe, 3 * mm, stroke=0, fill=1)
    if icon:
        g = 18 * mm
        ix = W - M - g - 5 * mm
        c.drawImage(ImageReader(icon), ix, y - 5 * mm - g, g, g, mask="auto")
        c.setFillColorRGB(*GRAU)
        c.setFont("Helvetica", 8)
        c.drawCentredString(ix + g / 2, y - 5 * mm - g - 3.8 * mm, "So sieht die App aus")
    c.setFillColorRGB(*farbe)
    c.circle(M + 9 * mm, y - 8 * mm, 4.6 * mm, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(M + 9 * mm, y - 9.6 * mm, str(nr))
    tx = M + 18 * mm
    c.setFillColorRGB(*INK)
    c.setFont("Helvetica-Bold", 12.5)
    c.drawString(tx, y - 9.4 * mm, titel)
    yy = y - 15.5 * mm
    c.setFont("Helvetica", 10.5)
    for z in zeilen:
        c.setFillColorRGB(*farbe)
        c.circle(tx + 1.2 * mm, yy + 1.2 * mm, 0.8 * mm, stroke=0, fill=1)
        c.setFillColorRGB(*INK)
        for i, zeile in enumerate(z):
            c.drawString(tx + 4.5 * mm, yy, zeile)
            yy -= 5.2 * mm
    return y - hoehe - 4 * mm


def bauen():
    c = rl_canvas.Canvas(OUT, pagesize=A4)
    c.setTitle("Lager Sophienstraße – Zugang für Logistiker")

    # Kopf: beide Logos, das Lager gehört zu beiden Marken
    y = H - M
    lb = bild(c, os.path.join(IMG, "logo-kindsalabim.png"), M, y - 13 * mm, 13 * mm)
    bild(c, os.path.join(IMG, "logo-knallfrosch.png"), M + lb + 8 * mm, y - 13 * mm, 13 * mm)
    y -= 22 * mm
    c.setFillColorRGB(*NAVY)
    c.setFont("Helvetica-Bold", 21)
    c.drawString(M, y, "Material abholen: So kommst du ins Lager")
    y -= 7 * mm
    c.setFillColorRGB(*GRAU)
    c.setFont("Helvetica", 11.5)
    c.drawString(M, y, "Lager Sophienstraße 5, 45130 Essen")
    y -= 7 * mm

    # Lageplan
    r = ImageReader(os.path.join(IMG, "lageplan-lager.png"))
    iw, ih = r.getSize()
    breite = W - 2 * M
    hoehe = breite * ih / iw
    c.drawImage(r, M, y - hoehe, breite, hoehe, mask="auto")
    c.setStrokeColorRGB(0.85, 0.87, 0.9)
    c.rect(M, y - hoehe, breite, hoehe, stroke=1, fill=0)
    y -= hoehe + 5 * mm
    c.setFillColorRGB(*INK)
    c.setFont("Helvetica", 10.5)
    c.drawString(M, y, "Folge dem roten Pfeil von der Sophienstraße bis zum Stellplatz vor der Garage.")
    y -= 8 * mm

    y = schritt(c, y, 1, "Vorab zu Hause (mit WLAN)", [
        "Lade die App „Hörmann BlueSecur“ aus dem App Store oder Google Play Store.",
        "Lade den digitalen Schlüssel über den Link, den du von uns bekommst.",
        "Wichtig: Der Schlüssel muss innerhalb von 24 Stunden nach Erhalt heruntergeladen werden.",
    ], NAVY, icon=os.path.join(IMG, "app-hoermann-bluesecur.png"))
    y = schritt(c, y, 2, "Am Garagentor", [
        "Schalte Bluetooth an deinem Handy ein.",
        "Tippe in der Nähe des Tors auf den Link für den digitalen Schlüssel. Öffnet sich der "
        "Browser, tippe dort auf „In der App öffnen“.",
        "Jetzt öffnest du das Tor mit der App.",
    ], NAVY)
    y = schritt(c, y, 3, "Beim Gehen", [
        "Schließe das Tor mit dem Schalter rechts neben dem Garagentor oder in der App mit "
        "demselben Knopf.",
    ], NAVY)

    # Hilfe
    c.setFillColorRGB(*GRUEN)
    c.roundRect(M, y - 15 * mm, W - 2 * M, 15 * mm, 3 * mm, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 11.5)
    c.drawString(M + 6 * mm, y - 6.5 * mm, "Es klappt nicht? Ruf an:")
    c.setFont("Helvetica", 11.5)
    c.drawString(M + 6 * mm, y - 11.8 * mm, "Ayhan 0178 2871021  ·  Aykut 0177 7442137")
    c.save()
    print(f"geschrieben: {OUT}")


if __name__ == "__main__":
    bauen()
