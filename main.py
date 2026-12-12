import os
from contextlib import asynccontextmanager
from urllib.parse import urlparse
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import RedirectResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from database import engine, Base, SessionLocal
from config import get_config
from routes.admin import router as admin_router
from routes.portal import router as portal_router
from routes.checklist import router as checklist_router
from routes.cron import router as cron_router
from routes.buchhaltung import router as buchhaltung_router
from routes.import_jira import router as import_router
from routes.fotos import router as fotos_router
from routes.angebot import router as angebot_router
from routes.wissen import admin_router as wissen_admin_router, portal_router as wissen_portal_router
from routes.tickets import router as tickets_router
from routes.crm import router as crm_router
from routes.bakerross import router as bakerross_router
from routes.papierkorb import router as papierkorb_router
from routes.benachrichtigungen import router as benachrichtigungen_router

def pg_typedef(typedef: str) -> str:
    """Spaltendefinition für PostgreSQL anpassen.

    Postgres kennt kein „BOOLEAN DEFAULT 0" – dort muss es true/false heißen.
    Die Ersetzung darf aber NUR Boolean-Spalten treffen: Ein pauschales
    replace("DEFAULT 0", …) macht aus „FLOAT DEFAULT 0" ein ungültiges
    „FLOAT DEFAULT false"; das ALTER scheitert still und die Spalte fehlt
    danach produktiv (Fremdleistungen-Vorfall 03.09.2026 – lokal unbemerkt,
    weil SQLite diesen Zweig gar nicht durchläuft).
    """
    if typedef.strip().upper().startswith("BOOLEAN"):
        return typedef.replace("DEFAULT 0", "DEFAULT false")
    return typedef


