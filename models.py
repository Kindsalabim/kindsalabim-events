from datetime import date

from sqlalchemy import Column, Integer, String, Text, Date, Time, ForeignKey, Boolean, Float, Table, UniqueConstraint
from sqlalchemy.orm import relationship, backref
from database import Base

# Gebuchte Aktionen, für die Material bestellt werden muss (Aykut 21.11.2026).
# Bewusst NICHT: Bunter Bastelspaß, Bastelspaß Weihnachten, Glitzertattoos.
BESTELL_AKTIONEN = ("Bastelaktion", "Buttonmaschine", "Prickeln",
                    "Knusperhäuschen", "Lebkuchenherzen", "Fotoaktion")

class Event(Base):
    __tablename__ = "events"

    id = Column(Integer, primary_key=True, index=True)
    anlass = Column(String, nullable=False)
    datum = Column(Date, nullable=False)         # echtes Datum (Anzeige TT.MM.JJJJ)
    startzeit = Column(String, nullable=False)   # HH:MM
    endzeit = Column(String, nullable=False)
    veranstaltungsort = Column(Text, nullable=False)
    kunde_firma = Column(String, nullable=False)
    kunde_adresse = Column(Text)                 # Firmenadresse des Kunden (intern, NICHT im Briefing)
    kunde_kontakt = Column(String)               # Buchungs-/E-Mail-Kontakt beim Kunden (intern)
    kunde_telefon = Column(String)
    kunde_email = Column(String)
    # Ansprechpartner vor Ort (fürs Team-Briefing) – kann vom Buchungskontakt abweichen.
    # Briefing-Priorität: Checkliste (cl_ansprechpartner_*) → vor_ort_* → alter kunde_kontakt.
    vor_ort_name = Column(String)
    weitere_ansprechpartner = Column(Text)  # JSON [{"name","telefon"}] – zusätzliche Ansprechpartner (Formular + Briefing)
    privatkunde = Column(Boolean, default=False)  # Vorkasse: Rechnung soll 14 Tage VOR dem Event raus (Cron-Erinnerung)
    vorkasse_erinnert = Column(Boolean, default=False)       # Vorkasse-Erinnerung schon gesendet? (Idempotenz)
    rechnung_mail_erinnert = Column(Boolean, default=False)  # Hinweis auf spezielle Rechnungs-Mail nach dem Event gesendet?
    vor_ort_telefon = Column(String)
    produkte = Column(Text)                      # kommagetrennt
    anzahl_teamer = Column(Integer, default=0)
    anzahl_kuenstler = Column(Integer, default=0)
    hinweise = Column(Text)
    interne_notiz = Column(Text)   # nur fürs Büro – nie in Briefing/Portal/Mails (Aykut 11.12.2026)
    aufbau_ab = Column(String)
    parkplatz = Column(String)
    outdoor_indoor = Column(String)
    verpflegung = Column(Boolean, default=False)     # Legacy: kommt jetzt aus der Checkliste (cl_verpflegung)
    teamkleidung = Column(Boolean, default=True)     # Legacy: kommt jetzt aus der Checkliste (cl_teamkleidung)
    material_mitnahme = Column(Boolean, default=False)  # Materialtransport nötig? steuert Logistik-Bedarf + 3-Wochen-Erinnerung
    material_bestellt = Column(Boolean, default=False)  # Material wurde bestellt – Bedingung für "Planung fertig"
    # Hand-Schalter für den Bestellbedarf: None = automatisch (siehe bestellung_noetig),
    # "ja" = Sonderfall (z. B. Extra-Deko), "nein" = trotz Material-Aktion keine Bestellung.
    bestellung_manuell = Column(String)
    # Logistik / Materialtransport
    material_info = Column(Text)                         # Admin-Hinweis zur Menge/zum Transport (für Logistiker sichtbar)
    transporter_angeboten = Column(Boolean, default=False)  # Firmen-Transporter steht für dieses Event zur Verfügung
    logistiker_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=True)  # zugewiesener Material-Fahrer
    ankunft_modus = Column(String, default="auto")  # auto|30|45|60|90|eigen|sonderfall (Vorlauf vor Aktionsbeginn)
    ankunft_text  = Column(Text)                     # Freitext für Sonderfall (z. B. "Aufbau am Vortag bis 14 Uhr")
    treffpunkt    = Column(String)                   # Treffpunkt-Text fürs Team (Default "vor dem Haupteingang")
    material_bereit = Column(Boolean, default=False)     # Material im Lager abholbereit
    material_bereit_gesendet = Column(Boolean, default=False)        # "bereit zur Abholung"-Mail verschickt?
    material_abhol_erinnerung_gesendet = Column(Boolean, default=False)  # 3-Tage-Abhol-Erinnerung verschickt?
    material_erinnerung_gesendet = Column(Boolean, default=False)    # 3-Wochen-Bestell-Erinnerung verschickt?
    status = Column(String, default="Gebucht")   # Gebucht → Dienstleister angefragt → Checkliste geschickt/eingegangen → Planung fertig → Briefing gesendet → Abgeschlossen · Abgesagt
    marke = Column(String, default="Kindsalabim")  # Kindsalabim, Knallfrosch
    teamleiter_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=True)
    kunde_id = Column(Integer, ForeignKey("kunden.id"), nullable=True)  # CRM-Verknüpfung (optional)
    kalender_event_id = Column(String, nullable=True)  # Google-Kalender-Event-ID (Sync)
    # Zaubershow innerhalb eines gemischten Events: eigene Uhrzeit + eigener (Z)-Block im
    # Kalender, weil der Hauptauftrag nur als (div.) erscheint (Feuerwehr Bochum, 22.09.2026)
    show_startzeit = Column(String)
    show_endzeit = Column(String)
    show_kalender_event_id = Column(String)
    serien_id = Column(String, nullable=True, index=True)  # mehrtägiges Event: gemeinsamer Token aller Termintage (None = einzelner Tag)
    serie_komplett = Column(Boolean, default=False)  # Serie nur komplett vergeben: alle Tage dieselbe Person (Aykut 24.11.2026); steht auf jedem Termin der Serie
    rechnung_gestellt = Column(Boolean, default=False)  # Bedingung für "Abgeschlossen"
    teamleiter_mail_gesendet = Column(Boolean, default=False)  # Info-Mail an Kunden (1 Woche vorher) versendet?
    bericht_erinnerung_am = Column(String)  # ISO-Datetime der letzten Bericht-Erinnerung an den Teamleiter (None = nie)
    briefing_gesendet_am = Column(String)   # ISO-Datetime des (letzten) Briefing-Versands – schaltet den Portal-Download frei

    @property
    def briefing_verfuegbar(self):
        """Portal-Download erst nach dem Briefing-Versand (vorher wäre die PDF
        unvollständig und sorgt für Rückfragen). Status-Fallback deckt Events ab,
        deren Briefing vor Einführung des Zeitstempels verschickt wurde."""
        return bool(self.briefing_gesendet_am) or self.status in ("Briefing gesendet", "Abgeschlossen")

    @property
    def bestellung_grund_auto(self):
        """Warum automatisch eine Bestellung nötig ist (Text) – oder None.
        Regel mit Aykut 21.11.2026: Material-Mitnahme angehakt ODER eine Material-Aktion gebucht."""
        if self.zaubershow_event:
            return None
        gebucht = [p.strip() for p in (self.produkte or "").split(",") if p.strip()]
        treffer = [p for p in gebucht if p in BESTELL_AKTIONEN]
        if treffer:
            return ", ".join(treffer) + " gebucht"
        if self.material_mitnahme:
            return "Material-Mitnahme angehakt"
        return None

    @property
    def bestellung_noetig(self):
        """Muss für dieses Event Material bestellt werden? Der Hand-Schalter schlägt die Automatik."""
        if self.bestellung_manuell == "ja":
            return True
        if self.bestellung_manuell == "nein":
            return False
        return self.bestellung_grund_auto is not None

    # Eventbericht (vom Teamleiter nach dem Event im Portal ausgefüllt)
    bericht_eingereicht_am = Column(String)
    bericht_anzahl_kinder  = Column(Integer)   # Legacy (Freitext-Zahl); neu: bericht_kinder (Bucket)
    bericht_kinder         = Column(String)    # Multiple-Choice-Bucket, z. B. "20–50" (+ optional angehängter Text)
    bericht_verlauf        = Column(Text)
    bericht_probleme       = Column(Text)
    bericht_kundenfeedback = Column(Text)

    # Kunden-Checkliste
    checklist_token = Column(String, unique=True, nullable=True)
    cl_ansprechpartner_name  = Column(String)
    cl_ansprechpartner_mobil = Column(String)
    cl_rechnung_email = Column(String)  # aus der Kunden-Checkliste: Mailadresse für den Rechnungsversand (NICHT fürs Briefing)
    cl_erechnung      = Column(String)  # aus der Checkliste: „X-Rechnung" und/oder „ZUGFeRD" (choices.erechnung_wert)
    cl_leitweg_id     = Column(String)  # aus der Checkliste: Leitweg-ID (oeffentliche Auftraggeber, X-Rechnung)
    cl_anlieferung_vortag = Column(Boolean, default=False)  # Anlieferung am Vortag möglich?
    cl_anlieferung_von    = Column(String)                   # HH:MM
    cl_anlieferung_bis    = Column(String)
    cl_abholung_folgetag  = Column(Boolean, default=False)   # Abholung am Folgetag/Montag möglich?
    cl_abholung_von       = Column(String)
    cl_abholung_bis       = Column(String)
    cl_aufbau_bedingungen = Column(Text)                     # z. B. "Aufbau muss am Vortag erfolgen"
    cl_rechnung_firma   = Column(String)  # abweichende Firmierung / Rechnungsempfänger (Checkliste, "Für die Rechnung")
    cl_rechnung_strasse = Column(String)
    cl_rechnung_plz_ort = Column(String)
    cl_firma_name            = Column(String)
    cl_strasse               = Column(String)
    # Veranstaltungsort, falls nicht gleich den Firmendaten (veranstaltungsort.py);
    # cl_ort_gleich None = altes Event, dort sind cl_firma_name/cl_strasse/cl_plz_ort der Ort
    cl_ort_gleich            = Column(Boolean)
    cl_ort_name              = Column(String)
    cl_ort_strasse           = Column(String)
    cl_ort_plz_ort           = Column(String)
    cl_plz_ort               = Column(String)
    cl_aufbau_von            = Column(String)
    cl_aufbau_bis            = Column(String)
    cl_abbau_von             = Column(String)
    cl_abbau_bis             = Column(String)
    cl_aufbauort             = Column(String)   # kommagetrennt: Indoor, Outdoor, …
    cl_verpflegung           = Column(String)   # "Ja" / "Nein"
    cl_teamkleidung          = Column(String)   # "Ja" / "Nein"
    cl_parkplatz             = Column(Text)
    cl_weitere_details       = Column(Text)     # Freitext „Weitere Details" (Kunde-Checkliste / Briefing)
    cl_eingereicht_am        = Column(String)
    # Social-Media: Freigabe des Kunden (Checkliste) und Angabe der Teamleitung zum
    # Bericht. Beides optional – fehlt es, fragt die App beim Senden nur nach.
    cl_foto_freigabe         = Column(String)   # "Ja" / "Nein" / None (nicht gefragt)
    bericht_eltern_ok        = Column(String)   # "Ja" / "Nein" / None (keine Kindergesichter o. ä.)
    checkliste_uebersprungen = Column(Boolean, default=False)  # Stammkunde: keine Kunden-Checkliste nötig
    zaubershow_event = Column(Boolean, default=False)  # Reines Zaubershow-Event: Firma/Ort/Aktion optional, kein Checkliste/Briefing/Bericht

    teamleiter = relationship("Dienstleister", foreign_keys=[teamleiter_id])
    logistiker = relationship("Dienstleister", foreign_keys=[logistiker_id])
    kunde = relationship("Kunde", back_populates="events", foreign_keys=[kunde_id])
    anfragen = relationship("Verfuegbarkeitsanfrage", back_populates="event", cascade="all, delete-orphan")
    dateien  = relationship("EventDatei", back_populates="event", cascade="all, delete-orphan")
    bastelvorschlaege = relationship("Bastelvorschlag", cascade="all, delete-orphan")
    externe_teamer = relationship("ExternerTeamer", cascade="all, delete-orphan")
    bestellungen   = relationship("EventBestellung", cascade="all, delete-orphan")


