import csv
import io
import secrets
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

from database import get_db
from models import (Verfuegbarkeitsanfrage, Event, Dienstleister, KundeWiedervorlage,
                    Admin, Rechnung, Kunde, ExternerTeamer)
from config import get_config

router = APIRouter(prefix="/cron")

# Render-Server laufen in UTC; alle Datums-/Zeitfenster hier beziehen sich aber auf
# deutsche Ortszeit. Ohne diese Umrechnung verschieben sich Stichtage und Stunden-
# fenster (z. B. „2 h nach Event-Ende") um 1–2 Stunden bzw. über Mitternacht um
# einen Tag. (Review M6)
_BERLIN = ZoneInfo("Europe/Berlin")


def _jetzt() -> datetime:
    """Aktuelle Zeit in deutscher Ortszeit als naives datetime (passend zu den
    ebenfalls naiven „HH:MM"-Event-Zeiten)."""
    return datetime.now(_BERLIN).replace(tzinfo=None)


def _heute() -> date:
    return _jetzt().date()


def _check_secret(request: Request, secret: str = "") -> bool:
    """Cron-Auth: bevorzugt per Header X-Cron-Secret (landet nicht in Server-Logs),
    der Query-Parameter ?secret= bleibt als Fallback für bestehende Aufrufer
    (cron-job.org). Zeitkonstanter Vergleich gegen Timing-Angriffe."""
    cfg = get_config()
    erwartet = cfg.get("cron_secret", "") or ""
    geliefert = request.headers.get("x-cron-secret") or secret or ""
    return bool(erwartet) and secrets.compare_digest(geliefert, erwartet)


def _run_einsatz_erinnerungen(db: Session) -> dict:
    """Erinnert bestätigte Dienstleister 2 Tage vor ihrem Einsatz. Idempotent über
    das Flag einsatz_erinnerung_gesendet."""
    heute = _heute()
    bis = heute + timedelta(days=2)
    # Fenster [heute, heute+2] statt exaktem Stichtag: ein ausgefallener Cron-Tag holt
    # die Erinnerung nach, das Flag verhindert Doppelversand. (Review K1)
    zusagen = db.query(Verfuegbarkeitsanfrage).join(
        Event, Verfuegbarkeitsanfrage.event_id == Event.id).filter(
        Verfuegbarkeitsanfrage.status == "Ja",
        Verfuegbarkeitsanfrage.einsatz_erinnerung_gesendet == False,
        Event.datum >= heute,
        Event.datum <= bis,
    ).all()

    from email_service import send_einsatz_erinnerung
    count = 0
    for a in zusagen:
        try:
            send_einsatz_erinnerung(a.dienstleister, a.event, a)
            a.einsatz_erinnerung_gesendet = True
            db.commit()   # pro Mail committen: ein Absturz mittendrin = kein Doppelversand
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Einsatz-Erinnerung fehlgeschlagen für {a.dienstleister.email}: {e}")
    return {"einsatz_erinnerungen_gesendet": count, "datum": bis.strftime("%d.%m.%Y")}


def _run_teamleiter_infos(db: Session) -> int:
    """Info-Mail an Kunden ~14 Tage vor dem Event (Aykut 26.11.2026, vorher 7) mit dem Teamleiter als Ansprechpartner.
    Nur wenn Teamleiter gesetzt, Kunden-E-Mail vorhanden und noch nicht gesendet."""
    heute = _heute()
    bis = heute + timedelta(days=14)
    # Fenster [heute, heute+14] statt exaktem Stichtag – ein ausgefallener Cron-Tag
    # holt die Info nach; das Flag verhindert Doppelversand. (Review K1)
    events = db.query(Event).filter(
        Event.datum >= heute,
        Event.datum <= bis,
        Event.teamleiter_id != None,            # noqa: E711
        Event.kunde_email != None,              # noqa: E711
        Event.kunde_email != "",
        Event.teamleiter_mail_gesendet == False,
    ).all()

    from email_service import send_teamleiter_info
    count = 0
    for ev in events:
        try:
            send_teamleiter_info(ev)
            ev.teamleiter_mail_gesendet = True
            db.commit()
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Teamleiter-Info-Mail fehlgeschlagen für Event {ev.id}: {e}")
    return count


_APP_BASE = "https://kindsalabim-events.onrender.com"