def run_migrations():
    """Fügt fehlende Spalten zur bestehenden Datenbank hinzu (SQLite & PostgreSQL)."""
    from sqlalchemy import text

    is_postgres = engine.dialect.name == "postgresql"

    def add_column(table: str, col: str, typedef: str):
        if is_postgres:
            typedef = pg_typedef(typedef)
            sql = f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {typedef}"
        else:
            sql = f"ALTER TABLE {table} ADD COLUMN {col} {typedef}"
        # Frische Verbindung pro Spalte: ein Fehler bricht so nicht die Folge-ALTERs ab.
        with engine.connect() as conn:
            try:
                conn.execute(text(sql))
                conn.commit()
            except Exception as e:
                conn.rollback()
                # „Spalte existiert bereits" ist der Normalfall (SQLite wirft hier bei
                # jedem Start). Alles andere ist ein echter Fehler und muss sichtbar
                # sein – sonst fehlt die Spalte still in der Produktion.
                meldung = str(e).lower()
                if not ("duplicate column" in meldung or "already exists" in meldung):
                    print(f"[MIGRATION] {table}.{col} FEHLGESCHLAGEN: {e}")

    dl_columns = [
        ("magic_token",              "VARCHAR"),
        ("magic_token_expires",      "VARCHAR"),
        ("logistiker",               "BOOLEAN DEFAULT 0"),
        ("fuehrerschein",            "BOOLEAN DEFAULT 0"),
        ("teamshirt_kindsalabim",    "BOOLEAN DEFAULT 0"),
        ("teamshirt_knallfrosch",    "BOOLEAN DEFAULT 0"),
        ("qualitaet",                "INTEGER"),
        ("kuenstler_sparte",         "VARCHAR"),
        ("gebiet",                   "VARCHAR"),
        ("verfuegbarkeit",           "VARCHAR"),
        ("vertragstyp",              "VARCHAR"),
        ("stundensatz_teamer",       "FLOAT"),
        ("stundensatz_kuenstler",    "FLOAT"),
        ("dsgvo_unterzeichnet",      "BOOLEAN DEFAULT 0"),
        ("website",                  "VARCHAR"),
        ("notizen",                  "TEXT"),
    ]
    for col, typedef in dl_columns:
        add_column("dienstleister", col, typedef)

    vf_columns = [
        ("frist_datum",          "VARCHAR"),
        ("frist_verlaengert",    "BOOLEAN DEFAULT 0"),
        ("erinnerung_gesendet",  "BOOLEAN DEFAULT 0"),
        ("einsatz_erinnerung_gesendet", "BOOLEAN DEFAULT 0"),
    ]
    for col, typedef in vf_columns:
        add_column("verfuegbarkeitsanfragen", col, typedef)

    new_columns = [
        ("marke",                    "VARCHAR DEFAULT 'Kindsalabim'"),
        ("material_mitnahme",        "BOOLEAN DEFAULT 0"),
        ("material_bestellt",        "BOOLEAN DEFAULT 0"),
        ("checklist_token",          "VARCHAR"),
        ("cl_ansprechpartner_name",  "VARCHAR"),
        ("cl_ansprechpartner_mobil", "VARCHAR"),
        ("cl_firma_name",            "VARCHAR"),
        ("cl_strasse",               "VARCHAR"),
        ("cl_plz_ort",               "VARCHAR"),
        ("cl_aufbau_von",            "VARCHAR"),
        ("cl_aufbau_bis",            "VARCHAR"),
        ("cl_abbau_von",             "VARCHAR"),
        ("cl_abbau_bis",             "VARCHAR"),
        ("cl_aufbauort",             "VARCHAR"),
        ("cl_verpflegung",           "VARCHAR"),
        ("cl_teamkleidung",          "VARCHAR"),
        ("cl_parkplatz",             "TEXT"),
        ("cl_eingereicht_am",        "VARCHAR"),
        ("rechnung_gestellt",        "BOOLEAN DEFAULT 0"),
        ("bericht_eingereicht_am",   "VARCHAR"),
        ("bericht_anzahl_kinder",    "INTEGER"),
        ("bericht_verlauf",          "TEXT"),
        ("bericht_probleme",         "TEXT"),
        ("bericht_kundenfeedback",   "TEXT"),
    ]
    for col, typedef in new_columns:
        add_column("events", col, typedef)

    rechnungen_columns = [
        ("steuer_erledigt", "BOOLEAN DEFAULT 0"),
    ]
    for col, typedef in rechnungen_columns:
        add_column("rechnungen", col, typedef)

    wissen_columns = [
        ("parent_id",  "INTEGER"),
        ("cover_bild", "VARCHAR"),
        ("aktion",     "VARCHAR"),
    ]
    for col, typedef in wissen_columns:
        add_column("wissensartikel", col, typedef)

    add_column("tickets", "extern_key", "VARCHAR")

    add_column("events", "kunde_id", "INTEGER")
    add_column("events", "kalender_event_id", "VARCHAR")
    # Künstler-Sparten sind seit 24.09.2026 mehrfach wählbar – alte Kombi auflösen
    try:
        with engine.connect() as conn:
            conn.execute(text("UPDATE dienstleister SET kuenstler_sparte = "
                              "'Kinderschminke, Ballonkünstler' "
                              "WHERE kuenstler_sparte = 'Schminke + Ballon'"))
            conn.commit()
    except Exception as e:
        print(f"[MIGRATION] Sparten-Umstellung fehlgeschlagen: {e}")
    add_column("verfuegbarkeitsanfragen", "einsatz_von", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "einsatz_bis", "VARCHAR")
    add_column("kunden", "herkunft", "VARCHAR DEFAULT 'bestand'")
    add_column("kunden", "akquise_art", "VARCHAR")
    add_column("kunden", "quelle", "TEXT")
    add_column("kunden", "anlass", "VARCHAR")
    add_column("kunden", "ansprachemonat", "INTEGER")
    add_column("kunden", "kontaktweg", "VARCHAR")
    add_column("kunden", "branche", "VARCHAR")
    add_column("kunden", "recherche_id", "INTEGER")
    add_column("kunden", "quelle_beleg", "VARCHAR")
    add_column("kunden", "mail_art", "VARCHAR")
    add_column("events", "cl_foto_freigabe", "VARCHAR")
    add_column("events", "bericht_eltern_ok", "VARCHAR")
    add_column("kunden", "foto_freigabe", "VARCHAR")
    add_column("event_dateien", "social_gesendet_am", "VARCHAR")
    for col in ("social_status", "social_status_am", "social_link", "social_plattform"):
        add_column("event_dateien", col, "VARCHAR")
    add_column("events", "show_startzeit", "VARCHAR")
    add_column("events", "show_endzeit", "VARCHAR")
    add_column("events", "show_kalender_event_id", "VARCHAR")
    add_column("dienstleister", "onboarding_abgeschlossen", "BOOLEAN DEFAULT 0")
    add_column("events", "teamleiter_mail_gesendet", "BOOLEAN DEFAULT 0")
    add_column("events", "serien_id", "VARCHAR")
    add_column("events", "bericht_erinnerung_am", "VARCHAR")
    add_column("events", "briefing_gesendet_am", "VARCHAR")
    add_column("events", "bestellung_manuell", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "aktion", "VARCHAR")
    add_column("events", "serie_komplett", "BOOLEAN DEFAULT 0")
    add_column("verfuegbarkeitsanfragen", "komplett_gruppe", "VARCHAR")
    add_column("events", "bericht_kinder", "VARCHAR")
    add_column("events", "checkliste_uebersprungen", "BOOLEAN DEFAULT 0")
    add_column("events", "zaubershow_event", "BOOLEAN DEFAULT 0")
    add_column("events", "material_info", "TEXT")
    add_column("events", "interne_notiz", "TEXT")
    add_column("events", "transporter_angeboten", "BOOLEAN DEFAULT 0")
    add_column("events", "logistiker_id", "INTEGER")
    add_column("events", "material_bereit", "BOOLEAN DEFAULT 0")
    add_column("events", "material_bereit_gesendet", "BOOLEAN DEFAULT 0")
    add_column("events", "material_abhol_erinnerung_gesendet", "BOOLEAN DEFAULT 0")
    add_column("events", "material_erinnerung_gesendet", "BOOLEAN DEFAULT 0")
    add_column("events", "kunde_adresse", "TEXT")
    add_column("events", "vor_ort_name", "VARCHAR")
    add_column("events", "vor_ort_telefon", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "als_logistiker", "BOOLEAN DEFAULT 0")
    add_column("verfuegbarkeitsanfragen", "logistik_transport", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "budget", "FLOAT")
    add_column("events", "cl_weitere_details", "TEXT")
    add_column("events", "ankunft_modus", "VARCHAR DEFAULT 'auto'")
    add_column("events", "ankunft_text", "TEXT")
    add_column("events", "treffpunkt", "VARCHAR")
    add_column("events", "weitere_ansprechpartner", "TEXT")
    add_column("kunden", "weitere_ansprechpartner", "TEXT")
    add_column("events", "privatkunde", "BOOLEAN DEFAULT 0")
    add_column("events", "cl_rechnung_email", "VARCHAR")
    add_column("events", "cl_anlieferung_vortag", "BOOLEAN DEFAULT 0")
    add_column("events", "cl_anlieferung_von", "VARCHAR")
    add_column("events", "cl_anlieferung_bis", "VARCHAR")
    add_column("events", "cl_abholung_folgetag", "BOOLEAN DEFAULT 0")
    add_column("events", "cl_abholung_von", "VARCHAR")
    add_column("events", "cl_abholung_bis", "VARCHAR")
    add_column("events", "cl_aufbau_bedingungen", "TEXT")
    add_column("events", "cl_rechnung_firma", "VARCHAR")
    add_column("events", "cl_rechnung_strasse", "VARCHAR")
    add_column("events", "cl_rechnung_plz_ort", "VARCHAR")
    add_column("events", "vorkasse_erinnert", "BOOLEAN DEFAULT 0")
    add_column("events", "rechnung_mail_erinnert", "BOOLEAN DEFAULT 0")
    add_column("events", "cl_ort_gleich", "BOOLEAN")      # bewusst ohne Default: None = alt
    add_column("events", "cl_ort_name", "VARCHAR")
    add_column("events", "cl_ort_strasse", "VARCHAR")
    add_column("events", "cl_ort_plz_ort", "VARCHAR")
    add_column("events", "cl_erechnung", "VARCHAR")
    add_column("kunden", "erechnung", "VARCHAR")
    add_column("events", "cl_leitweg_id", "VARCHAR")
    add_column("kunden", "leitweg_id", "VARCHAR")
    add_column("kunden", "rechnung_email", "VARCHAR")
    add_column("reservierungen", "startzeit", "VARCHAR")
    add_column("reservierungen", "endzeit", "VARCHAR")
    add_column("reservierungen", "art", "VARCHAR DEFAULT 'Div.'")
    add_column("reservierungen", "kalender_abgelaufen_markiert", "BOOLEAN DEFAULT 0")
    add_column("reservierungen", "serien_id", "VARCHAR")

    # Portal-Selbstauskunft (Onboarding/Profil): DSGVO-Online-Einwilligung + Gewerbeschein
    add_column("dienstleister", "dsgvo_name", "VARCHAR")
    add_column("dienstleister", "dsgvo_knallfrosch_am", "VARCHAR")
    add_column("dienstleister", "dsgvo_kindsalabim_am", "VARCHAR")
    add_column("dienstleister", "dsgvo_ip", "VARCHAR")
    add_column("dienstleister", "lager_transport_bereit", "BOOLEAN DEFAULT 0")
    add_column("dienstleister", "kastenwagen_ok", "BOOLEAN DEFAULT 0")
    # Scheinselbstständigkeits-Vorsorge
    add_column("dienstleister", "agb_akzeptiert_am", "VARCHAR")
    add_column("dienstleister", "agb_ip", "VARCHAR")
    add_column("dienstleister", "weitere_auftraggeber", "BOOLEAN DEFAULT 0")
    add_column("dienstleister", "betriebshaftpflicht", "BOOLEAN DEFAULT 0")
    add_column("dienstleister", "scoring_json", "TEXT")
    add_column("dienstleister", "scoring_datum", "VARCHAR")
    add_column("dienstleister", "scoring_erinnert_am", "DATE")
    add_column("verfuegbarkeitsanfragen", "bestellung_am", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "bestellung_r2_key", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "warteliste_seit", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "windhund_gruppe", "VARCHAR")
    add_column("verfuegbarkeitsanfragen", "windhund_plaetze", "INTEGER")
    # Lieferantenbewertung (1–10) ersetzt Erfahrungspunkte + 5-Sterne-Qualität.
    # Einmaliger Backfill beim Anlegen der Spalte: alte Sterne × 2 (3★ → 6/10).
    from sqlalchemy import inspect as _sa_inspect
    _hatte_lb = "lieferantenbewertung" in {
        c["name"] for c in _sa_inspect(engine).get_columns("dienstleister")}
    add_column("dienstleister", "lieferantenbewertung", "INTEGER")
    if not _hatte_lb:
        with engine.connect() as conn:
            try:
                conn.execute(text("UPDATE dienstleister SET lieferantenbewertung = qualitaet * 2 "
                                  "WHERE qualitaet IS NOT NULL"))
                conn.commit()
            except Exception:
                conn.rollback()
    add_column("dienstleister", "gewerbeschein_r2_key", "VARCHAR")
    add_column("dienstleister", "gewerbeschein_filename", "VARCHAR")
    add_column("dienstleister", "gewerbeschein_hochgeladen_am", "VARCHAR")
    add_column("dienstleister", "gewerbeschein_erinnert_am", "DATE")
    # gewerbeschein_vorliegt: Bestandsdienstleister gelten als „liegt vor" (Papier aus dem
    # alten Prozess) – sonst würden alle Alt-Teamer gesperrt und wöchentlich erinnert.
    # Backfill läuft nur einmal, direkt beim Anlegen der Spalte.
    from sqlalchemy import inspect as _sa_inspect
    _hatte_gs = "gewerbeschein_vorliegt" in {
        c["name"] for c in _sa_inspect(engine).get_columns("dienstleister")}
    add_column("dienstleister", "gewerbeschein_vorliegt", "BOOLEAN DEFAULT 0")
    if not _hatte_gs:
        with engine.connect() as conn:
            try:
                conn.execute(text("UPDATE dienstleister SET gewerbeschein_vorliegt = "
                                  + ("true" if is_postgres else "1")))
                conn.commit()
            except Exception:
                conn.rollback()
    add_column("admins", "notifications_gesehen_bis", "VARCHAR")
    add_column("admins", "marken_filter", "VARCHAR DEFAULT 'beide'")
    # Bestehende Zugänge bleiben Inhaber – eingeschränkt wird nur, wer bewusst
    # auf „buero" gesetzt wird.
    add_column("admins", "rolle", "VARCHAR DEFAULT 'inhaber'")
    add_column("admins", "sitzung_version", "INTEGER DEFAULT 0")
    # Geburtstag: freiwillige Angabe im Profil, Glocke am Tag selbst
    add_column("dienstleister", "geburtsdatum", "DATE")
    add_column("dienstleister", "geburtstag_erinnert_am", "DATE")
    add_column("benachrichtigungen", "marke", "VARCHAR")
    # Rechnungs-Marke: steuert, wer welche Rechnungen sieht. Backfill nur einmal beim
    # Anlegen der Spalte – über die Events desselben Kunden (jüngstes gewinnt), sonst
    # über das CRM-Profil; alles Übrige bleibt bei Kindsalabim (Haupt-Marke).
    _hatte_rg_marke = "marke" in {
        c["name"] for c in _sa_inspect(engine).get_columns("rechnungen")}
    add_column("rechnungen", "marke", "VARCHAR DEFAULT 'Kindsalabim'")
    if not _hatte_rg_marke:
        with engine.connect() as conn:
            for quelle in ("events", "kunden"):
                spalte = "kunde_firma" if quelle == "events" else "firma"
                try:
                    conn.execute(text(
                        f"UPDATE rechnungen SET marke = 'Knallfrosch' WHERE kunde IS NOT NULL "
                        f"AND lower(trim(kunde)) IN (SELECT lower(trim({spalte})) FROM {quelle} "
                        f"WHERE marke = 'Knallfrosch' AND {spalte} IS NOT NULL)"))
                    conn.commit()
                except Exception:
                    conn.rollback()
    add_column("bastel_produkte", "stueckzahl", "INTEGER")
    add_column("bastel_vorschlaege", "stueckzahl", "INTEGER")
    # Bastelsets dürfen auch an einer Reservierung hängen (Recherche vor der Buchung)
    add_column("bastel_vorschlaege", "reservierung_id", "INTEGER")
    if is_postgres:   # SQLite kennt kein DROP NOT NULL – dort greift create_all
        with engine.connect() as conn:
            try:
                conn.execute(text("ALTER TABLE bastel_vorschlaege "
                                  "ALTER COLUMN event_id DROP NOT NULL"))
                conn.commit()
            except Exception:
                conn.rollback()
    add_column("rechnungen", "ueberfaellig_erinnert", "BOOLEAN DEFAULT 0")
    add_column("rechnungen", "ueberfaellig_erinnert_am", "VARCHAR")
    # „Personalkosten" → „Fremdleistungen": Die Dienstleister sind selbstständig, und
    # „Personal" wäre im Prüfungsfall ein geschenktes Argument. Werte werden einmalig
    # übernommen; die alte Spalte bleibt unangetastet in der DB liegen (kein Datenverlust,
    # taucht aber nicht mehr im Modell und damit auch nicht mehr im CSV-Backup auf).
    _rg_spalten = {c["name"] for c in _sa_inspect(engine).get_columns("rechnungen")}
    add_column("rechnungen", "fremdleistungen", "FLOAT DEFAULT 0")
    if "fremdleistungen" not in _rg_spalten and "personalkosten" in _rg_spalten:
        with engine.connect() as conn:
            try:
                conn.execute(text("UPDATE rechnungen SET fremdleistungen = personalkosten"))
                conn.commit()
            except Exception:
                conn.rollback()
    # Rechnung ↔ Event: Grundlage der Fremdleistungs-Aufschlüsselung je Dienstleister
    add_column("rechnungen", "event_id", "INTEGER")
    # Kundenschutz aus Agenturverträgen: Sperre mit Ablaufdatum, Glocke 30 Tage vorher
    add_column("vertrieb_sperren", "gilt_bis", "DATE")
    add_column("vertrieb_sperren", "ablauf_erinnert_am", "DATE")
    # Schul-Kampagne: „Ich war zuletzt …“ für Schulen, bei denen Aykut schon war
    add_column("kunden", "zuletzt_bei_uns", "VARCHAR")
    # Mehrtägige Events: Rechnung gilt für die ganze Serie, außer bewusst nur für einen Tag
    add_column("rechnungen", "nur_tag", "BOOLEAN DEFAULT 0")

    # Status-Modell vereinheitlicht: "Entwurf"/"Bestätigt" gibt es nicht mehr → "Gebucht".
    with engine.connect() as conn:
        try:
            conn.execute(text("UPDATE events SET status='Gebucht' WHERE status IN ('Entwurf','Bestätigt')"))
            conn.commit()
        except Exception:
            conn.rollback()

    # Aktion umbenannt: Der Lieferant hat im Briefing nichts zu suchen (Dienstleister
    # müssen nicht wissen, wo wir bestellen). Bestands-Events mitziehen, sonst zeigen
    # sie weiter den alten Namen und fallen aus der Vorlauf-Tabelle (ankunft.VORLAUF).
    with engine.connect() as conn:
        try:
            conn.execute(text("UPDATE events SET produkte = REPLACE(produkte, "
                              "'Spezielle Bastelaktionen (Bakerross)', 'Bastelaktion') "
                              "WHERE produkte LIKE '%Bakerross%'"))
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"[MIGRATION] Bastelaktion-Umbenennung übersprungen: {e}")

    # Aktion umbenannt: „Kleinkind Spieleland" → „U3 Spieleland" (kürzer). Bestands-Events
    # mitziehen, sonst zeigen sie den alten Namen als „(übernommen)" und fallen aus der
    # Vorlauf-Tabelle. Nur die volle Wortgruppe wird ersetzt – „Spieleland" allein bleibt.
    with engine.connect() as conn:
        try:
            conn.execute(text("UPDATE events SET produkte = REPLACE(produkte, "
                              "'Kleinkind Spieleland', 'U3 Spieleland') "
                              "WHERE produkte LIKE '%Kleinkind Spieleland%'"))
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"[MIGRATION] U3-Spieleland-Umbenennung übersprungen: {e}")

    # Eindeutigkeit: höchstens eine Anfrage je (Event, Dienstleister). (Review M4)
    # Tolerant: enthält die Prod-DB historische Doppel-Anfragen (genau der alte Bug),
    # schlägt die Index-Erzeugung fehl und wird übersprungen – ohne den Start zu blockieren.
    with engine.connect() as conn:
        try:
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_anfrage_event_dl "
                              "ON verfuegbarkeitsanfragen (event_id, dienstleister_id)"))
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"[MIGRATION] ux_anfrage_event_dl übersprungen (evtl. Alt-Duplikate): {e}")

    # Indizes auf häufig gefilterten Spalten (Review Gruppe 4). Idempotent + tolerant –
    # bei aktueller Datenmenge kaum spürbar, aber Vorsorge fürs Wachstum.
    def add_index(name: str, table: str, cols: str):
        with engine.connect() as conn:
            try:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))
                conn.commit()
            except Exception:
                conn.rollback()

    add_index("ix_anfrage_dl_status", "verfuegbarkeitsanfragen", "dienstleister_id, status")
    add_index("ix_anfrage_status",    "verfuegbarkeitsanfragen", "status")
    add_index("ix_events_datum",      "events", "datum")
    add_index("ix_events_status",     "events", "status")
    add_index("ix_events_serien_id",  "events", "serien_id")
    add_index("ix_events_kalender",   "events", "kalender_event_id")
    add_index("ix_dl_magic_token",    "dienstleister", "magic_token")

    # Datums-Spalten von Text "TT.MM.JJJJ" auf echten DATE-Typ migrieren
    def convert_date_column(table: str, col: str):
        """VARCHAR 'TT.MM.JJJJ' -> echter DATE-Typ. Idempotent & crash-sicher."""
        with engine.connect() as conn:
            try:
                if is_postgres:
                    dtype = conn.execute(text(
                        "SELECT data_type FROM information_schema.columns "
                        "WHERE table_name=:t AND column_name=:c"
                    ), {"t": table, "c": col}).scalar()
                    if dtype in ("character varying", "text"):
                        conn.execute(text(
                            f"ALTER TABLE {table} ALTER COLUMN {col} TYPE date USING "
                            f"CASE WHEN {col} ~ '^[0-9]{{2}}\\.[0-9]{{2}}\\.[0-9]{{4}}$' "
                            f"THEN to_date({col}, 'DD.MM.YYYY') ELSE NULL END"
                        ))
                else:
                    # SQLite ist lose typisiert -> Werte auf ISO 'JJJJ-MM-TT' umschreiben
                    conn.execute(text(
                        f"UPDATE {table} SET {col} = "
                        f"substr({col},7,4)||'-'||substr({col},4,2)||'-'||substr({col},1,2) "
                        f"WHERE {col} LIKE '__.__.____'"
                    ))
                    conn.execute(text(f"UPDATE {table} SET {col} = NULL WHERE {col} = ''"))
                conn.commit()
            except Exception as e:
                conn.rollback()
                print(f"Datums-Migration {table}.{col} übersprungen: {e}")

    convert_date_column("events", "datum")
    convert_date_column("verfuegbarkeitsanfragen", "frist_datum")