class ExternerTeamer(Base):
    """Einmaliges Team-Mitglied für genau ein Event (z. B. von einer externen Agentur),
    das nicht im Dienstleister-Stamm steht. Erscheint nur in der Team-Liste des Briefings."""
    __tablename__ = "externe_teamer"
    id       = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    name     = Column(String, nullable=False)
    telefon  = Column(String)


class Dienstleister(Base):
    __tablename__ = "dienstleister"

    id = Column(Integer, primary_key=True, index=True)
    vorname = Column(String, nullable=False)
    nachname = Column(String, nullable=False)
    email = Column(String, unique=True, nullable=False)
    telefon = Column(String)
    strasse = Column(String)
    plz = Column(String)
    stadt = Column(String)
    rolle = Column(String, default="Teamer")     # Teamer, Künstler, Beides
    kuenstler_sparte = Column(String)            # kommagetrennt: Kinderschminke, Ballonkünstler, Showact, Walkact, Sonstiges (None = reiner Teamer)
    erfahrungspunkte = Column(Integer, default=0)  # LEGACY (seit 08/2026 ohne Funktion, Daten bleiben erhalten)
    qualitaet = Column(Integer)                   # LEGACY 1–5 ⭐ (ersetzt durch lieferantenbewertung, Migration ×2)
    lieferantenbewertung = Column(Integer)        # Interne Lieferantenbewertung 1–10 (None = noch nicht bewertet)
    mobilitaet = Column(String, default="Auto")  # Auto, ÖPNV, Beides
    kleidergroesse = Column(String)
    geburtsdatum = Column(Date)                  # freiwillige Angabe (Portal/Admin)
    geburtstag_erinnert_am = Column(Date)        # letzte Geburtstags-Glocke (verhindert Doppelmeldung)
    aktiv = Column(Boolean, default=True)
    logistiker = Column(Boolean, default=False)  # Kann Material transportieren
    fuehrerschein = Column(Boolean, default=False)
    teamshirt_kindsalabim = Column(Boolean, default=False)  # hat ein Kindsalabim-Team-Shirt
    teamshirt_knallfrosch = Column(Boolean, default=False)  # hat ein Knallfrosch-Team-Shirt
    password_hash = Column(String)               # für Portal-Login (Legacy)
    magic_token = Column(String)                 # Magic-Link-Token
    magic_token_expires = Column(String)         # ISO-Datetime
    onboarding_abgeschlossen = Column(Boolean, default=False)

    # Erweiterte Felder (aus Jira-Import)
    gebiet           = Column(String)            # Ruhrgebiet, Rheinland, …
    verfuegbarkeit   = Column(String)            # Flexibel, Nur Wochenende, …
    vertragstyp      = Column(String)            # Freelancer, Selbstständig
    stundensatz_teamer   = Column(Float)
    stundensatz_kuenstler = Column(Float)
    dsgvo_unterzeichnet  = Column(Boolean, default=False)
    website          = Column(String)
    notizen          = Column(Text)

    # Portal-Selbstauskunft (Onboarding/Profil)
    dsgvo_name           = Column(String)   # eingetippter Name bei der Online-Einwilligung
    dsgvo_knallfrosch_am = Column(String)   # ISO-Datetime der Einwilligung (Malca & Akmanoglu GbR)
    dsgvo_kindsalabim_am = Column(String)   # ISO-Datetime der Einwilligung (Aykut Malca | Kindsalabim)
    dsgvo_ip             = Column(String)   # IP bei der Online-Einwilligung (Nachweis)
    lager_transport_bereit = Column(Boolean, default=False)  # würde Material vom Lager (Essen-Rüttenscheid) mitnehmen
    kastenwagen_ok         = Column(Boolean, default=False)  # traut sich zu, einen Kastenwagen zu fahren

    # Scheinselbstständigkeits-Vorsorge (Selbstauskunft + AGB + Anwalts-Scoring)
    agb_akzeptiert_am    = Column(String)   # ISO-Datetime der Online-AGB-Bestätigung (beide Firmen)
    agb_ip               = Column(String)   # IP bei der AGB-Bestätigung (Nachweis)
    weitere_auftraggeber = Column(Boolean, default=False)  # Selbstauskunft: arbeitet auch für andere Auftraggeber
    betriebshaftpflicht  = Column(Boolean, default=False)  # Selbstauskunft: eigene Betriebshaftpflicht vorhanden
    scoring_json         = Column(Text)     # Anwalts-Scoring V7: {"kriterium_key": 0-3, ...}
    scoring_datum        = Column(String)   # ISO-Datum der letzten Scoring-Bewertung
    scoring_erinnert_am  = Column(Date)     # letzte Jahres-Erinnerung zur Scoring-Aktualisierung
    gewerbeschein_r2_key         = Column(String)   # hochgeladener Gewerbeschein (R2)
    gewerbeschein_filename       = Column(String)
    gewerbeschein_hochgeladen_am = Column(String)   # ISO-Datetime
    gewerbeschein_vorliegt       = Column(Boolean, default=False)  # Admin: liegt (auf Papier) vor
    gewerbeschein_erinnert_am    = Column(Date)     # letzte 7-Tage-Erinnerung (Start = Einladung)

    anfragen = relationship("Verfuegbarkeitsanfrage", back_populates="dienstleister")
    sperrzeiten = relationship("DienstleisterSperrzeit", back_populates="dienstleister", cascade="all, delete-orphan")

    @property
    def gewerbeschein_ok(self):
        return bool(self.gewerbeschein_vorliegt or self.gewerbeschein_r2_key)

    @property
    def dsgvo_ok(self):
        return bool(self.dsgvo_unterzeichnet
                    or (self.dsgvo_knallfrosch_am and self.dsgvo_kindsalabim_am))

    @property
    def unterlagen_ok(self):
        """Alles da, um Jobs anzunehmen? (Zusage-Sperre im Portal)"""
        return self.gewerbeschein_ok and self.dsgvo_ok

    @property
    def alter(self):
        """Alter in Jahren (None, wenn kein Geburtsdatum hinterlegt ist)."""
        if not self.geburtsdatum:
            return None
        heute = date.today()
        return (heute.year - self.geburtsdatum.year
                - ((heute.month, heute.day) < (self.geburtsdatum.month, self.geburtsdatum.day)))