def _run_bericht_erinnerungen(db: Session) -> int:
    """Erinnert den Teamleiter, den Eventbericht auszufüllen – erstmals ab 2h nach Event-Ende,
    danach alle 3 Tage, bis der Bericht eingereicht ist. Idempotent über bericht_erinnerung_am.
    Hinweis: Der Versandzeitpunkt hängt vom Cron-Takt ab (täglich) – die 2h/3-Tage sind die
    Mindest-Wartezeiten, gesendet wird beim nächsten Cron-Lauf danach."""
    from email_service import send_bericht_erinnerung
    from auth import create_magic_token
    now = _jetzt()
    heute = now.date()
    kandidaten = db.query(Event).filter(
        Event.datum <= heute,
        Event.teamleiter_id != None,            # noqa: E711
        Event.bericht_eingereicht_am == None,   # noqa: E711
        Event.status.notin_(["Abgesagt", "Abgeschlossen"]),
    ).all()
    count = 0
    token_cache: dict[int, str] = {}   # ein Magic-Token je Teamleiter pro Lauf wiederverwenden
    for ev in kandidaten:
        if ev.zaubershow_event:   # reines Zaubershow-Event: kein Eventbericht nötig
            continue
        tl = ev.teamleiter
        if not tl or not tl.email or "@" not in tl.email:
            continue
        # Event-Ende = Datum + Endzeit; Erinnerung erst 2h danach
        try:
            h, m = (ev.endzeit or "23:59").split(":")
            ende = datetime.combine(ev.datum, time(int(h), int(m)))
        except Exception:
            ende = datetime.combine(ev.datum, time(23, 59))
        if now < ende + timedelta(hours=2):
            continue
        # Wiederholung: frühestens 3 Tage nach der letzten Erinnerung
        if ev.bericht_erinnerung_am:
            try:
                if now < datetime.fromisoformat(ev.bericht_erinnerung_am) + timedelta(days=3):
                    continue
            except ValueError:
                pass
        try:
            # Pro Teamleiter nur EINEN Token je Lauf (create_magic_token verwendet einen
            # gültigen Token ohnehin weiter; der Cache spart nur Commits).
            if tl.id not in token_cache:
                token_cache[tl.id] = create_magic_token(tl, db)
            magic_url = f"{_APP_BASE}/portal/auth/{token_cache[tl.id]}?next=/portal/bericht/{ev.id}"
            # Teamgröße bestimmt die Anrede (allein = „Ansprechpartner vor Ort")
            team_groesse = db.query(Verfuegbarkeitsanfrage).filter(
                Verfuegbarkeitsanfrage.event_id == ev.id,
                Verfuegbarkeitsanfrage.status == "Ja").count() + db.query(
                ExternerTeamer).filter(ExternerTeamer.event_id == ev.id).count()
            send_bericht_erinnerung(tl, ev, magic_url, team_groesse)
            ev.bericht_erinnerung_am = now.isoformat(timespec="seconds")
            db.commit()   # pro Event committen: schließt das Doppelversand-Fenster
                          # zwischen 2h-Ping und Tages-Cron (Review M7)
            count += 1
        except Exception as e:
            db.rollback()
            token_cache.pop(tl.id, None)   # Token wurde evtl. nicht persistiert
            print(f"Bericht-Erinnerung fehlgeschlagen für Event {ev.id}: {e}")
    return count


def _run_material_abhol_erinnerungen(db: Session) -> int:
    """3 Tage vor dem Event: erinnert den zugeteilten Logistiker, das Material abzuholen/mitzunehmen.
    Nur wenn Materialmitnahme nötig + Logistiker gesetzt + Logistiker hat E-Mail + noch nicht erinnert."""
    heute = _heute()
    bis = heute + timedelta(days=3)
    # Fenster [heute, heute+3] statt exaktem Stichtag; Flag verhindert Doppelversand. (Review K1)
    events = db.query(Event).filter(
        Event.datum >= heute,
        Event.datum <= bis,
        Event.material_mitnahme == True,                     # noqa: E712
        Event.logistiker_id != None,                          # noqa: E711
        Event.material_abhol_erinnerung_gesendet == False,    # noqa: E712
        Event.status.notin_(["Abgesagt", "Abgeschlossen"]),
    ).all()
    from email_service import send_material_abhol_erinnerung
    count = 0
    for ev in events:
        log = ev.logistiker
        if not log or not log.email or "@" not in log.email:
            continue
        a = db.query(Verfuegbarkeitsanfrage).filter(
            Verfuegbarkeitsanfrage.event_id == ev.id,
            Verfuegbarkeitsanfrage.dienstleister_id == ev.logistiker_id).first()
        transport = a.logistik_transport if a else ""
        try:
            send_material_abhol_erinnerung(ev, log, transport)
            ev.material_abhol_erinnerung_gesendet = True
            db.commit()
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Material-Abhol-Erinnerung fehlgeschlagen für Event {ev.id}: {e}")
    return count