def migrate_kunden():
    """Legt aus den losen Event-Kundendaten echte Kundenprofile an und verknüpft sie.

    Idempotent: verarbeitet nur Events ohne kunde_id. Matching über Firmennamen
    (case-insensitiv); existierende Kunden mit Event-Historie gelten als 'gebucht'.
    """
    from database import SessionLocal
    from models import Event, Kunde
    from datetime import datetime
    db = SessionLocal()
    try:
        events = db.query(Event).filter(Event.kunde_id == None).all()  # noqa: E711
        if not events:
            return
        kunden = {k.firma.strip().lower(): k
                  for k in db.query(Kunde).all() if k.firma}
        jetzt = datetime.now().isoformat(timespec="seconds")
        for ev in events:
            firma = (ev.kunde_firma or "").strip()
            if not firma:
                continue
            k = kunden.get(firma.lower())
            if not k:
                k = Kunde(
                    firma=firma,
                    ansprechpartner=(ev.kunde_kontakt or "").strip() or None,
                    telefon=(ev.kunde_telefon or "").strip() or None,
                    email=(ev.kunde_email or "").strip() or None,
                    marke=ev.marke or "Kindsalabim",
                    pipeline_status="gebucht",
                    erstellt_am=jetzt, aktualisiert_am=jetzt,
                )
                db.add(k); db.flush()
                kunden[firma.lower()] = k
            ev.kunde_id = k.id
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"Kunden-Migration übersprungen: {e}")
    finally:
        db.close()