class Reservierung(Base):
    """Unverbindlicher Termin-Hold vor der Buchung (eigener Bereich, getrennt von Events).
    Wird per Klick zur Buchung (Event) umgewandelt oder freigegeben."""
    __tablename__ = "reservierungen"

    id                = Column(Integer, primary_key=True, index=True)
    datum             = Column(Date, nullable=False)     # angefragter Termin
    startzeit         = Column(String)                   # HH:MM (für zeitgebundenen Kalendereintrag)
    endzeit           = Column(String)                   # HH:MM (optional; sonst Start + 1 h)
    art               = Column(String, default="Div.")   # Z | B | ZB | Div. (Kalender-Präfix)
    anlass            = Column(String)
    veranstaltungsort = Column(String)
    kunde_firma       = Column(String, nullable=False)
    kunde_kontakt     = Column(String)
    kunde_telefon     = Column(String)
    kunde_email       = Column(String)
    marke             = Column(String, default="Kindsalabim")
    frist             = Column(Date)                      # bis wann der Kunde sich melden muss
    notiz             = Column(Text)
    kalender_event_id = Column(String)                    # anthrazitfarbener Block im Google-Kalender
    kalender_abgelaufen_markiert = Column(Boolean, default=False)  # Kalender-Block nach Fristablauf auf Flamingo umgefärbt (Cron-Idempotenz)
    serien_id         = Column(String)                    # verknüpft mehrtägige Reservierungen (wie Event.serien_id)
    erstellt_am       = Column(String)

    # Bastelset-Vorschläge schon vor der Buchung (fürs Angebot) – wandern beim
    # Umwandeln in eine Buchung mit ans neue Event.
    bastelvorschlaege = relationship(
        "Bastelvorschlag", foreign_keys="Bastelvorschlag.reservierung_id", viewonly=True)