def _run_abgelaufene_anfragen(db: Session) -> int:
    """Markiert offene Verfügbarkeitsanfragen, deren Frist abgelaufen ist, als „Abgelaufen"
    und benachrichtigt das Büro (Glocke, eine Meldung je Event) zum Nachbesetzen.

    Nur für kommende, nicht abgesagte/abgeschlossene Events – vergangene Events brauchen keine
    Nachbesetzung mehr. Die Soft-Frist bleibt: der Dienstleister sieht die Anfrage im Portal
    weiter und kann verspätet antworten (das setzt den Status dann auf Ja/Nein). Idempotent –
    einmal als „Abgelaufen" markierte Anfragen werden nicht erneut gefunden."""
    today = _heute()
    abgelaufen = db.query(Verfuegbarkeitsanfrage).join(
        Event, Verfuegbarkeitsanfrage.event_id == Event.id).filter(
        Verfuegbarkeitsanfrage.status == "Ausstehend",
        Verfuegbarkeitsanfrage.frist_datum != None,   # noqa: E711
        Verfuegbarkeitsanfrage.frist_datum < today,
        Event.datum >= today,
        Event.status.notin_(["Abgesagt", "Abgeschlossen"]),
    ).all()
    if not abgelaufen:
        return 0

    pro_event: dict[int, int] = {}
    for a in abgelaufen:
        a.status = "Abgelaufen"
        pro_event[a.event_id] = pro_event.get(a.event_id, 0) + 1

    from notifications import notify
    from routes.admin import vorschlag_ersatz, ersatz_label
    for eid, n in pro_event.items():
        ev = db.get(Event, eid)
        datum = ev.datum.strftime("%d.%m.%Y") if ev and ev.datum else ""
        anlass = (ev.anlass if ev else "") or "Event"
        wort = "Anfrage" if n == 1 else "Anfragen"
        v = vorschlag_ersatz(ev, db)
        vorschlag = f" Vorschlag zum Nachbesetzen: {ersatz_label(v)}." if v else ""
        notify(db, "anfrage_abgelaufen",
               f"{n} {wort} abgelaufen: {anlass}",
               f"{n} Verfügbarkeitsanfrage(n) für {anlass} am {datum} sind ohne Antwort "
               f"abgelaufen – bitte nachbesetzen.{vorschlag}",
               f"/admin/events/{eid}", marke=(ev.marke if ev else None))
    db.commit()

    # Abgelaufene Fristen geben Plätze frei → Wartende (verspätete Zusagen) nachrücken
    from besetzung import warteliste_nachruecken
    for eid in pro_event:
        ev = db.get(Event, eid)
        if not ev:
            continue
        for rolle in ("Teamer", "Künstler"):
            try:
                warteliste_nachruecken(db, ev, rolle)
            except Exception as e:
                db.rollback()
                print(f"Warteliste-Nachrücken fehlgeschlagen (Event {eid}/{rolle}): {e}")
    return len(abgelaufen)


def _run_reservierung_farben(db: Session) -> int:
    """Färbt den Google-Kalender-Block abgelaufener Reservierungen um (Anthrazit →
    Flamingo). Die Farbe selbst bestimmt calendar_service._reservierung_body anhand
    der Frist; hier wird nur der Re-Sync angestoßen. Idempotent über das Flag
    kalender_abgelaufen_markiert – es wird erst gesetzt, wenn der Kalender-Update
    wirklich durchging (sonst nächster Lauf)."""
    from models import Reservierung
    import calendar_service
    heute = _heute()
    faellig = db.query(Reservierung).filter(
        Reservierung.frist != None,                          # noqa: E711
        Reservierung.frist < heute,
        Reservierung.kalender_event_id != None,              # noqa: E711
        Reservierung.kalender_abgelaufen_markiert == False,  # noqa: E712
    ).all()
    from notifications import notify
    from reservierung_abgleich import passendes_event
    count = 0
    for r in faellig:
        # Schon als Event gebucht (nur nie umgewandelt)? Dann nicht pink färben,
        # sondern einmalig darauf hinweisen – Auflösen per Klick auf der Event-Seite.
        ev = passendes_event(db, r)
        if ev:
            notify(db, "reservierung_doppelt",
                   f"Reservierung noch offen: {r.kunde_firma}",
                   f"Für {r.kunde_firma} am {r.datum.strftime('%d.%m.%Y')} gibt es schon ein "
                   f"gebuchtes Event – die Reservierung steht aber noch zusätzlich im Kalender. "
                   f"Auf der Event-Seite mit einem Klick auflösen.",
                   f"/admin/events/{ev.id}", marke=r.marke)
            r.kalender_abgelaufen_markiert = True
            db.commit()
            continue
        if calendar_service.sync_reservierung_async(r.id):
            r.kalender_abgelaufen_markiert = True
            # Der Termin bleibt bewusst „Beschäftigt“: Der Assistent legt Anfragen auf eine
            # abgelaufene Reservierung Aykut vor, statt zu- oder abzusagen, und muss den
            # Eintrag dafür sehen (Aykut 23.10.2026). Die Glocke ist nur der Hinweis.
            # Nur frisch abgelaufene melden: ein späteres Bearbeiten setzt das Flag zurück
            # und soll keine alte Meldung wiederholen.
            if r.frist >= heute - timedelta(days=3):
                notify(db, "reservierung_abgelaufen",
                       f"Reservierung abgelaufen: {r.kunde_firma}",
                       f"Die Reservierung für {r.kunde_firma} am {r.datum.strftime('%d.%m.%Y')} "
                       f"ist seit dem {r.frist.strftime('%d.%m.%Y')} abgelaufen. Der Termin bleibt "
                       f"im Kalender belegt. Frist verlängern, wenn der Kunde noch will, sonst "
                       f"freigeben.", "/admin/reservierungen", marke=r.marke)
            db.commit()
            count += 1
    return count