def backfill_kunden():
    """Füllt LEERE Profilfelder bestehender CRM-Kunden (Adresse/Kontakt/Telefon/Mail)
    aus ihren verknüpften Events nach – jüngstes Event zuerst. Einmal-Auffüllung für
    Altprofile, die migrate_kunden()/link_kunde früher ohne Adresse angelegt haben;
    gepflegte CRM-Daten werden nie überschrieben. Idempotent: ohne Lücken passiert nichts."""
    from database import SessionLocal
    from models import Event, Kunde
    from routes.admin import _adresse_in_profil
    from datetime import datetime
    db = SessionLocal()
    try:
        jetzt = datetime.now().isoformat(timespec="seconds")
        ergaenzt = 0
        for k in db.query(Kunde).all():
            def komplett():
                return ((k.strasse or k.plz or k.ort) and k.ansprechpartner
                        and k.telefon and k.email)
            if komplett():
                continue
            geaendert = False
            events = (db.query(Event).filter(Event.kunde_id == k.id)
                      .order_by(Event.datum.desc()).all())
            for ev in events:
                if _adresse_in_profil(k, ev.kunde_adresse):
                    geaendert = True
                for attr, wert in (("ansprechpartner", ev.kunde_kontakt),
                                   ("telefon", ev.kunde_telefon),
                                   ("email", ev.kunde_email)):
                    wert = (wert or "").strip()
                    if wert and not getattr(k, attr):
                        setattr(k, attr, wert); geaendert = True
                if komplett():
                    break
            if geaendert:
                k.aktualisiert_am = jetzt
                ergaenzt += 1
        db.commit()
        if ergaenzt:
            print(f"[MIGRATION] Kunden-Auffüllung: {ergaenzt} Profile aus Events ergänzt")
    except Exception as e:
        db.rollback()
        print(f"Kunden-Auffüllung übersprungen: {e}")
    finally:
        db.close()