class Vorabcheck(Base):
    """Stufe VOR dem Angebot: „Finden wir überhaupt jemanden?"

    Bei knappen Sparten (Ballon), kurzfristigen Terminen oder gefragten Wochenenden
    fragt Aykut erst unverbindlich bei Künstlern/Teamern an und schickt dem Kunden
    erst danach ein Angebot. Bis dahin gibt es bewusst weder Reservierung noch
    Kalender-Block – der Kunde weiß ja noch nichts. Sagt jemand zu, wird daraus per
    Klick die Reservierung (Angebot raus); sagt niemand zu, bekommt der Kunde eine
    Absage. Ausnahmefall, kein Pflichtschritt (mit Aykut abgestimmt, 26.09.2026)."""
    __tablename__ = "vorabchecks"

    id                = Column(Integer, primary_key=True, index=True)
    datum             = Column(Date, nullable=False)
    startzeit         = Column(String)
    endzeit           = Column(String)
    veranstaltungsort = Column(String)
    aktion            = Column(String)      # z. B. „Ballonmodellage, Kinderschminken"
    kunde_firma       = Column(String)      # optional – oft nur ein Name
    budget            = Column(Float)       # Künstler-Budget für die Anfrage-Mail
    marke             = Column(String, default="Kindsalabim")
    frist             = Column(Date)        # bis wann der Dienstleister uns den Tag freihält
    notiz             = Column(Text)
    status            = Column(String, default="offen")   # offen | uebernommen | abgesagt
    reservierung_id   = Column(Integer, ForeignKey("reservierungen.id"), nullable=True)
    event_id          = Column(Integer, ForeignKey("events.id"), nullable=True)
    erinnert_am       = Column(Date)        # Glocke „wartet auf Bescheid" (einmal pro Tag)
    erstellt_am       = Column(String)

    anfragen = relationship("Vorabanfrage", back_populates="check",
                            cascade="all, delete-orphan")


class Vorabanfrage(Base):
    """Unverbindliche Anfrage an einen Dienstleister zu einem Vorabcheck.

    Bewusst NICHT die normale Verfuegbarkeitsanfrage: die hängt an einem Event und
    bringt Fristenlauf, Warteliste, Bestellung und Honorar mit – alles Dinge, die es
    vor dem Angebot noch nicht geben darf. Antwort per Klick in der Mail (Token),
    ohne Portal-Login."""
    __tablename__ = "vorabanfragen"
    __table_args__ = (UniqueConstraint("vorabcheck_id", "dienstleister_id",
                                       name="ux_vorab_check_dl"),)

    id               = Column(Integer, primary_key=True, index=True)
    vorabcheck_id    = Column(Integer, ForeignKey("vorabchecks.id"), nullable=False)
    dienstleister_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=False)
    rolle            = Column(String, default="Künstler")    # Künstler | Teamer
    status           = Column(String, default="Ausstehend")  # Ausstehend | Ja | Nein
    token            = Column(String, unique=True, index=True)
    erstellt_am      = Column(String)
    beantwortet_am   = Column(String)
    info_gesendet_am = Column(String)   # Entwarnung/Buchungs-Info schon raus?

    check         = relationship("Vorabcheck", back_populates="anfragen")
    dienstleister = relationship("Dienstleister")


class DienstleisterSperrzeit(Base):
    __tablename__ = "dienstleister_sperrzeiten"

    id               = Column(Integer, primary_key=True, index=True)
    dienstleister_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=False)
    von_datum        = Column(Date, nullable=False)
    bis_datum        = Column(Date, nullable=False)
    grund            = Column(String)   # z. B. "Urlaub", "Prüfungsphase", "Privat"

    dienstleister = relationship("Dienstleister", back_populates="sperrzeiten")


class Verfuegbarkeitsanfrage(Base):
    __tablename__ = "verfuegbarkeitsanfragen"
    # Pro Event höchstens eine Anfrage je Dienstleister (verhindert Doppel-Anfragen
    # durch Doppelklick/Race). (Review M4)
    __table_args__ = (UniqueConstraint("event_id", "dienstleister_id",
                                       name="ux_anfrage_event_dl"),)

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    dienstleister_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=False)
    rolle_anfrage = Column(String, default="Teamer")   # Teamer oder Künstler
    # Für welche gebuchte Aktion ein Künstler angefragt ist (z. B. "Kinderschminken") –
    # kommt aus dem Anfrage-Link unter der Aktions-Überschrift (Aykut 24.11.2026).
    # None = alt/unbekannt → Zuordnung über das Profil (choices.kuenstler_gruppen).
    aktion = Column(String)
    # Gemeinsamer Schlüssel der Tage einer Serien-Anfrage „nur komplett“: Zu-/Absage gilt
    # für alle Anfragen mit derselben Gruppe (routes/portal.py). None = Tage einzeln.
    komplett_gruppe = Column(String, index=True)
    status = Column(String, default="Ausstehend")      # Ausstehend, Ja, Nein
    notiz = Column(Text)
    erstellt_am = Column(String)
    frist_datum = Column(Date)          # echtes Datum – wann die Anfrage abläuft
    frist_verlaengert = Column(Boolean, default=False)
    erinnerung_gesendet = Column(Boolean, default=False)
    einsatz_erinnerung_gesendet = Column(Boolean, default=False)  # Einsatz-Erinnerung 2 Tage vorher
    als_logistiker = Column(Boolean, default=False)  # auch als Logistiker (Materialtransport) angefragt
    logistik_transport = Column(String)  # Antwort des Logistikers: eigenes_auto | transporter | ohne (None = offen)
    budget = Column(Float)  # Künstler-Budget (pauschal, netto, inkl. Fahrtkosten) – None = keine Angabe
    # Eigene Aktionszeit innerhalb des Events: Die Veranstaltung läuft z. B. 12–18 Uhr,
    # die Zaubershow aber nur 15–16 Uhr. Leer = die Zeiten des Events gelten (Aykut 29.09.2026).
    einsatz_von = Column(String)
    einsatz_bis = Column(String)
    bestellung_am = Column(String)      # ISO-Datetime der Auto-Bestellung bei Zusage (None = keine)
    bestellung_r2_key = Column(String)  # archivierte Bestellungs-PDF im R2 (Nachweis)
    # Warteliste: verspätete Zusage, während die Stelle noch fristgerecht bei jemand
    # anderem läuft. Wird ein Platz frei (Absage/Fristablauf), rückt der Älteste
    # automatisch nach und bekommt die Anfrage erneut.
    warteliste_seit = Column(String)    # ISO-Datetime (None = nicht auf der Warteliste)
    # Windhundprinzip von Hand (Aykut 09.12.2026): Eine Anfrage-Runde mit gemeinsamer Gruppe
    # darf je Termin höchstens windhund_plaetze Zusagen bekommen (z. B. 3 Schminkerinnen
    # angefragt, 2 gebraucht) – unabhängig von der Gesamtzahl Künstler am Event.
    windhund_gruppe = Column(String, index=True)
    windhund_plaetze = Column(Integer)

    event = relationship("Event", back_populates="anfragen")
    dienstleister = relationship("Dienstleister", back_populates="anfragen")