def _run_rechnung_erinnerungen(db: Session) -> int:
    """Zwei Rechnungs-Erinnerungen (Glocke + Mail via notify, je Event einmalig):
    1. Vorkasse: Privatkunden-Events → 14 Tage vor dem Event die Rechnung verschicken.
    2. Rechnungsadresse: nach dem Event, wenn das CRM-Profil eine separate
       Rechnungs-Mailadresse hat und die Rechnung noch nicht gestellt ist."""
    from notifications import notify
    heute = _heute()
    count = 0

    # 1. Vorkasse (Fenster [heute, heute+14], Flag verhindert Doppelversand)
    vorkasse = db.query(Event).filter(
        Event.privatkunde == True,                 # noqa: E712
        Event.vorkasse_erinnert == False,          # noqa: E712
        Event.rechnung_gestellt == False,          # noqa: E712
        Event.datum >= heute,
        Event.datum <= heute + timedelta(days=14),
        Event.status.notin_(["Abgesagt"]),
    ).all()
    for ev in vorkasse:
        try:
            notify(db, "rechnung_erinnerung",
                   f"Vorkasse-Rechnung senden: {ev.kunde_firma or ev.anlass or 'Event'}",
                   f"Privatkunde: Die Rechnung für {ev.anlass or 'das Event'} am "
                   f"{ev.datum.strftime('%d.%m.%Y')} soll 14 Tage vorher verschickt werden "
                   f"(Vorkasse). Empfänger: {ev.kunde_email or 'keine E-Mail hinterlegt'}.",
                   f"/admin/events/{ev.id}", marke=ev.marke)
            ev.vorkasse_erinnert = True
            db.commit()
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Vorkasse-Erinnerung fehlgeschlagen (Event {ev.id}): {e}")

    # 2. Abweichende Rechnungs-Angaben (nach dem Event): Mailadresse aus dem CRM-Profil
    #    bzw. der Kunden-Checkliste – und/oder abweichende Firmierung/Adresse aus der
    #    Checkliste („Für die Rechnung"). Beugt nachträglichen Adress-Korrekturen vor.
    kandidaten = db.query(Event).filter(
        Event.datum < heute,
        Event.rechnung_mail_erinnert == False,     # noqa: E712
        Event.rechnung_gestellt == False,          # noqa: E712
        Event.status.notin_(["Abgesagt"]),
    ).all()
    for ev in kandidaten:
        mail = ((ev.kunde.rechnung_email if ev.kunde else None)
                or getattr(ev, "cl_rechnung_email", None) or "").strip()
        anschrift = ", ".join(x for x in (
            (ev.cl_rechnung_firma or "").strip(),
            (ev.cl_rechnung_strasse or "").strip(),
            (ev.cl_rechnung_plz_ort or "").strip()) if x)
        format_ = ((ev.kunde.erechnung if ev.kunde else None)
                   or getattr(ev, "cl_erechnung", None) or "").strip()
        leitweg = ((ev.kunde.leitweg_id if ev.kunde else None)
                   or getattr(ev, "cl_leitweg_id", None) or "").strip()
        if not mail and not anschrift and not format_ and not leitweg:
            continue
        teile = []
        if anschrift:
            teile.append(f"Rechnungsempfänger laut Kunde: {anschrift}.")
        if mail:
            teile.append(f"Versand an die Mailadresse {mail}.")
        if format_:
            teile.append(f"Als E-Rechnung im Format {format_} erstellen.")
        if leitweg:
            teile.append(f"Leitweg-ID: {leitweg}.")
        try:
            notify(db, "rechnung_erinnerung",
                   f"Rechnung mit speziellen Angaben: {ev.kunde_firma or ev.anlass or 'Event'}",
                   f"Erinnerung zur Rechnung von {ev.kunde_firma or 'diesem Kunden'} "
                   f"({ev.anlass or 'Event'} am {ev.datum.strftime('%d.%m.%Y')}): "
                   + " ".join(teile),
                   f"/admin/events/{ev.id}", marke=ev.marke)
            ev.rechnung_mail_erinnert = True
            db.commit()
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Rechnungsadress-Erinnerung fehlgeschlagen (Event {ev.id}): {e}")
    return count


def _run_reservierungen_aufraeumen(db: Session) -> int:
    """Löscht Reservierungen aus der App, deren reservierter Termin verstrichen ist
    (ab dem Folgetag). Der Google-Kalender-Block bleibt bewusst stehen – nur die
    App-Liste wird aufgeräumt."""
    from models import Reservierung
    heute = _heute()
    from routes.vorab import reservierung_abschliessen
    alte = db.query(Reservierung).filter(Reservierung.datum < heute).all()
    for r in alte:
        reservierung_abschliessen(db, r.id, gebucht=False)   # Verknüpfung lösen
        db.delete(r)
    db.commit()
    return len(alte)