def seed_admin():
    """Übernimmt den bestehenden Config/ENV-Admin einmalig in die admins-Tabelle."""
    from database import SessionLocal
    from models import Admin
    from config import get_config
    from datetime import datetime
    cfg = get_config()
    db = SessionLocal()
    try:
        if db.query(Admin).count() == 0 and cfg.get("admin_email") and cfg.get("admin_password_hash"):
            db.add(Admin(
                email=cfg["admin_email"], name="Admin",
                password_hash=cfg["admin_password_hash"], aktiv=True,
                erstellt_am=datetime.now().isoformat(timespec="seconds"),
            ))
            db.commit()
    finally:
        db.close()


def backfill_honorare():
    """Honorarzeilen für bestehende Zusagen (Events der letzten 60 Tage + Zukunft).

    Läuft bei jedem Start, legt aber nur an, was fehlt (siehe
    honorare.backfill_offene)."""
    db = SessionLocal()
    try:
        from honorare import backfill_offene
        n = backfill_offene(db)
        if n:
            print(f"[MIGRATION] {n} Honorarzeilen für kommende Events angelegt")
    except Exception as e:
        db.rollback()
        print(f"[MIGRATION] Honorar-Backfill übersprungen: {e}")
    finally:
        db.close()


def zaubershow_serien_angleichen():
    """Mehrtägige reine Zaubershow: Das Kennzeichen gilt für alle Tage der Serie.
    Bis 08.12.2026 bekamen beim Anlegen nur der erste Tag das Häkchen; „Rechnung
    gestellt“ (für alle Tage) schloss deshalb nur ihn ab, die übrigen blieben unter
    „Vergangen, noch offen“. Gleicht bei jedem Start an und schließt Tage ab, deren
    Rechnung schon gestellt ist (wie auto_status)."""
    from models import Event
    db = SessionLocal()
    try:
        serien = {sid for (sid,) in db.query(Event.serien_id).filter(
            Event.serien_id != None, Event.zaubershow_event == True).distinct()}  # noqa: E711,E712
        if not serien:
            return
        n = 0
        for e in db.query(Event).filter(Event.serien_id.in_(serien)).all():
            if not e.zaubershow_event:
                e.zaubershow_event = True
                n += 1
            if e.rechnung_gestellt and e.status not in ("Abgeschlossen", "Abgesagt"):
                e.status = "Abgeschlossen"
        db.commit()
        if n:
            print(f"[MIGRATION] {n} Serientage als Zaubershow-Event angeglichen")
    except Exception as e:
        db.rollback()
        print(f"[MIGRATION] Zaubershow-Serien angleichen übersprungen: {e}")
    finally:
        db.close()