class EventBestellung(Base):
    """Material-Bestellung zu einem Event (Bezeichnung + Betrag). Die Summe wird beim
    Eintragen der Rechnung in der Buchhaltung als Materialkosten-Vorschlag angeboten –
    erspart das Zusammensuchen der Bestell-Mails."""
    __tablename__ = "event_bestellungen"

    id          = Column(Integer, primary_key=True, index=True)
    event_id    = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    bezeichnung = Column(String, nullable=False)
    betrag      = Column(Float, default=0.0)
    erstellt_am = Column(String)


class EventHonorar(Base):
    """Honorar eines Dienstleisters für einen Einsatz – der Gegenpart zu
    EventBestellung (Material) auf der Fremdleistungs-Seite.

    Entsteht automatisch bei der Zusage mit einer Schätzung (`geschaetzt`) und
    bleibt ein offener Posten, bis die Rechnung des Dienstleisters eintrifft
    (`tatsaechlich` + `eingegangen_am`). Die Summe je Event füllt die
    Fremdleistungen der Kundenrechnung – auch rückwirkend, denn die Rechnungen
    der Dienstleister kommen meist erst nach der Kundenrechnung.

    Bewusst OHNE Erinnerungs-Mechanik: Glocke, Mahn-Mail und Ausstehend-Liste
    gab es bis 13.09.2026 und brachten laut Aykut „viel Ballast für sehr wenig
    Nutzen" – die Rechnung zu stellen ist Sache des Dienstleisters. Die Spalte
    `erinnert_am` bleibt in der Datenbank liegen, wird aber nicht mehr genutzt.
    """
    __tablename__ = "event_honorare"
    __table_args__ = (UniqueConstraint("event_id", "dienstleister_id",
                                       name="uq_honorar_event_dl"),)

    id               = Column(Integer, primary_key=True, index=True)
    event_id         = Column(Integer, ForeignKey("events.id"), nullable=False, index=True)
    dienstleister_id = Column(Integer, ForeignKey("dienstleister.id"), nullable=False, index=True)
    geschaetzt       = Column(Float)          # None = kein Stundensatz/Budget hinterlegt
    tatsaechlich     = Column(Float)          # None = Rechnung steht noch aus
    eingegangen_am   = Column(Date)           # Datum der eingegangenen Rechnung
    erstellt_am      = Column(String)

    event         = relationship("Event")
    dienstleister = relationship("Dienstleister")

    @property
    def offen(self) -> bool:
        return self.tatsaechlich is None

    @property
    def betrag(self) -> float:
        """Was in die Fremdleistungen einfließt: Ist-Wert, sonst die Schätzung."""
        return (self.tatsaechlich if self.tatsaechlich is not None
                else (self.geschaetzt or 0.0))


class EventDatei(Base):
    __tablename__ = "event_dateien"

    id          = Column(Integer, primary_key=True, index=True)
    event_id    = Column(Integer, ForeignKey("events.id"), nullable=False)
    r2_key      = Column(String, nullable=False)   # Pfad im R2-Bucket
    filename    = Column(String, nullable=False)   # Originaldateiname
    typ         = Column(String, nullable=False)   # "planung" oder "bericht_foto"
    uploaded_at = Column(String, nullable=False)   # ISO-Datetime
    social_gesendet_am = Column(String)            # an die Social-Media-App übergeben (Quick-Post)
    # Rückmeldung der Social-App (Vertrag 1.3a): freigegeben / veroeffentlicht / verworfen
    social_status      = Column(String)
    social_status_am   = Column(String)            # ISO-Datetime der letzten Meldung
    social_link        = Column(String)            # Link zum veröffentlichten Beitrag
    social_plattform   = Column(String)

    event = relationship("Event", back_populates="dateien")


class TicketKategorie(Base):
    __tablename__ = "ticket_kategorien"
    id    = Column(Integer, primary_key=True, index=True)
    name  = Column(String, nullable=False)
    farbe = Column(String, default="#1D4E89")


class Sprint(Base):
    __tablename__ = "sprints"
    id          = Column(Integer, primary_key=True, index=True)
    name        = Column(String, nullable=False)
    start_datum = Column(Date)
    end_datum   = Column(Date)
    status      = Column(String, default="geplant")   # geplant | aktiv | abgeschlossen
    erstellt_am = Column(String)


class Ticket(Base):
    __tablename__ = "tickets"
    id              = Column(Integer, primary_key=True, index=True)
    titel           = Column(String, nullable=False)
    beschreibung    = Column(Text, default="")
    kategorie_id    = Column(Integer, ForeignKey("ticket_kategorien.id"), nullable=True)
    wichtigkeit     = Column(String, default="mittel")  # niedrig | mittel | hoch | kritisch
    aufwand         = Column(String)                     # S | M | L | XL
    status          = Column(String, default="todo")     # todo | doing | done
    sprint_id       = Column(Integer, ForeignKey("sprints.id"), nullable=True)  # None = Backlog
    admin_id        = Column(Integer, ForeignKey("admins.id"), nullable=True)
    faellig         = Column(Date, nullable=True)
    reihenfolge     = Column(Integer, default=0)
    extern_key      = Column(String)   # z.B. Jira-Vorgangsschlüssel – verhindert Doppel-Import
    erstellt_am     = Column(String)
    aktualisiert_am = Column(String)

    kategorie = relationship("TicketKategorie")
    sprint    = relationship("Sprint")
    admin     = relationship("Admin")
    subtasks  = relationship("TicketSubtask", back_populates="ticket",
                             cascade="all, delete-orphan", order_by="TicketSubtask.reihenfolge")
    kommentare = relationship("TicketKommentar", back_populates="ticket",
                             cascade="all, delete-orphan", order_by="TicketKommentar.erstellt_am")


class TicketSubtask(Base):
    __tablename__ = "ticket_subtasks"
    id          = Column(Integer, primary_key=True, index=True)
    ticket_id   = Column(Integer, ForeignKey("tickets.id"), nullable=False)
    text        = Column(String, nullable=False)
    erledigt    = Column(Boolean, default=False)
    reihenfolge = Column(Integer, default=0)
    ticket = relationship("Ticket", back_populates="subtasks")