def _run_ueberfaellige_rechnungen(db: Session) -> int:
    """Meldet unbezahlte Rechnungen, deren Zahlungsziel (14 Werktage nach Rechnungs-
    datum) abgelaufen ist – Glocke + Admin-Mail via notify(). Wiederholt sich alle
    7 Tage (ueberfaellig_erinnert_am = Datum der letzten Meldung), bis die Rechnung
    als bezahlt markiert ist."""
    from choices import rechnung_faellig_am, de_euro, ZAHLUNGSZIEL_WERKTAGE
    from notifications import notify
    heute = _heute()
    offene = db.query(Rechnung).filter(
        Rechnung.bezahlt == False,                    # noqa: E712
        Rechnung.datum != None,                       # noqa: E711
    ).all()
    count = 0
    for r in offene:
        faellig = rechnung_faellig_am(r)
        if not faellig or heute <= faellig:
            continue
        if r.ueberfaellig_erinnert_am:
            try:
                if heute < date.fromisoformat(r.ueberfaellig_erinnert_am) + timedelta(days=7):
                    continue
            except ValueError:
                pass   # kaputter Wert → lieber erinnern als nie wieder
        try:
            notify(db, "rechnung_ueberfaellig",
                   f"Rechnung überfällig: {r.rgnr or 'ohne Nr.'} – {r.kunde or 'unbekannt'}",
                   f"Rechnung vom {r.datum.strftime('%d.%m.%Y')} über {de_euro(r.brutto)} € "
                   f"brutto war am {faellig.strftime('%d.%m.%Y')} fällig "
                   f"({ZAHLUNGSZIEL_WERKTAGE} Werktage) und ist noch nicht als bezahlt markiert. "
                   f"Diese Erinnerung wiederholt sich wöchentlich, bis die Rechnung in der "
                   f"Buchhaltung als bezahlt markiert ist.",
                   "/admin/buchhaltung", marke=r.marke)
            r.ueberfaellig_erinnert_am = heute.isoformat()
            db.commit()   # pro Rechnung committen: kein Doppelversand bei Absturz
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Überfällig-Meldung fehlgeschlagen für Rechnung {r.id}: {e}")
    return count


def _run_gewerbeschein_erinnerungen(db: Session) -> int:
    """Erinnert Dienstleister wöchentlich per Mail an den fehlenden Gewerbeschein.
    Die Uhr startet mit der Portal-Einladung (gewerbeschein_erinnert_am wird dort
    gesetzt); hochgeladen oder vom Admin als „liegt vor" markiert = Schluss.
    Bestandsdienstleister sind per Migrations-Backfill ausgenommen."""
    from email_service import send_gewerbeschein_erinnerung
    heute = _heute()
    base_url = "https://kindsalabim-events.onrender.com"
    kandidaten = db.query(Dienstleister).filter(
        Dienstleister.aktiv == True,                        # noqa: E712
        Dienstleister.gewerbeschein_vorliegt == False,      # noqa: E712
        Dienstleister.gewerbeschein_r2_key == None,         # noqa: E711
        Dienstleister.gewerbeschein_erinnert_am != None,    # noqa: E711
    ).all()
    count = 0
    for d in kandidaten:
        if heute < d.gewerbeschein_erinnert_am + timedelta(days=7):
            continue
        try:
            send_gewerbeschein_erinnerung(d, base_url)
            d.gewerbeschein_erinnert_am = heute
            db.commit()   # pro Mail committen: kein Doppelversand bei Absturz
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Gewerbeschein-Erinnerung fehlgeschlagen für {d.email}: {e}")
    return count


def _run_scoring_erinnerungen(db: Session) -> int:
    """Jahres-Erinnerung: Scheinselbstständigkeits-Scoring aktualisieren.
    Eine Sammel-Glocke für alle aktiven Dienstleister, deren Bewertung älter als
    ein Jahr ist; wiederholt sich frühestens nach 30 Tagen (scoring_erinnert_am)."""
    from notifications import notify
    heute = _heute()
    kandidaten = db.query(Dienstleister).filter(
        Dienstleister.aktiv == True,                 # noqa: E712
        Dienstleister.scoring_datum != None,         # noqa: E711
    ).all()
    faellig = []
    for d in kandidaten:
        try:
            alter = (heute - date.fromisoformat(d.scoring_datum)).days
        except (ValueError, TypeError):
            alter = 9999   # kaputter Wert → lieber erinnern
        if alter < 365:
            continue
        if d.scoring_erinnert_am and heute < d.scoring_erinnert_am + timedelta(days=30):
            continue
        faellig.append(d)
    if not faellig:
        return 0
    namen = ", ".join(f"{d.vorname} {d.nachname}" for d in faellig[:10])
    if len(faellig) > 10:
        namen += f" und {len(faellig) - 10} weitere"
    notify(db, "dl_unterlagen",
           f"Status-Scoring aktualisieren ({len(faellig)})",
           f"Das Scheinselbstständigkeits-Scoring ist älter als ein Jahr bei: {namen}. "
           f"Bitte in der jeweiligen Dienstleisterkarte kurz neu bewerten (~2 Min.).",
           "/admin/dienstleister")
    for d in faellig:
        d.scoring_erinnert_am = heute
    db.commit()
    return len(faellig)


def _run_geburtstage(db: Session) -> int:
    """Glocke am Geburtstag aktiver Dienstleister – eine Sammelmeldung pro Tag.
    geburtstag_erinnert_am verhindert eine zweite Meldung, wenn der Cron am selben
    Tag mehrfach läuft; im nächsten Jahr liegt das Datum wieder in der Vergangenheit."""
    from notifications import notify
    heute = _heute()
    kinder = [d for d in db.query(Dienstleister).filter(
                  Dienstleister.aktiv == True,          # noqa: E712
                  Dienstleister.geburtsdatum != None,   # noqa: E711
              ).all()
              if (d.geburtsdatum.month, d.geburtsdatum.day) == (heute.month, heute.day)
              and d.geburtstag_erinnert_am != heute]
    if not kinder:
        return 0
    namen = ", ".join(f"{d.vorname} {d.nachname} ({d.alter})" for d in kinder)
    notify(db, "geburtstag",
           f"🎂 Geburtstag heute: {kinder[0].vorname} {kinder[0].nachname}"
           + (f" +{len(kinder) - 1}" if len(kinder) > 1 else ""),
           f"Heute hat Geburtstag: {namen}. Vielleicht kurz gratulieren?",
           f"/admin/dienstleister/{kinder[0].id}")
    for d in kinder:
        d.geburtstag_erinnert_am = heute
    db.commit()
    return len(kinder)