def bericht_und_rechnung_abschliessen():
    """Events mit eingegangenem Bericht UND gestellter Rechnung abschließen – wie
    auto_status seit 12.12.2026, auch ohne App-Briefing. Vorher blieben solche Events
    (Briefing nicht über die App) unter „Vergangen, noch offen“ hängen. Läuft bei jedem
    Start, trifft danach nur noch Neues, das ohne auto_status-Aufruf entstanden ist."""
    from models import Event
    db = SessionLocal()
    try:
        offen = db.query(Event).filter(
            Event.bericht_eingereicht_am != None, Event.rechnung_gestellt == True,  # noqa: E711,E712
            Event.status.notin_(["Abgeschlossen", "Abgesagt"])).all()
        for e in offen:
            e.status = "Abgeschlossen"
        db.commit()
        if offen:
            print(f"[MIGRATION] {len(offen)} Events mit Bericht + Rechnung abgeschlossen: "
                  + ", ".join(str(e.id) for e in offen))
    except Exception as e:
        db.rollback()
        print(f"[MIGRATION] Bericht+Rechnung-Abschluss übersprungen: {e}")
    finally:
        db.close()


def link_rechnungen_events():
    """Einmalig: Bestandsrechnungen ihrem Event zuordnen (Kundenname + Datum).

    Ohne Verknüpfung greift weder die Fremdleistungs-Aufschlüsselung noch der
    Filter „Event hat schon eine Rechnung" – und ohne den steht in der
    Event-Auswahl alles drin. Zugeordnet wird konservativ: gleicher Kundenname
    (case-insensitiv), Event-Datum vor dem Rechnungsdatum, höchstens 90 Tage
    davor, nächstliegendes zuerst, jedes Event nur einmal.

    Läuft genau einmal (Schalter in app_einstellungen) – sonst würde eine
    bewusst entfernte Zuordnung beim nächsten Start wiederkommen.
    """
    from datetime import timedelta
    from models import AppEinstellung, Event, Rechnung
    db = SessionLocal()
    try:
        schalter = db.query(AppEinstellung).filter(
            AppEinstellung.key == "rechnung_event_backfill").first()
        if schalter and schalter.value == "done":
            return
        vergeben = {r.event_id for r in db.query(Rechnung).filter(
            Rechnung.event_id != None).all()}          # noqa: E711
        offen = db.query(Rechnung).filter(Rechnung.event_id == None,   # noqa: E711
                                          Rechnung.kunde != None).all()  # noqa: E711
        events = db.query(Event).filter(Event.datum != None).all()       # noqa: E711
        nach_kunde = {}
        for e in events:
            if e.kunde_firma:
                nach_kunde.setdefault(e.kunde_firma.strip().lower(), []).append(e)
        treffer = 0
        for r in sorted(offen, key=lambda x: x.datum or date.min):
            kandidaten = [
                e for e in nach_kunde.get((r.kunde or "").strip().lower(), [])
                if e.id not in vergeben and e.datum and r.datum
                and e.datum <= r.datum and (r.datum - e.datum) <= timedelta(days=90)]
            if not kandidaten:
                continue
            treffer_ev = max(kandidaten, key=lambda e: e.datum)   # nächstliegendes
            r.event_id = treffer_ev.id
            vergeben.add(treffer_ev.id)
            treffer += 1
        if not schalter:
            schalter = AppEinstellung(key="rechnung_event_backfill")
            db.add(schalter)
        schalter.value = "done"
        db.commit()
        if treffer:
            print(f"[MIGRATION] {treffer} Rechnungen ihrem Event zugeordnet")
    except Exception as e:
        db.rollback()
        print(f"[MIGRATION] Rechnung-Event-Zuordnung übersprungen: {e}")
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    run_migrations()
    migrate_kunden()
    backfill_kunden()
    backfill_honorare()
    zaubershow_serien_angleichen()
    bericht_und_rechnung_abschliessen()
    link_rechnungen_events()
    seed_admin()
    if get_config().get("demo_mode") and engine.dialect.name != "postgresql":
        from seed_demo import seed_demo_data
        seed_demo_data()  # seedt nur, wenn DB leer (frischer Start)
    yield