class TicketKommentar(Base):
    __tablename__ = "ticket_kommentare"
    id          = Column(Integer, primary_key=True, index=True)
    ticket_id   = Column(Integer, ForeignKey("tickets.id"), nullable=False)
    text        = Column(Text, nullable=False)
    autor       = Column(String)
    erstellt_am = Column(String)
    ticket = relationship("Ticket", back_populates="kommentare")


class Admin(Base):
    __tablename__ = "admins"

    id                  = Column(Integer, primary_key=True, index=True)
    email               = Column(String, unique=True, nullable=False)
    name                = Column(String)
    password_hash       = Column(String, nullable=False)
    reset_token         = Column(String)
    reset_token_expires = Column(String)   # ISO-Datetime
    aktiv               = Column(Boolean, default=True)
    erstellt_am         = Column(String)
    notifications_gesehen_bis = Column(String)  # ISO-Datetime: bis hierhin Benachrichtigungen gesehen (None = nie)
    # Persönliche Marken-Ansicht: "beide" | "Kindsalabim" | "Knallfrosch".
    # Wirkt auf Dashboard, Reservierungen, Buchhaltung, Glocke UND den Mailversand –
    # jeder Admin stellt sie für sich selbst ein (keine Rechtevergabe, nur Ansicht).
    marken_filter       = Column(String, default="beide")
    # Rolle: "inhaber" = Vollzugriff · "buero" = Disposition ohne Geld & Verwaltung
    # (keine Buchhaltung, keine Stundensätze, kein Löschen, keine Zugangsverwaltung)
    rolle               = Column(String, default="inhaber")
    # Steigt beim Passwort-Zurücksetzen → alle vorher ausgestellten Logins ungültig
    sitzung_version     = Column(Integer, default=0)


class Benachrichtigung(Base):
    """Aktivitäts-Feed für Admins (Glocke). Ereignisse wie DL-Zusage/-Absage,
    Urlaub/Sperrzeit, Checkliste zurück, Eventbericht eingereicht."""
    __tablename__ = "benachrichtigungen"

    id          = Column(Integer, primary_key=True, index=True)
    typ         = Column(String, nullable=False)   # dl_zusage|dl_absage|dl_urlaub|checkliste|bericht
    titel       = Column(String, nullable=False)
    text        = Column(Text)
    link        = Column(String)                    # interner Pfad zum Deep-Link, z. B. /admin/events/12
    erstellt_am = Column(String, nullable=False, index=True)  # ISO-Datetime (sortierbar)
    marke       = Column(String)   # Kindsalabim | Knallfrosch | None = markenneutral (immer sichtbar)


class AppEinstellung(Base):
    """Schlüssel/Wert-Einstellungen der App (z. B. E-Mail-Benachrichtigungs-Schalter)."""
    __tablename__ = "app_einstellungen"

    key   = Column(String, primary_key=True)
    value = Column(String)


class Wissensartikel(Base):
    __tablename__ = "wissensartikel"

    id              = Column(Integer, primary_key=True, index=True)
    titel           = Column(String, nullable=False)
    inhalt          = Column(Text, default="")        # Markdown
    kategorie       = Column(String, default="Allgemein")
    sichtbarkeit    = Column(String, default="beide")  # admin | dienstleister | beide
    veroeffentlicht = Column(Boolean, default=True)
    sortierung      = Column(Integer, default=0)
    parent_id       = Column(Integer, ForeignKey("wissensartikel.id"), nullable=True)
    cover_bild      = Column(String)                   # Pfad zum Karten-Bild (static/img/wissen/...)
    # Gebuchte Aktion (z. B. „Lebkuchenherzen“), zu der dieser Artikel die Anleitung ist –
    # dann steht er im Briefing und im Portal beim Job (Aykut 03.12.2026).
    aktion          = Column(String)
    erstellt_am     = Column(String)                   # ISO-Datetime
    aktualisiert_am = Column(String)                   # ISO-Datetime

    kinder = relationship("Wissensartikel",
                          backref=backref("parent", remote_side=[id]),
                          cascade="all, delete-orphan")
    dateien = relationship("WissenDatei", back_populates="artikel",
                           cascade="all, delete-orphan", order_by="WissenDatei.id")


class WissenDatei(Base):
    """PDF an einem Wissensartikel (Aykut 17.12.2026). Liegt im R2 wie die Event-Dateien,
    nicht im Artikeltext; sichtbar wie der Artikel selbst."""
    __tablename__ = "wissen_dateien"

    id          = Column(Integer, primary_key=True, index=True)
    artikel_id  = Column(Integer, ForeignKey("wissensartikel.id"), nullable=False, index=True)
    r2_key      = Column(String, nullable=False)
    filename    = Column(String, nullable=False)
    groesse     = Column(Integer)                  # Bytes
    uploaded_at = Column(String, nullable=False)

    artikel = relationship("Wissensartikel", back_populates="dateien")


class Rechnung(Base):
    __tablename__ = "rechnungen"

    id             = Column(Integer, primary_key=True, index=True)
    datum          = Column(Date, nullable=False)
    kunde          = Column(String)
    marke          = Column(String, default="Kindsalabim")  # steuert die Sichtbarkeit je Admin
    rgnr           = Column(String)       # Rechnungsnummer, z. B. RE-2026-001
    brutto         = Column(Float, default=0.0)
    bezahlt          = Column(Boolean, default=False)
    # Letzte Überfällig-Meldung (ISO-Datum) – wiederholt sich alle 7 Tage, bis bezahlt.
    ueberfaellig_erinnert_am = Column(String)
    steuer_erledigt  = Column(Boolean, default=False)
    # „Fremdleistungen" statt „Personalkosten": Die Dienstleister sind selbstständig –
    # Personalkosten ist die Kategorie für Angestellte (Scheinselbstständigkeits-Vorsorge).
    fremdleistungen  = Column(Float, default=0.0)
    materialkosten   = Column(Float, default=0.0)
    # Verknüpfung zum Event (über „Aus Event übernehmen") – Grundlage der
    # Fremdleistungs-Aufschlüsselung je Dienstleister.
    event_id         = Column(Integer, ForeignKey("events.id"), index=True)
    # Mehrtägiges Event (Serie): die Rechnung gilt für alle Termintage – außer hier
    # steht True (Tag einzeln abgerechnet) oder ein anderer Tag hat eine eigene Rechnung.
    nur_tag          = Column(Boolean, default=False)
    notiz            = Column(Text)


# ── CRM ──────────────────────────────────────────────────────────────────────

# Pipeline-Stufen (verschlankt): lead → kontakt → bedarf → angebot → gebucht → verloren
KUNDE_STATUS = ["lead", "kontakt", "bedarf", "angebot", "gebucht", "verloren"]

kunde_tag_zuordnung = Table(
    "kunde_tag_zuordnung", Base.metadata,
    Column("kunde_id", Integer, ForeignKey("kunden.id"), primary_key=True),
    Column("tag_id",   Integer, ForeignKey("kunde_tags.id"), primary_key=True),
)