KUNDENSCHUTZ_VORLAUF_TAGE = 30


def _run_kundenschutz_ablauf(db: Session) -> int:
    """Glocke, wenn eine befristete Sperre (Kundenschutz) in 30 Tagen endet: Zeit, um zu
    prüfen, ob der Agenturvertrag verlängert wurde. Eine Sammelmeldung; jede Sperre
    meldet sich je Datum nur einmal (ein neues Datum setzt den Merker zurück)."""
    from models import VertriebSperre
    from notifications import notify
    heute = _heute()
    grenze = heute + timedelta(days=KUNDENSCHUTZ_VORLAUF_TAGE)
    faellig = db.query(VertriebSperre).filter(
        VertriebSperre.gilt_bis != None,                 # noqa: E711
        VertriebSperre.gilt_bis >= heute,
        VertriebSperre.gilt_bis <= grenze,
        VertriebSperre.ablauf_erinnert_am == None,       # noqa: E711
    ).order_by(VertriebSperre.gilt_bis).all()
    if not faellig:
        return 0
    namen = ", ".join(f"{s.anzeige or s.wert} (bis {s.gilt_bis.strftime('%d.%m.%Y')})"
                      for s in faellig)
    erster = faellig[0].anzeige or faellig[0].wert
    notify(db, "kundenschutz_endet",
           f"Kundenschutz endet bald: {erster}" + (f" +{len(faellig) - 1}" if len(faellig) > 1 else ""),
           f"Diese Sperren laufen ab: {namen}. Danach darf die Akquise sie wieder anschreiben. "
           "Wurde der Vertrag verlängert, trag die Sperre in der Sperrliste mit dem neuen "
           "Datum noch einmal ein.",
           "/admin/crm/akquise")
    for s in faellig:
        s.ablauf_erinnert_am = heute
    db.commit()
    return len(faellig)