app = FastAPI(title="Knallfrosch Events", lifespan=lifespan)


# ── CSRF-Schutz: Same-Origin-Check auf allen POSTs (Roadmap 2.2) ─────────────────
# Browser senden bei Formular-POSTs einen Origin- (oder Referer-)Header. Kommt der
# von einem fremden Hostnamen, wird die Anfrage geblockt – eine fremde Website kann
# so keine Aktionen im Namen eines eingeloggten Nutzers auslösen. Ergänzt das
# bestehende samesite=lax auf den Cookies. Anfragen ganz ohne Origin/Referer
# (Cron-Skripte, Nicht-Browser-Clients) bleiben erlaubt.
@app.middleware("http")
async def same_origin_guard(request, call_next):
    if request.method == "POST":
        herkunft = request.headers.get("origin") or request.headers.get("referer") or ""
        if herkunft:
            host = (request.headers.get("host") or "").split(":")[0].lower()
            quell_host = (urlparse(herkunft).hostname or "").lower()
            # Ist ein Origin/Referer gesetzt, MUSS er zum eigenen Host passen.
            # Ein nicht-parsebarer Wert (z. B. "Origin: null" aus einem sandboxed
            # iframe) ergibt quell_host="" → wird nun abgelehnt statt durchgelassen.
            if host and quell_host != host:
                return PlainTextResponse("Anfrage abgelehnt (Cross-Site-Schutz).", status_code=403)
    return await call_next(request)


# ── Verbindungs-Monitor: eingehende Aufrufe anderer Apps protokollieren ─────────
# Jeder Aufruf des E-Mail-Assistenten landet mit Ergebnis im Verbindungslog, auch
# ein Absturz. Vorher scheiterten Meldungen tagelang unbemerkt mit HTTP 500.
@app.middleware("http")
async def verbindungen_protokollieren(request, call_next):
    import verbindungen
    pfad = request.url.path
    if not pfad.startswith(verbindungen.EINGANG_PRAEFIX):
        return await call_next(request)
    from starlette.concurrency import run_in_threadpool
    rest = pfad[len(verbindungen.EINGANG_PRAEFIX):].rstrip("/")
    # Sonderfall: /reservierung/angebot endet wie /vertrieb/angebot auf "angebot" –
    # ohne diese Ausnahme teilten sich beide Schnittstellen eine Ampel (verbindungen.py).
    schluessel = ("assistent.reservierung" if rest == "reservierung/angebot"
                 else "assistent." + rest.rsplit("/", 1)[-1])
    try:
        antwort = await call_next(request)
    except Exception as e:
        await run_in_threadpool(verbindungen.protokollieren, schluessel, False, 500,
                                f"{verbindungen.fehlertext(500)} {str(e)[:200]}")
        raise
    ok = antwort.status_code < 400
    await run_in_threadpool(verbindungen.protokollieren, schluessel, ok,
                            antwort.status_code,
                            "" if ok else verbindungen.fehlertext(antwort.status_code))
    return antwort


app.mount("/static", StaticFiles(directory="static"), name="static")
app.include_router(admin_router)
app.include_router(portal_router)
app.include_router(checklist_router)
app.include_router(cron_router)
# Buchhaltung, Papierkorb und Zugangsverwaltung sind für Büro-Zugänge gesperrt
# (Rolle „buero"); zentral hier statt in jeder einzelnen Route.
from rechte import nur_inhaber
app.include_router(buchhaltung_router, dependencies=[Depends(nur_inhaber)])
app.include_router(import_router)
app.include_router(fotos_router)
app.include_router(angebot_router)
app.include_router(wissen_admin_router)
app.include_router(wissen_portal_router)
app.include_router(tickets_router)
app.include_router(crm_router)
app.include_router(bakerross_router)
app.include_router(papierkorb_router, dependencies=[Depends(nur_inhaber)])
app.include_router(benachrichtigungen_router)
from routes.vorab import router as vorab_router          # noqa: E402
app.include_router(vorab_router)

# Glocken-Badge (notif_unread) auf allen Admin-Seiten verfügbar machen –
# jede Route hat eine eigene Jinja2Templates-Umgebung, daher zentral registrieren.
from notifications import admin_notif_unread
import routes.admin, routes.crm, routes.buchhaltung, routes.wissen, routes.tickets
import routes.papierkorb, routes.import_jira, routes.angebot, routes.bakerross, routes.benachrichtigungen
import routes.vorab


def _css_version() -> str:
    """Änderungszeit von tailwind.css als Cache-Schlüssel.

    Eine fest verdrahtete Versionsnummer wäre eine Falle: Nach einem Neubau des
    CSS würden Browser tagelang die alte Datei weiterverwenden, weil sich die
    Adresse nicht geändert hat."""
    try:
        pfad = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "static", "css", "tailwind.css")
        return str(int(os.path.getmtime(pfad)))
    except Exception:
        return "1"