class KundeTag(Base):
    __tablename__ = "kunde_tags"
    id    = Column(Integer, primary_key=True, index=True)
    name  = Column(String, unique=True, nullable=False)
    farbe = Column(String, default="#1D4E89")


class Kunde(Base):
    __tablename__ = "kunden"

    id            = Column(Integer, primary_key=True, index=True)
    firma         = Column(String, nullable=False)   # einziges Pflichtfeld
    ansprechpartner = Column(String)
    telefon       = Column(String)
    email         = Column(String)
    rechnung_email = Column(String)  # separate Rechnungs-Mailadresse (Erinnerung nach dem Event nutzt sie)
    erechnung      = Column(String)  # gewünschtes E-Rechnungsformat: „X-Rechnung" und/oder „ZUGFeRD"
    leitweg_id     = Column(String)  # Leitweg-ID oeffentlicher Auftraggeber (Pflicht fuer deren X-Rechnung)
    strasse       = Column(String)
    plz           = Column(String)
    ort           = Column(String)
    website       = Column(String)
    branche       = Column(String)
    weitere_ansprechpartner = Column(Text)  # JSON [{"name","telefon","email"}] – zusätzliche Kontakte (z. B. Planung)
    marke         = Column(String, default="Kindsalabim")

    # Vertrieb / Pipeline (Kanban folgt in Stufe 3)
    pipeline_status      = Column(String, default="lead")
    pipeline_reihenfolge = Column(Integer, default=0)
    # Kaltakquise (04.10.2026): recherchierte Kontakte liegen im selben CRM, sind aber
    # getrennt sichtbar. Ohne Quelle kein Eintrag – geraten wird nichts.
    herkunft             = Column(String, default="bestand")   # bestand | akquise
    akquise_art          = Column(String)   # Veranstalter | Aussteller | Firma
    quelle               = Column(Text)     # Link, aus dem der Kontakt stammt
    anlass               = Column(String)   # z. B. „Familientag Gelsenkirchen"
    ansprachemonat       = Column(Integer)  # 1-12: wann ist der Planungszeitpunkt?
    # Schul-Kampagne (27.10.2026): Ende des Satzes „Ich war zuletzt …“, z. B. „am 23.10.2026
    # mit unseren Zaubershows bei Ihnen in der OGS“. Leer = die Schule kennt uns noch nicht.
    zuletzt_bei_uns      = Column(String)
    kontaktweg           = Column(String)   # Mail | Formular | Telefon
    quelle_beleg         = Column(String)   # geprüft | snippet | unbestätigt
    # person = persönliche Adresse einer zuständigen Person, funktion = info@/event@.
    # Entscheidet die Anrede: „Guten Tag Herr Schmidt" an info@firma.de wirkt falsch,
    # weil dort zwanzig Schmidts arbeiten (Aykut 07.10.2026).
    mail_art             = Column(String)
    recherche_id         = Column(Integer)  # aus welchem Rechercheauftrag stammt der Kontakt

    # Profil-Wissen (alles optional – „Kundengedächtnis")
    # Social-Media-Freigabe gilt dauerhaft für diesen Kunden – Stammkunden füllen
    # keine Checkliste mehr aus, und ein „Nein" (Vorfall: Beratungskonzern) darf
    # nicht mit der Checkliste verloren gehen.
    foto_freigabe         = Column(String)   # "Ja" / "Nein" / None (nie gefragt)
    notizen               = Column(Text)   # allgemeine interne Notizen
    kommunikationsstil    = Column(Text)
    besonderheiten        = Column(Text)
    bevorzugte_eventarten = Column(String)
    typische_budgets      = Column(String)

    erstellt_am     = Column(String)
    aktualisiert_am = Column(String)

    events = relationship("Event", back_populates="kunde", foreign_keys="Event.kunde_id")
    tags   = relationship("KundeTag", secondary=kunde_tag_zuordnung, backref="kunden")
    aktivitaeten = relationship("KundeAktivitaet", back_populates="kunde",
                                cascade="all, delete-orphan",
                                order_by="KundeAktivitaet.datum.desc(), KundeAktivitaet.id.desc()")
    wiedervorlagen = relationship("KundeWiedervorlage", back_populates="kunde",
                                  cascade="all, delete-orphan",
                                  order_by="KundeWiedervorlage.faellig")


# ── Baker-Ross-Recherche (Bastelset-Katalog + KI-Kuratierung) ────────────────

class BastelProdukt(Base):
    """Lokaler Spiegel eines Baker-Ross-Bastelsets (aus der offiziellen Sitemap).
    Preis wird erst bei Bedarf (für kuratierte Treffer) von der Produktseite nachgeladen.
    Robots-konform: Quelle ist die freigegebene Sitemap, kein KI-Live-Scraping."""
    __tablename__ = "bastel_produkte"

    id              = Column(Integer, primary_key=True, index=True)
    url             = Column(String, unique=True, nullable=False)  # Produktseite
    name            = Column(String, nullable=False)
    beschreibung    = Column(Text)                 # aus image:caption der Sitemap
    bild_url        = Column(String)               # Haupt-Produktbild
    preis           = Column(Float)                # BR-Preis € (pro Packung), None = noch nicht geholt
    stueckzahl      = Column(Integer)              # Inhalt pro Packung (pack_size), None = unbekannt
    preis_stand     = Column(String)               # ISO-Datum des letzten Preis-Abrufs
    kategorie       = Column(String)
    lastmod         = Column(String)               # aus Sitemap
    aktiv           = Column(Boolean, default=True)
    erstellt_am     = Column(String)
    aktualisiert_am = Column(String)


class Bastelvorschlag(Base):
    """Kuratierter Bastelset-Vorschlag (Snapshot), angedockt an ein Event ODER eine
    Reservierung – Recherche passiert oft schon vor der Buchung fürs Angebot.
    Beim Umwandeln der Reservierung wandern die Vorschläge ans neue Event."""
    __tablename__ = "bastel_vorschlaege"

    id          = Column(Integer, primary_key=True, index=True)
    event_id    = Column(Integer, ForeignKey("events.id"), nullable=True)
    reservierung_id = Column(Integer, ForeignKey("reservierungen.id"), nullable=True)
    name        = Column(String, nullable=False)
    url         = Column(String)
    bild_url    = Column(String)
    br_preis    = Column(Float)        # BR-Preis pro Packung
    stueckzahl  = Column(Integer)      # Inhalt pro Packung
    kundenpreis = Column(Float)        # Kundenpreis pro Stück = (br_preis/stueckzahl) × Faktor
    begruendung = Column(Text)
    erstellt_am = Column(String)