@router.get("/erinnerung")
def send_erinnerungen(request: Request, secret: str = "", db: Session = Depends(get_db)):
    """Wird täglich von Render Cron aufgerufen. Sendet Erinnerungen 24h vor Fristablauf."""
    if not _check_secret(request, secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    today = _heute()
    morgen = today + timedelta(days=1)

    # Frist-Erinnerung 24h vorher; „<= morgen" statt „== morgen", damit ein ausgefallener
    # Cron-Tag nicht bedeutet, dass die Erinnerung nie rausgeht. Flag verhindert Doppel-
    # versand; abgelaufene Anfragen wechseln später den Status und fallen aus dem Filter. (K1)
    offene = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.status == "Ausstehend",
        Verfuegbarkeitsanfrage.frist_datum != None,   # noqa: E711
        Verfuegbarkeitsanfrage.frist_datum <= morgen,
        Verfuegbarkeitsanfrage.erinnerung_gesendet == False
    ).all()

    from email_service import send_erinnerung
    from besetzung import windhund_voll
    count = 0
    for a in offene:
        if windhund_voll(db, a):
            continue   # Windhund-Runde schon besetzt – keine Erinnerung an einen vergebenen Job
        try:
            send_erinnerung(a.dienstleister, a.event)
            a.erinnerung_gesendet = True
            db.commit()
            count += 1
        except Exception as e:
            db.rollback()
            print(f"Erinnerung fehlgeschlagen für {a.dienstleister.email}: {e}")

    # Material-Bestell-Erinnerung: bis 3 Wochen vor Event, wenn eine Bestellung nötig ist
    # (Event.bestellung_noetig: Mitnahme angehakt, Material-Aktion gebucht oder Hand-Schalter)
    # und noch nicht bestellt. Fenster + eigenes Flag (material_erinnerung_gesendet) statt
    # exaktem Stichtag ohne Flag – sonst Doppelversand bei Doppel-Aufruf bzw. Totalausfall
    # bei Cron-Lücke. (Review K2)
    in_3_wochen = today + timedelta(weeks=3)
    material_events = [ev for ev in db.query(Event).filter(
        Event.datum >= today,
        Event.datum <= in_3_wochen,
        Event.material_bestellt == False,
        Event.material_erinnerung_gesendet == False,
        Event.status.notin_(["Abgesagt", "Abgeschlossen"]),
    ).all() if ev.bestellung_noetig]
    material_count = 0
    from email_service import send_material_erinnerung
    cfg = get_config()
    for ev in material_events:
        try:
            send_material_erinnerung(ev, cfg["admin_email"])
            ev.material_erinnerung_gesendet = True
            db.commit()
            material_count += 1
        except Exception as e:
            db.rollback()
            print(f"Material-Erinnerung fehlgeschlagen: {e}")

    # CRM-Wiedervorlagen: tägliche Sammel-Erinnerung an alle aktiven Admins
    faellige_wv = db.query(KundeWiedervorlage).filter(
        KundeWiedervorlage.erledigt == False,
        KundeWiedervorlage.faellig != None,
        KundeWiedervorlage.faellig <= today,
    ).order_by(KundeWiedervorlage.faellig).all()
    wv_mails = 0
    if faellige_wv:
        # Jeder Admin bekommt nur die Wiedervorlagen der Marken, die er sehen will
        # (Kunden-Marke entscheidet; ohne Kundenprofil gilt sie als markenneutral).
        from email_service import send_wiedervorlage_digest
        from marken import normalisieren, passt
        admins = db.query(Admin).filter(Admin.aktiv == True).all()   # noqa: E712
        for ad in admins:
            f = normalisieren(ad.marken_filter)
            eigene = [w for w in faellige_wv
                      if passt(w.kunde.marke if w.kunde else None, f)]
            if not eigene:
                continue
            try:
                send_wiedervorlage_digest(ad.email, eigene, today)
                wv_mails += 1
            except Exception as e:
                print(f"Wiedervorlage-Digest fehlgeschlagen für {ad.email}: {e}")

    # Einsatz-Erinnerung (2 Tage vorher) – läuft im selben täglichen Cron mit,
    # da der separate Render-Cron nie angelegt wurde.
    einsatz = _run_einsatz_erinnerungen(db)

    # Teamleiter-Info-Mail an Kunden (14 Tage vorher)
    teamleiter_mails = _run_teamleiter_infos(db)

    # Bericht-Erinnerung an Teamleiter (ab 2h nach Event-Ende, dann alle 3 Tage)
    bericht_erinnerungen = _run_bericht_erinnerungen(db)

    # Material-Abhol-Erinnerung an den Logistiker (3 Tage vorher)
    material_abhol = _run_material_abhol_erinnerungen(db)

    # Abgelaufene Anfragen markieren + Büro zum Nachbesetzen benachrichtigen
    abgelaufene_anfragen = _run_abgelaufene_anfragen(db)

    # Unbezahlte Rechnungen nach Zahlungsziel (14 Werktage) melden
    rechnungen_ueberfaellig = _run_ueberfaellige_rechnungen(db)

    # Rechnungs-Erinnerungen: Vorkasse (Privatkunde, 14 Tage vorher) + spezielle
    # Rechnungs-Mailadresse aus dem CRM-Profil (nach dem Event)
    rechnung_erinnerungen = _run_rechnung_erinnerungen(db)

    # Reservierungen mit verstrichenem Termin aus der App löschen (Kalender bleibt),
    # danach abgelaufene Fristen im Google-Kalender umfärben (Anthrazit → Flamingo)
    reservierungen_geloescht = _run_reservierungen_aufraeumen(db)
    reservierung_farben = _run_reservierung_farben(db)

    # Vorab-Check: jemand hält den Tag frei und wartet auf unsere Rückmeldung
    from routes.vorab import offene_rueckmeldungen_melden
    vorab_wartet = offene_rueckmeldungen_melden(db)

    # Wöchentliche Gewerbeschein-Erinnerung an neue Dienstleister
    gewerbeschein_erinnerungen = _run_gewerbeschein_erinnerungen(db)

    # Jahres-Erinnerung: Scheinselbstständigkeits-Scoring aktualisieren
    scoring_erinnerungen = _run_scoring_erinnerungen(db)

    # Geburtstage des Tages
    geburtstage = _run_geburtstage(db)

    # Kundenschutz-Sperren, die in 30 Tagen enden
    kundenschutz = _run_kundenschutz_ablauf(db)

    # Baker-Ross-Katalog wöchentlich (montags) aus der Sitemap auffrischen.
    katalog = "übersprungen"
    if today.weekday() == 0:
        try:
            from ingest_bakerross import ingest_catalog
            katalog = ingest_catalog(db)
        except Exception as e:
            katalog = f"fehlgeschlagen: {e}"

    return JSONResponse({"erinnerungen_gesendet": count, "material_erinnerungen": material_count,
                         "wiedervorlage_mails": wv_mails,
                         "einsatz_erinnerungen": einsatz["einsatz_erinnerungen_gesendet"],
                         "teamleiter_mails": teamleiter_mails,
                         "bericht_erinnerungen": bericht_erinnerungen,
                         "material_abhol_erinnerungen": material_abhol,
                         "abgelaufene_anfragen": abgelaufene_anfragen,
                         "rechnungen_ueberfaellig": rechnungen_ueberfaellig,
                         "rechnung_erinnerungen": rechnung_erinnerungen,
                         "reservierungen_umgefaerbt": reservierung_farben,
                         "reservierungen_geloescht": reservierungen_geloescht,
                         "vorab_wartet": vorab_wartet,
                         "gewerbeschein_erinnerungen": gewerbeschein_erinnerungen,
                         "scoring_erinnerungen": scoring_erinnerungen,
                         "geburtstage": geburtstage,
                         "kundenschutz_endet": kundenschutz,
                         "bakerross_katalog": katalog,
                         "datum": morgen.strftime("%d.%m.%Y")})