def _ist_buero_user(request) -> bool:
    """Jinja-Global: Ist der eingeloggte Admin ein Büro-Zugang? Fehler nie nach oben
    durchreichen – im Zweifel Vollzugriff anzeigen (Sperre greift serverseitig)."""
    try:
        from auth import decode_token
        from database import SessionLocal
        from rechte import ist_buero
        token = request.cookies.get("admin_token")
        payload = decode_token(token) if token else None
        if not payload or payload.get("role") != "admin":
            return False
        db = SessionLocal()
        try:
            return ist_buero(db, payload)
        finally:
            db.close()
    except Exception:
        return False


for _mod in (routes.admin, routes.crm, routes.buchhaltung, routes.wissen, routes.tickets,
             routes.papierkorb, routes.import_jira, routes.angebot, routes.bakerross,
             routes.benachrichtigungen, routes.vorab):
    try:
        _mod.templates.env.globals["notif_unread"] = admin_notif_unread
        # Rolle des eingeloggten Admins für die Oberfläche (Menü, Knöpfe, Konditionen)
        _mod.templates.env.globals["ist_buero_user"] = _ist_buero_user
    except Exception:
        pass

# css_version braucht JEDE Umgebung, die base.html rendert – auch Portal und
# Kunden-Checkliste, sonst bliebe dort der Cache-Schlüssel leer.
import routes.portal, routes.checklist, routes.fotos   # noqa: E402
_CSS_V = _css_version()
for _mod in (routes.admin, routes.crm, routes.buchhaltung, routes.wissen, routes.tickets,
             routes.papierkorb, routes.import_jira, routes.angebot, routes.bakerross,
             routes.benachrichtigungen, routes.portal, routes.checklist, routes.vorab):
    try:
        _mod.templates.env.globals["css_version"] = _CSS_V
    except Exception:
        pass


@app.exception_handler(403)
async def kein_zugriff(request, exc):
    """Freundliche Seite statt roher Fehlermeldung, wenn ein Büro-Zugang einen
    gesperrten Bereich öffnet (Buchhaltung, Papierkorb, Zugänge, Löschen)."""
    from fastapi.responses import HTMLResponse, JSONResponse
    detail = getattr(exc, "detail", "Kein Zugriff")
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"detail": detail}, status_code=403)
    return HTMLResponse(
        "<div style='font-family:system-ui,sans-serif;max-width:34rem;margin:15vh auto;"
        "padding:2rem;text-align:center;color:#1f2937;'>"
        "<div style='font-size:2.5rem;margin-bottom:.5rem;'>🔒</div>"
        "<h1 style='font-size:1.25rem;margin:0 0 .75rem;'>Kein Zugriff</h1>"
        f"<p style='color:#6b7280;line-height:1.6;'>{detail}</p>"
        "<p style='margin-top:1.5rem;'><a href='/admin/dashboard' "
        "style='color:#003864;font-weight:600;'>← Zurück zum Dashboard</a></p></div>",
        status_code=403)


@app.get("/")
def root():
    # In der Demo direkt eingeloggt in die Admin-Ansicht starten (kein Login-Umweg)
    if _demo_on():
        return RedirectResponse("/demo/login/admin")
    return RedirectResponse("/admin/dashboard")


# ── Demo-Umgebung (nur aktiv bei DEMO_MODE) ──────────────────────────────────────

def _demo_on():
    # Sicherheits-Riegel (Review H2): Der Demo-Modus – passwortlose Logins + Daten-Reset –
    # wirkt NIE gegen eine PostgreSQL-DB. Selbst wenn DEMO_MODE versehentlich am Prod-Service
    # (Postgres) gesetzt würde, bleiben alle Demo-Routen inert (404). Die echte Demo läuft
    # bewusst auf SQLite.
    if engine.dialect.name == "postgresql":
        return False
    return bool(get_config().get("demo_mode"))


@app.post("/demo/reset")
def demo_reset():
    """Setzt alle Demo-Daten auf den Ausgangsstand zurück."""
    if not _demo_on():
        raise HTTPException(404)
    from seed_demo import seed_demo_data
    seed_demo_data(reset=True)
    return RedirectResponse("/admin/dashboard?demo_reset=1", status_code=303)


@app.get("/demo/login/admin")
def demo_login_admin():
    """Ein-Klick-Login als Demo-Admin (kein Passwort nötig)."""
    if not _demo_on():
        raise HTTPException(404)
    from auth import create_token, COOKIE_SECURE
    from seed_demo import DEMO_ADMIN_EMAIL
    token = create_token({"role": "admin", "email": DEMO_ADMIN_EMAIL})
    resp = RedirectResponse("/admin/dashboard", status_code=303)
    resp.set_cookie("admin_token", token, httponly=True, secure=COOKIE_SECURE,
                    samesite="lax", max_age=60 * 60 * 8)
    return resp


@app.get("/demo/login/portal")
def demo_login_portal():
    """Ein-Klick-Login als Demo-Dienstleister (Portal-Perspektive)."""
    if not _demo_on():
        raise HTTPException(404)
    from auth import create_token, COOKIE_SECURE
    from seed_demo import DEMO_TEAMER_EMAIL, seed_demo_data
    from models import Dienstleister
    db = SessionLocal()
    try:
        d = db.query(Dienstleister).filter(Dienstleister.email == DEMO_TEAMER_EMAIL).first()
        if not d:
            seed_demo_data()
            d = db.query(Dienstleister).filter(Dienstleister.email == DEMO_TEAMER_EMAIL).first()
        did = d.id if d else 0
    finally:
        db.close()
    token = create_token({"sub": str(did), "role": "dienstleister"}, expires_minutes=60 * 24 * 30)
    resp = RedirectResponse("/portal", status_code=303)
    resp.set_cookie("portal_token", token, httponly=True, secure=COOKIE_SECURE,
                    samesite="lax", max_age=60 * 60 * 24 * 30)
    return resp