class GeloeschtesObjekt(Base):
    """Papierkorb / Notfall-Sicherung: JSON-Snapshot eines gelöschten Datensatzes.
    Wird beim Löschen von Event/Dienstleister/Kunde angelegt, BEVOR hart gelöscht wird –
    so geht bei einem Fehlklick nichts unwiederbringlich verloren."""
    __tablename__ = "geloeschte_objekte"

    id            = Column(Integer, primary_key=True, index=True)
    typ           = Column(String, nullable=False)   # event | dienstleister | kunde
    objekt_id     = Column(Integer)                  # ursprüngliche ID
    bezeichnung   = Column(String)                   # lesbares Label für die Liste
    daten_json    = Column(Text, nullable=False)     # vollständiger Snapshot inkl. Verknüpfungen
    geloescht_am  = Column(String)                   # ISO-Datetime
    geloescht_von = Column(String)                   # Admin-E-Mail


class VertriebSperre(Base):
    """Wer nicht (mehr) angesprochen werden darf. Vier Ebenen, weil eine reine
    E-Mail-Sperre zu kurz greift: Dieselbe Firma meldet sich später über eine andere
    Adresse, und eine Unterlassungsverpflichtung gilt meist für das Unternehmen.
    Einträge laufen nur ab, wenn `gilt_bis` gesetzt ist (Kundenschutz aus einem
    Agenturvertrag, Aykut 27.10.2026). Geprüft wird technisch vor jedem Versand, nie von der KI."""
    __tablename__ = "vertrieb_sperren"

    id          = Column(Integer, primary_key=True, index=True)
    ebene       = Column(String, nullable=False)   # adresse | domain | unternehmen | person
    wert        = Column(String, nullable=False)   # normalisiert (klein, ohne Rechtsform)
    anzeige     = Column(String)                   # wie eingegeben
    grund       = Column(String)                   # widerspruch | abmahnung | unterlassung | kundenschutz | eigene
    notiz       = Column(Text)
    erstellt_am = Column(String)
    gilt_bis    = Column(Date)                     # letzter Tag der Sperre (deutsches Datum); leer = unbefristet
    ablauf_erinnert_am = Column(Date)              # Glocke „endet bald“ schon gezeigt (einmal je Datum)


class Rechercheauftrag(Base):
    """Ein Auftrag an die Recherche („Finde Firmen wie …"). Die Suche läuft über das
    Websuche-Werkzeug der Claude-API, es braucht also keinen eigenen Dienst. Ergebnisse
    landen direkt als Akquise-Kontakte – ohne Quelle kein Eintrag (Aykut 05.10.2026)."""
    __tablename__ = "rechercheauftraege"

    id            = Column(Integer, primary_key=True, index=True)
    auftrag       = Column(Text, nullable=False)
    status        = Column(String, default="offen")   # offen | laeuft | fertig | fehler
    anzahl        = Column(Integer, default=0)        # übernommene Kontakte
    verworfen     = Column(Integer, default=0)        # ohne Quelle, gesperrt oder doppelt
    modell        = Column(String)
    suchen        = Column(Integer, default=0)        # Anzahl Websuchen
    kosten_cent   = Column(Float)                     # geschätzte Modellkosten
    meldung       = Column(Text)                      # Fehler oder Hinweis
    automatisch   = Column(Boolean, default=False)    # vom Nachschub-Lauf gestartet
    erstellt_am   = Column(String)
    fertig_am     = Column(String)


class RechercheListenFirma(Base):
    """Eine Firma aus einer hochgeladenen Liste. Die App recherchiert sie in Paketen zu
    fünf, höchstens drei Pakete pro Woche (Aykut 14.10.2026, recherche.liste_tick)."""
    __tablename__ = "recherche_liste"

    id            = Column(Integer, primary_key=True, index=True)
    position      = Column(Integer)                   # Reihenfolge der Datei
    name          = Column(String, nullable=False)
    ort           = Column(String)
    status        = Column(String, default="offen")   # offen | im_lauf | erledigt | uebersprungen | fehlgeschlagen
    auftrag_id    = Column(Integer)                   # Rechercheauftrag des Pakets
    versuche      = Column(Integer, default=0)
    notiz         = Column(String)
    erstellt_am   = Column(String)


class VertriebKontaktLog(Base):
    """Protokoll jeder Ansprache: Wer, wann, auf welchem Weg, mit welcher Quelle.
    Im Streitfall der Nachweis, woher die Adresse stammt und was verschickt wurde."""
    __tablename__ = "vertrieb_kontakt_log"

    id          = Column(Integer, primary_key=True, index=True)
    kunde_id    = Column(Integer, ForeignKey("kunden.id"))
    empfaenger  = Column(String)
    weg         = Column(String)        # mail | telefon | brief | formular
    betreff     = Column(String)
    quelle      = Column(Text)          # Herkunft der Adresse zum Zeitpunkt der Ansprache
    erstellt_am = Column(String)


class KundeAktivitaet(Base):
    __tablename__ = "kunde_aktivitaeten"
    id          = Column(Integer, primary_key=True, index=True)
    kunde_id    = Column(Integer, ForeignKey("kunden.id"), nullable=False)
    typ         = Column(String, default="notiz")   # notiz | anruf | email | meeting | angebot
    datum       = Column(Date)
    notiz       = Column(Text)
    erstellt_am = Column(String)
    kunde = relationship("Kunde", back_populates="aktivitaeten")


class KundeWiedervorlage(Base):
    __tablename__ = "kunde_wiedervorlagen"
    id          = Column(Integer, primary_key=True, index=True)
    kunde_id    = Column(Integer, ForeignKey("kunden.id"), nullable=False)
    titel       = Column(String, nullable=False)
    faellig     = Column(Date)
    prioritaet  = Column(String, default="mittel")  # niedrig | mittel | hoch
    erledigt    = Column(Boolean, default=False)
    erstellt_am = Column(String)
    erledigt_am = Column(String)
    kunde = relationship("Kunde", back_populates="wiedervorlagen")


class Verbindungslog(Base):
    """Jeder Aufruf zwischen den Apps (E-Mail-Assistent, Social-App), eingehend und
    ausgehend. Grundlage der Seite „Verbindungen" (Aykut 10.10.2026). Anlass: Die
    Versandmeldungen des Assistenten scheiterten tagelang mit HTTP 500, und niemand
    sah es. Einträge werden nach 30 Tagen gelöscht."""
    __tablename__ = "verbindungslog"

    id            = Column(Integer, primary_key=True, index=True)
    erstellt_am   = Column(String, index=True)      # ISO, Ortszeit
    schnittstelle = Column(String, index=True)      # z. B. "assistent.gesendet"
    richtung      = Column(String)                  # ein | aus
    ok            = Column(Boolean)
    status_code   = Column(Integer)
    fehler        = Column(String)                  # Klartext für die Oberfläche
    bezug         = Column(String)                  # z. B. "kunde-12", "event-5"