@router.get("/einsatz-erinnerung")
def send_einsatz_erinnerungen(request: Request, secret: str = "", db: Session = Depends(get_db)):
    """Manuell/separat auslösbar. Erinnert bestätigte Dienstleister 2 Tage vor ihrem
    Einsatz. (Läuft regulär im täglichen /cron/erinnerung mit.)"""
    if not _check_secret(request, secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(_run_einsatz_erinnerungen(db))


def _liste_anstossen(db: Session, background_tasks: BackgroundTasks):
    """Nächstes Paket der Recherche-Liste starten, falls diese Woche noch dran.
    Ein Fehler hier darf den eigentlichen Cron-Zweck nie kippen."""
    try:
        import recherche
        auftrag = recherche.liste_tick(db)   # Serverzeit, siehe _liste_aufraeumen
        if auftrag:
            background_tasks.add_task(recherche.auftrag_ausfuehren, auftrag.id)
            return auftrag.id
    except Exception as e:
        db.rollback()
        print(f"[RECHERCHE-LISTE] Anstoß fehlgeschlagen: {e}")
    return None


@router.get("/bericht-erinnerung")
def send_bericht_erinnerungen(request: Request, background_tasks: BackgroundTasks,
                              secret: str = "", db: Session = Depends(get_db)):
    """Schlanker, zeitkritischer Endpunkt – NUR die Bericht-Erinnerung an den Teamleiter.
    Gedacht für einen häufigen Ping (z. B. stündlich via cron-job.org), damit die
    Erinnerung noch am selben Abend rausgeht. Idempotent (2h-Sperre + 3-Tage-Takt),
    läuft zusätzlich im täglichen /cron/erinnerung als Fallback.

    Derselbe Ping stößt die Recherche-Liste an (drei Pakete pro Woche ab Montagmorgen),
    damit Aykut dafür keinen eigenen Cron anlegen muss (14.10.2026)."""
    if not _check_secret(request, secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    anzahl = _run_bericht_erinnerungen(db)
    return JSONResponse({"bericht_erinnerungen": anzahl,
                         "recherche_liste": _liste_anstossen(db, background_tasks)})


@router.get("/recherche-nachschub")
def recherche_nachschub(request: Request, background_tasks: BackgroundTasks,
                        secret: str = "", db: Session = Depends(get_db)):
    """Füllt den Akquise-Vorrat auf, wenn er unter die Grenze fällt (einmal täglich
    reicht). Der Lauf selbst läuft im Hintergrund weiter, damit der Cron nicht in
    einen Timeout läuft. Ohne hinterlegten Dauerauftrag passiert nichts, und es wird
    nie ein zweiter Lauf angelegt, solange einer offen ist."""
    if not _check_secret(request, secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    import recherche
    listen_auftrag = _liste_anstossen(db, background_tasks)
    if listen_auftrag:
        return JSONResponse({"gestartet": True, "auftrag_id": listen_auftrag})
    auftrag = recherche.nachschub_pruefen(db)
    if not auftrag:
        return JSONResponse({"gestartet": False, "offen": recherche.offene_leads(db)})
    background_tasks.add_task(recherche.auftrag_ausfuehren, auftrag.id)
    return JSONResponse({"gestartet": True, "auftrag_id": auftrag.id})


# Spalten, die NIE ins Backup-CSV dürfen: aktive Login-Geheimnisse. Ein Magic-Token
# ist 36 h ein gültiger Portal-Login, checklist_token öffnet die Kunden-Checkliste –
# beides würde in einer weiterleitbaren E-Mail landen. (Roadmap-Review H1)
_CSV_GEHEIM = {"magic_token", "magic_token_expires", "checklist_token",
               "password_hash", "reset_token", "reset_token_expires"}


def _model_to_csv(rows, model) -> bytes:
    """Exportiert alle Zeilen eines Modells als CSV (; getrennt, UTF-8 mit BOM für Excel).
    Login-Geheimnisse (_CSV_GEHEIM) werden ausgelassen."""
    cols = [c.name for c in model.__table__.columns if c.name not in _CSV_GEHEIM]
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(cols)
    for r in rows:
        writer.writerow([getattr(r, c) for c in cols])
    return buf.getvalue().encode("utf-8-sig")


@router.post("/backup")
def send_backup(request: Request, secret: str = "", db: Session = Depends(get_db)):
    """Wird wöchentlich (montags) von Render Cron aufgerufen. Schickt einen CSV-Export
    der wichtigsten Tabellen (Events, Dienstleister, Rechnungen, Kunden) als E-Mail-
    Anhang an den Admin – menschenlesbares Off-Platform-Notfall-Backup."""
    if not _check_secret(request, secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    datum = _heute().strftime("%Y-%m-%d")
    # (Beschriftung, Dateiname-Präfix, Modell) – so lässt sich die Liste leicht erweitern.
    export = [
        ("Events",        "events",        Event),
        ("Dienstleister", "dienstleister", Dienstleister),
        ("Rechnungen",    "rechnungen",    Rechnung),
        ("Kunden",        "kunden",        Kunde),
    ]
    attachments, counts = [], {}
    for label, praefix, modell in export:
        zeilen = db.query(modell).all()
        attachments.append((f"{praefix}_{datum}.csv", _model_to_csv(zeilen, modell)))
        counts[label] = len(zeilen)

    from email_service import send_backup
    try:
        send_backup(attachments, counts)
    except Exception as e:
        print(f"Backup-E-Mail fehlgeschlagen: {e}")
        return JSONResponse({"status": "error", "detail": str(e)}, status_code=500)

    return JSONResponse({"status": "ok", **counts})
