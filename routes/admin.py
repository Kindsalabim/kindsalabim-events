from fastapi import APIRouter, Request, Depends, Form, HTTPException, BackgroundTasks, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload
from datetime import datetime, date, timedelta
import calendar as _calendar
import re
from typing import Optional

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember"]

from sqlalchemy import func, or_
from database import get_db, SessionLocal
from models import Event, Dienstleister, Verfuegbarkeitsanfrage, EventDatei, Admin, Kunde, DienstleisterSperrzeit, Reservierung, ExternerTeamer
import secrets
from routes.fotos import generate_presigned_url, download_file
from auth import (get_admin_user, admin_sitzung_gueltig, verify_password, hash_password, create_token,
                  decode_token, COOKIE_SECURE)
from config import get_config
from distance import rank_contractors, get_coords_for_address, get_coords_for_dienstleister
from email_service import send_verfuegbarkeitsanfrage, send_briefing, send_serie_anfrage, ANFRAGE_FRIST_TAGE
from choices import (ZEITEN, de_date, de_month, de_month_long, de_euro,
                     benoetigte_sparten, kuenstler_passt, weitere_ap_liste,
                     weitere_ap_json)
from validation import validate_event_form, validate_dienstleister_form, parse_geburtsdatum
from rechte import nur_inhaber, ist_buero
from routes.vorab import offene_checks

router = APIRouter(prefix="/admin")
templates = Jinja2Templates(directory="templates")

# Cache für AB-Budget-Vorschläge: {(r2_key, aktionen): [vorschlaege]} – erspart den
# R2-Download + PDF-Parse bei jedem Event-Seitenaufruf (Speicher! Neustart leert ihn;
# eine neue AB-Datei bekommt einen neuen r2_key und damit automatisch einen neuen Eintrag).
_AB_BUDGET_CACHE: dict = {}
templates.env.filters["de_date"] = de_date
templates.env.filters["de_month"] = de_month
templates.env.filters["de_month_long"] = de_month_long
templates.env.filters["de_euro"] = de_euro
templates.env.globals["zeiten"] = ZEITEN
from choices import SPARTEN, SPARTE_ICON          # noqa: E402  (Künstler-Sparten, mehrfach wählbar)
from choices import einsatzzeit_text              # noqa: E402  (eigene Aktionszeit je Anfrage)
templates.env.globals["einsatzzeit_text"] = einsatzzeit_text
templates.env.globals["sparten"] = SPARTEN
templates.env.globals["sparte_icon"] = SPARTE_ICON
import ankunft as _ankunft
templates.env.globals["ankunft_anzeige"] = _ankunft.ankunft_anzeige
import veranstaltungsort as _veranstaltungsort
templates.env.globals["veranstaltungsort_anschrift"] = _veranstaltungsort.anschrift
templates.env.globals["treffpunkt_anzeige"] = _ankunft.treffpunkt_anzeige
templates.env.globals["weitere_ap_liste"] = weitere_ap_liste

# Ab wie vielen Tagen vor dem Event ein noch nicht verschicktes Briefing auf der
# Event-Karte angemahnt wird (mit Aykut abgestimmt, 08.09.2026).
BRIEFING_HINWEIS_TAGE = 7

# Gebuchte Aktionen – gruppiert fürs Formular (Reihenfolge = Anzeige-Reihenfolge).
# Gruppe 1 = die Aktionen, für die wir Künstler brauchen.
PRODUKTE_GRUPPEN = [
    ("Künstler-Aktionen", [
        "Zaubershow", "Zaubershow + Ballonmodellage", "Kinderschminken",
        "Airbrush-Tattoos", "Ballonmodellage", "Walkact", "Zauberworkshop",
        "Mini-Workshop"]),
    ("Weitere Aktionen", [
        "Glitzertattoos", "Spieleland", "Mitmachzirkus", "Mini Mitmachzirkus",
        "Bastelaktion", "Bunter Bastelspaß", "Fotoaktion", "Buttonmaschine",
        "Prickeln", "U3 Spieleland", "Hüpfburg"]),
    ("Saisonale Aktionen", [
        "Knusperhäuschen", "Lebkuchenherzen", "Bastelspaß Weihnachten", "Kein Material"]),
]
# Flache Liste (Validierung, „nicht in Standardliste"-Check) – bleibt automatisch in Sync.
PRODUKTE_LIST = [p for _, aktionen in PRODUKTE_GRUPPEN for p in aktionen]


def _mit_freitext(produkte, freitext):
    """Freitext-Aktionen (Komma-getrennt) an die angehakten Aktionen anhängen –
    für ausgefallene Buchungen ohne eigene Checkbox. Beim späteren Bearbeiten
    erscheinen sie als „übernommen"-Checkbox und bleiben so erhalten."""
    extra = [p.strip() for p in (freitext or "").split(",") if p.strip()]
    return produkte + [p for p in extra if p not in produkte]
templates.env.globals["produkte_gruppen"] = PRODUKTE_GRUPPEN

ANLASS_LIST = [
    "Weihnachtsfeier", "Adventsfeier", "Osteraktion", "Sommerfest",
    "Konferenz / Tagung", "Messe", "Firmenjubiläum", "Hochzeit",
    "Kindergeburtstag", "Kids-Day", "Neueröffnung", "Promotion", "Sonstige"
]

def tpl_context(request: Request, **kwargs):
    cfg = get_config()
    # heute_iso: Obergrenze für Datumsfelder, die nicht in der Zukunft liegen dürfen
    # (eigener Name – „heute" ist in CRM-Templates ein date-Objekt)
    return {"request": request, "cfg": cfg, "heute_iso": date.today().isoformat(), **kwargs}


# Endzustände: gegen versehentliche Änderungen gesperrt (Bug 7); per ?entsperrt=1 temporär aufhebbar
GESPERRTE_STATUS = ("Abgeschlossen", "Abgesagt")


def event_gesperrt(ev, entsperrt: bool = False) -> bool:
    return ev.status in GESPERRTE_STATUS and not entsperrt


def vorschlag_ersatz(ev, db, rolle=None):
    """Bester freier Ersatz-Dienstleister für eine Lücke (für Nachbesetzungs-Hinweise).
    Berücksichtigt das Entfernungs-/Qualitäts-Ranking und schließt bereits Angefragte sowie
    am Eventtag Gebuchte/Gesperrte aus. rolle=None → die Rolle mit der größten Lücke
    (Teamer/Künstler). Gibt den Dienstleister (mit `rang_distanz_km`) oder None zurück."""
    if not ev or not ev.datum:
        return None
    anfragen = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.event_id == ev.id).all()
    anfragen_ids = {a.dienstleister_id for a in anfragen}
    confirmed = [a for a in anfragen if a.status == "Ja"]
    conf_teamer = sum(1 for a in confirmed if a.rolle_anfrage == "Teamer") + len(ev.externe_teamer or [])
    conf_kuenstler = sum(1 for a in confirmed if a.rolle_anfrage == "Künstler")
    fehlend = {"Teamer":   max(0, (ev.anzahl_teamer or 0) - conf_teamer),
               "Künstler": max(0, (ev.anzahl_kuenstler or 0) - conf_kuenstler)}
    if rolle is None:
        rolle = max(fehlend, key=lambda r: fehlend[r])
    if fehlend.get(rolle, 0) <= 0:
        return None

    # Am Eventtag nicht verfügbar (anderweitig gebucht oder Sperrzeit/Urlaub)
    gebucht = db.query(Verfuegbarkeitsanfrage).join(
        Event, Verfuegbarkeitsanfrage.event_id == Event.id).filter(
        Verfuegbarkeitsanfrage.status == "Ja",
        Verfuegbarkeitsanfrage.event_id != ev.id,
        Event.datum == ev.datum).all()
    unavailable = {a.dienstleister_id for a in gebucht}
    sperr = db.query(DienstleisterSperrzeit).filter(
        DienstleisterSperrzeit.von_datum <= ev.datum,
        DienstleisterSperrzeit.bis_datum >= ev.datum).all()
    unavailable |= {s.dienstleister_id for s in sperr}

    rollen = ("Teamer", "Beides") if rolle == "Teamer" else ("Künstler", "Beides")
    active = db.query(Dienstleister).filter(
        Dienstleister.aktiv == True, Dienstleister.rolle.in_(rollen)).all()  # noqa: E712
    ranked = rank_contractors(active, ev.veranstaltungsort, bool(ev.material_mitnahme), unavailable)
    # Bei Künstler-Lücken die Sparte berücksichtigen: für „Kinderschminken" keinen
    # Zauberer vorschlagen. Ohne ableitbare Anforderung (leere Menge) wirkt kein Filter.
    benoetigt = benoetigte_sparten(ev.produkte) if rolle == "Künstler" else set()
    for d in ranked:
        if d.id not in anfragen_ids and d.id not in unavailable and kuenstler_passt(d, benoetigt):
            return d
    return None


def ersatz_label(d) -> str:
    """Kurzes Label für einen Ersatz-Vorschlag, z. B. 'Max Muster (Essen · 8 km)'."""
    extra = []
    if getattr(d, "stadt", None):
        extra.append(d.stadt)
    km = getattr(d, "rang_distanz_km", None)
    if km is not None and km < 9000:   # 9999 = nicht verortbar → keine Distanz zeigen
        extra.append(f"{round(km)} km")
    name = f"{d.vorname} {d.nachname}"
    return name + (f" ({' · '.join(extra)})" if extra else "")


def _adresse_in_profil(k, adresse) -> bool:
    """Füllt die (komplett leeren) Adressfelder des CRM-Profils aus der Event-Adresse.
    „Musterweg 5, 45127 Essen" → strasse/plz/ort; ohne erkennbare PLZ landet alles in
    strasse (das Formular-Autofill setzt die Teile ohnehin wieder zusammen)."""
    adresse = (adresse or "").strip()
    if not adresse or k.strasse or k.plz or k.ort:
        return False
    m = re.search(r"^(.*?)[\s,]*\b(\d{5})\s+(\S.*)$", adresse)
    if m:
        k.strasse = m.group(1).strip(" ,") or None
        k.plz, k.ort = m.group(2), m.group(3).strip()
    else:
        k.strasse = adresse
    return True


def _akquise_kontakt_zur_mail(db, email):
    """Akquise-Kontakt zur Mailadresse des Events. Der Firmenname im Event ist oft
    anders geschrieben als in der Recherche („Stadt Essen" vs. „Stadtverwaltung
    Essen"), die Adresse oder wenigstens die Firmen-Domain stimmt aber."""
    import vertrieb
    mail = (email or "").strip().lower()
    if "@" not in mail:
        return None
    akquise = db.query(Kunde).filter(Kunde.herkunft == "akquise")
    k = akquise.filter(func.lower(Kunde.email) == mail).first()
    if k:
        return k
    domain = vertrieb.domain_von(mail)
    if not domain or vertrieb.ist_freemail(domain):
        return None
    return akquise.filter(func.lower(Kunde.email).like(f"%@{domain}")).first()


def link_kunde(db, ev, firma, kontakt, telefon, email, marke):
    """Verknüpft das Event mit einem CRM-Kunden (Match über Firma, sonst neu anlegen).
    Füllt dabei LEERE Profilfelder (Adresse/Kontakt/Telefon/Mail) aus dem Event nach –
    gepflegte CRM-Daten werden nie überschrieben. So wächst das Kunden-Autofill des
    Event-Formulars mit jedem verknüpften Event von selbst."""
    firma = (firma or "").strip()
    if not firma:
        return
    jetzt = datetime.now().isoformat(timespec="seconds")
    k = db.query(Kunde).filter(func.lower(Kunde.firma) == firma.lower()).first()
    if not k:
        k = _akquise_kontakt_zur_mail(db, email)
    if not k:
        k = Kunde(firma=firma, marke=marke or "Kindsalabim", pipeline_status="gebucht",
                  erstellt_am=jetzt, aktualisiert_am=jetzt)
        db.add(k)
    if k.herkunft == "akquise":
        # Aus der Kaltakquise wird ein echter Kunde: raus aus dem Akquise-Reiter,
        # rein in die Kundenliste, Karte auf „Gebucht".
        k.herkunft = "bestand"
        k.pipeline_status = "gebucht"
        k.aktualisiert_am = jetzt
    geaendert = _adresse_in_profil(k, ev.kunde_adresse)
    for attr, wert in (("ansprechpartner", kontakt), ("telefon", telefon), ("email", email)):
        wert = (wert or "").strip()
        if wert and not getattr(k, attr):
            setattr(k, attr, wert); geaendert = True
    if geaendert:
        k.aktualisiert_am = jetzt
    db.flush()
    ev.kunde_id = k.id


# ── Termin-Serie (mehrtägige Events) ─────────────────────────────────────────────

def _show_zeiten_fehler(show_startzeit, show_endzeit):
    """Uhrzeit der Zaubershow in gemischten Events (eigener (Z)-Block im Kalender)."""
    s, e = (show_startzeit or "").strip(), (show_endzeit or "").strip()
    if e and not s:
        return "Bei der Zaubershow fehlt der Beginn."
    if s and e and e <= s:
        return "Bei der Zaubershow muss das Ende nach dem Beginn liegen."
    return None


def _parse_extra_tage(extra_datum, extra_startzeit, extra_endzeit, base_start, base_end):
    """Parst weitere Termintage aus dem Formular (parallele Listen). Leere Datumszeilen
    werden übersprungen; fehlende Zeiten erben die Zeiten des Haupttags.
    Rückgabe: (liste[(date, startzeit, endzeit)], fehler_oder_None)."""
    tage = []
    for i, ds in enumerate(extra_datum or []):
        ds = (ds or "").strip()
        if not ds:
            continue
        try:
            d = date.fromisoformat(ds)
        except ValueError:
            return [], "Ein zusätzlicher Termin hat ein ungültiges Datum."
        sz = (extra_startzeit[i] if i < len(extra_startzeit) else "") or base_start
        ez = (extra_endzeit[i] if i < len(extra_endzeit) else "") or base_end
        if sz and ez and ez <= sz:
            return [], f"Beim Zusatztermin am {d.strftime('%d.%m.%Y')} muss die Endzeit nach der Startzeit liegen."
        tage.append((d, sz, ez))
    return tage, None


def _neues_geschwister_event(base_ev, datum, startzeit, endzeit, serien_id, status=None):
    """Kopiert die Stammdaten eines Events auf einen weiteren Termintag (neue Event-Zeile).
    status=None erbt den Status des Basis-Events (Anlegen mehrtägiger Events, alle Tage
    starten gleich); ein nachträglich hinzugefügter Tag bekommt explizit „Gebucht"."""
    return Event(
        anlass=base_ev.anlass, datum=datum, startzeit=startzeit, endzeit=endzeit,
        veranstaltungsort=base_ev.veranstaltungsort, kunde_firma=base_ev.kunde_firma,
        kunde_adresse=base_ev.kunde_adresse,
        kunde_kontakt=base_ev.kunde_kontakt, kunde_telefon=base_ev.kunde_telefon,
        kunde_email=base_ev.kunde_email,
        vor_ort_name=base_ev.vor_ort_name, vor_ort_telefon=base_ev.vor_ort_telefon,
        weitere_ansprechpartner=base_ev.weitere_ansprechpartner,
        privatkunde=base_ev.privatkunde,
        # gilt für die ganze Buchung, sonst schließt „Rechnung gestellt“ nur den ersten
        # Tag ab (Aykut 08.12.2026, mehrtägige reine Zaubershow)
        zaubershow_event=base_ev.zaubershow_event,
        produkte=base_ev.produkte,
        anzahl_teamer=base_ev.anzahl_teamer, anzahl_kuenstler=base_ev.anzahl_kuenstler,
        hinweise=base_ev.hinweise, interne_notiz=base_ev.interne_notiz,
        material_mitnahme=base_ev.material_mitnahme,
        marke=base_ev.marke, status=status or base_ev.status, kunde_id=base_ev.kunde_id,
        serien_id=serien_id,
    )


# ── Login ──────────────────────────────────────────────────────────────────────

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    # Schon eingeloggt → direkt ins Dashboard. Sonst wirkt ein Lesezeichen auf
    # /admin/login wie „ausgeloggt", obwohl die Sitzung noch gültig ist.
    token = request.cookies.get("admin_token")
    payload = decode_token(token, " admin:") if token else None
    # Gelöschte/deaktivierte Zugänge NICHT weiterleiten – sonst Endlosschleife
    # zwischen Login und Dashboard.
    if payload and payload.get("role") == "admin" and admin_sitzung_gueltig(payload):
        return RedirectResponse("/admin/dashboard", status_code=303)
    return templates.TemplateResponse("admin/login.html", tpl_context(request))

@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...),
          db: Session = Depends(get_db)):
    a = db.query(Admin).filter(func.lower(Admin.email) == email.strip().lower(),
                               Admin.aktiv == True).first()
    if not a or not verify_password(password, a.password_hash):
        return templates.TemplateResponse("admin/login.html",
            tpl_context(request, error="Ungültige Zugangsdaten"))
    # 30 Tage Login (internes Single-User-Tool) – Token-Laufzeit und Cookie gleich lang
    token = create_token({"sub": a.email, "role": "admin", "sv": a.sitzung_version or 0},
                         expires_minutes=60*24*30)
    resp = RedirectResponse("/admin/dashboard", status_code=303)
    resp.set_cookie("admin_token", token, httponly=True, secure=COOKIE_SECURE,
                    samesite="lax", max_age=60*60*24*30)
    return resp

@router.get("/logout")
def logout():
    resp = RedirectResponse("/admin/login", status_code=303)
    resp.delete_cookie("admin_token")
    return resp


# ── Passwort vergessen / zurücksetzen ───────────────────────────────────────────

@router.get("/forgot", response_class=HTMLResponse)
def forgot_page(request: Request, sent: str = ""):
    return templates.TemplateResponse("admin/forgot.html", tpl_context(request, sent=sent))

@router.post("/forgot")
def forgot_post(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip()
    a = db.query(Admin).filter(func.lower(Admin.email) == email.lower(),
                               Admin.aktiv == True).first()
    if a:
        token = secrets.token_urlsafe(32)
        a.reset_token = token
        a.reset_token_expires = (datetime.utcnow() + timedelta(hours=1)).isoformat()
        db.commit()
        from email_service import send_admin_reset
        send_admin_reset(a, token, str(request.base_url).rstrip("/"))
    else:
        # Häufiger Irrläufer: Dienstleister landen auf der Admin-Seite und klicken
        # „Passwort vergessen". Sie haben gar kein Passwort (Portal = Magic-Link) –
        # statt stiller Sackgasse bekommen sie direkt ihren Portal-Anmeldelink.
        d = db.query(Dienstleister).filter(
            func.lower(Dienstleister.email) == email.lower(),
            Dienstleister.aktiv == True).first()  # noqa: E712
        if d:
            try:
                from auth import create_magic_token
                from email_service import send_magic_link
                token = create_magic_token(d, db)
                send_magic_link(d, token, str(request.base_url).rstrip("/"))
            except Exception as e:
                print(f"Portal-Link statt Passwort-Reset fehlgeschlagen ({email}): {e}")
    # Immer gleiche Antwort – keine Auskunft, ob die Adresse existiert
    return RedirectResponse("/admin/forgot?sent=1", status_code=303)

@router.get("/reset/{token}", response_class=HTMLResponse)
def reset_page(request: Request, token: str, db: Session = Depends(get_db)):
    a = db.query(Admin).filter(Admin.reset_token == token).first()
    gueltig = bool(a and a.reset_token_expires and
                   datetime.utcnow() <= datetime.fromisoformat(a.reset_token_expires))
    return templates.TemplateResponse("admin/reset.html",
        tpl_context(request, token=token, gueltig=gueltig))

@router.post("/reset/{token}")
def reset_post(request: Request, token: str, password: str = Form(...),
               db: Session = Depends(get_db)):
    a = db.query(Admin).filter(Admin.reset_token == token).first()
    if not a or not a.reset_token_expires or datetime.utcnow() > datetime.fromisoformat(a.reset_token_expires):
        return templates.TemplateResponse("admin/reset.html",
            tpl_context(request, token=token, gueltig=False))
    if len(password) < 8:
        return templates.TemplateResponse("admin/reset.html",
            tpl_context(request, token=token, gueltig=True,
                        pw_fehler="Das Passwort muss mindestens 8 Zeichen lang sein."))
    a.password_hash = hash_password(password)
    a.sitzung_version = (a.sitzung_version or 0) + 1   # alte Logins (z. B. verlorenes Handy) beenden
    a.reset_token = None
    a.reset_token_expires = None
    db.commit()
    return RedirectResponse("/admin/login?reset=ok", status_code=303)


# ── Admin-Zugänge verwalten ──────────────────────────────────────────────────

@router.get("/admins", response_class=HTMLResponse)
def admins_list(request: Request, db: Session = Depends(get_db),
                user=Depends(nur_inhaber)):
    from rechte import ROLLEN
    admins = db.query(Admin).order_by(Admin.email).all()
    return templates.TemplateResponse("admin/admins.html",
        tpl_context(request, admins=admins, me=user.get("sub"), rollen=ROLLEN))

@router.post("/admins/{aid}/rolle")
def admins_rolle(aid: int, rolle: str = Form("inhaber"), db: Session = Depends(get_db),
                 user=Depends(nur_inhaber)):
    """Zugriffsrolle eines Zugangs ändern – nur Inhaber, und nie die eigene
    (sonst sperrt man sich selbst aus der Zugangsverwaltung aus)."""
    from rechte import normalisieren
    a = db.query(Admin).filter(Admin.id == aid).first()
    if a and a.email != user.get("sub"):
        a.rolle = normalisieren(rolle)
        db.commit()
    return RedirectResponse("/admin/admins", status_code=303)

@router.post("/admins/new")
def admins_create(request: Request, db: Session = Depends(get_db), user=Depends(nur_inhaber),
                  email: str = Form(...), name: str = Form(""), password: str = Form(...),
                  rolle: str = Form("inhaber")):
    email = email.strip().lower()
    if len(password) < 8:
        return RedirectResponse("/admin/admins?fehler=pw_kurz", status_code=303)
    if db.query(Admin).filter(Admin.email == email).first():
        return RedirectResponse("/admin/admins?fehler=vorhanden", status_code=303)
    from rechte import normalisieren
    db.add(Admin(email=email, name=name.strip() or None,
                 password_hash=hash_password(password), aktiv=True,
                 rolle=normalisieren(rolle),
                 erstellt_am=datetime.now().isoformat(timespec="seconds")))
    db.commit()
    return RedirectResponse("/admin/admins?ok=angelegt", status_code=303)

@router.post("/admins/{aid}/aktiv")
def admins_aktiv(aid: int, db: Session = Depends(get_db), user=Depends(nur_inhaber)):
    """Zugang deaktivieren/reaktivieren – wirkt sofort (auch auf laufende Logins).
    Nie sich selbst, nie den letzten aktiven Inhaber."""
    from rechte import INHABER
    a = db.query(Admin).filter(Admin.id == aid).first()
    if not a:
        return RedirectResponse("/admin/admins", status_code=303)
    if a.aktiv:
        andere_inhaber = db.query(Admin).filter(
            Admin.id != a.id, Admin.aktiv == True,  # noqa: E712
            or_(Admin.rolle == None, Admin.rolle == INHABER)).count()  # noqa: E711
        if a.email == user.get("sub") or andere_inhaber == 0:
            return RedirectResponse("/admin/admins?fehler=geschuetzt", status_code=303)
        a.aktiv = False
        ok = "deaktiviert"
    else:
        a.aktiv = True
        ok = "aktiviert"
    db.commit()
    return RedirectResponse(f"/admin/admins?ok={ok}", status_code=303)

@router.post("/admins/{aid}/delete")
def admins_delete(aid: int, db: Session = Depends(get_db), user=Depends(nur_inhaber)):
    a = db.query(Admin).filter(Admin.id == aid).first()
    if not a:
        return RedirectResponse("/admin/admins", status_code=303)
    # Schutz: nicht sich selbst, nicht den letzten Admin löschen
    if a.email == user.get("sub") or db.query(Admin).count() <= 1:
        return RedirectResponse("/admin/admins?fehler=geschuetzt", status_code=303)
    db.delete(a); db.commit()
    return RedirectResponse("/admin/admins?ok=geloescht", status_code=303)


# ── Test E-Mail ────────────────────────────────────────────────────────────────
@router.get("/test-email")
def test_email(user=Depends(get_admin_user)):
    from email_service import send_email
    cfg = get_config()
    try:
        send_email(cfg["admin_email"], "Test E-Mail – Kindsalabim Events", "<p>Der E-Mail-Versand funktioniert! ✅</p>")
        return HTMLResponse("<p style='font-family:sans-serif;padding:2rem'>✅ E-Mail erfolgreich gesendet an <b>" + cfg["admin_email"] + "</b>. Bitte Postfach prüfen.</p>")
    except Exception as e:
        return HTMLResponse(f"<p style='font-family:sans-serif;padding:2rem;color:red'>❌ Fehler: <b>{e}</b></p>")

# ── Kalender-Verbindung prüfen & nachtragen ───────────────────────────────────

@router.get("/kalender-status", response_class=HTMLResponse)
def kalender_status(request: Request, db: Session = Depends(get_db),
                    user=Depends(get_admin_user)):
    """Zeigt, ob die App in die Google-Kalender schreiben kann – und wie viele
    Termine dort fehlen. Fällt die Verbindung aus, merkt man es sonst erst,
    wenn Termine nicht auftauchen (Vorfall 13.09.2026)."""
    return _kalender_status_seite(request, db)


def _kalender_status_seite(request, db, ergebnis=None):
    """Status + Liste der fehlenden Einträge; nach dem Nachtragen mit Ergebnis.
    Bewusst eine Liste statt nur Zahlen – beim Funke-Fall (16.09.) war „3 Events"
    ohne Namen keine Hilfe."""
    import calendar_service
    fehlende_ev, fehlende_res = calendar_service.fehlende_eintraege(db)
    return templates.TemplateResponse("admin/kalender_status.html", tpl_context(
        request, diagnose=calendar_service.diagnose(),
        fehlende_ev=fehlende_ev, fehlende_res=fehlende_res, ergebnis=ergebnis,
        offene_loeschungen=calendar_service.offene_loeschungen(db),
        dienstkonto=calendar_service.dienstkonto_adresse()))


@router.post("/kalender-status/nachtragen", response_class=HTMLResponse)
def kalender_nachtragen(request: Request, db: Session = Depends(get_db),
                        user=Depends(get_admin_user)):
    """Fehlende Kalendereinträge anlegen – nach einem Ausfall. Zeigt das Ergebnis
    direkt mit Gründen an (die passen nicht sinnvoll in eine Weiterleitungs-URL)."""
    import calendar_service
    ergebnis = calendar_service.fehlende_nachtragen(db)
    return _kalender_status_seite(request, db, ergebnis)


# ── Dashboard ──────────────────────────────────────────────────────────────────

@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db), user=Depends(get_admin_user),
              month: str = "", day: str = ""):
    today = date.today()
    # Persönliche Marken-Ansicht: filtert Eventliste, Kalender, Zahlen und Reservierungen
    from marken import admin_marke, query_filter
    mfilter = admin_marke(db, user)
    events = query_filter(db.query(Event), Event.marke, mfilter,
                          neutral_sichtbar=False).all()

    # Termin-Serien: Anzahl Tage je serien_id (für die "Serie"-Markierung in der Liste)
    serien_count = {}
    for e in events:
        if e.serien_id:
            serien_count[e.serien_id] = serien_count.get(e.serien_id, 0) + 1

    def event_date(e):
        return e.datum or date.max

    # Abgesagte Events fliegen aus der Übersicht (bleiben aber als flamingo-Eintrag im Kalender)
    upcoming = sorted([e for e in events if e.status not in ("Abgeschlossen", "Abgesagt")], key=event_date)
    past     = sorted([e for e in events if e.status == "Abgeschlossen"], key=event_date, reverse=True)

    # Zusagen ("Ja") je Event/Rolle und externe Teamer je Event – je EINE Aggregat-Query
    # statt einer Query pro Event (früheres N+1 im Dashboard).
    ja_map = {}
    for eid, rolle, cnt in db.query(
            Verfuegbarkeitsanfrage.event_id, Verfuegbarkeitsanfrage.rolle_anfrage, func.count()).filter(
            Verfuegbarkeitsanfrage.status == "Ja").group_by(
            Verfuegbarkeitsanfrage.event_id, Verfuegbarkeitsanfrage.rolle_anfrage).all():
        ja_map.setdefault(eid, {})[rolle] = cnt
    ext_map = {}
    for eid, cnt in db.query(ExternerTeamer.event_id, func.count()).group_by(
            ExternerTeamer.event_id).all():
        ext_map[eid] = cnt

    def fehlende_dl(ev):
        """Gibt (fehlende_teamer, fehlende_kuenstler) zurück – aus den Aggregat-Maps."""
        ja = ja_map.get(ev.id, {})
        teamer    = ja.get("Teamer", 0) + ext_map.get(ev.id, 0)
        kuenstler = ja.get("Künstler", 0)
        return (max(0, (ev.anzahl_teamer or 0) - teamer),
                max(0, (ev.anzahl_kuenstler or 0) - kuenstler))

    # Offene Dienstleister-Rückmeldungen je Event (eine Query)
    pending_map = {}
    for eid, cnt in db.query(Verfuegbarkeitsanfrage.event_id, func.count()).filter(
            Verfuegbarkeitsanfrage.status == "Ausstehend").group_by(
            Verfuegbarkeitsanfrage.event_id).all():
        pending_map[eid] = cnt

    # Anfragen je Event für die Workflow-Mini-Leiste auf der Dashboard-Karte (Aykut
    # 20.11.2026, ersetzt den einzelnen Status-Badge) – eine Bulk-Query statt N+1,
    # _workflow_steps() unten braucht pro Event die volle Liste (nicht nur die Zusagen).
    anfragen_je_event = {}
    for a in db.query(Verfuegbarkeitsanfrage).options(
            joinedload(Verfuegbarkeitsanfrage.dienstleister)).filter(
            Verfuegbarkeitsanfrage.event_id.in_([e.id for e in upcoming])).all():
        anfragen_je_event.setdefault(a.event_id, []).append(a)

    upcoming_data = []
    offene_rueckmeldungen = 0
    offene_checklisten = 0
    for ev in upcoming:
        ft, fk = fehlende_dl(ev)
        days_until = (event_date(ev) - today).days
        pending = pending_map.get(ev.id, 0)
        checkliste_offen = bool(ev.checklist_token and not ev.cl_eingereicht_am)
        urgent = 0 <= days_until <= 14
        # Monate vorher ist ein offenes Briefing normal – erst in der letzten Woche
        # ist es ein Versäumnis (zweimal passiert, 09/2026). Ohne zugesagten
        # Dienstleister gibt es niemanden zu briefen (Aykut macht die Show z. B.
        # selbst, Mülheim an der Ruhr 22.11.2026).
        hat_dienstleister = bool(ja_map.get(ev.id)) or bool(ext_map.get(ev.id))
        briefing_offen = (hat_dienstleister and 0 <= days_until <= BRIEFING_HINWEIS_TAGE
                          and not ev.briefing_verfuegbar)
        offene_rueckmeldungen += pending
        if checkliste_offen:
            offene_checklisten += 1
        upcoming_data.append({"ev": ev, "fehlende_teamer": ft, "fehlende_kuenstler": fk,
                              "days_until": days_until, "pending": pending,
                              "checkliste_offen": checkliste_offen, "urgent": urgent,
                              "briefing_offen": briefing_offen,
                              "workflow": _workflow_steps(ev, anfragen_je_event.get(ev.id, []),
                                                          externe_n=ext_map.get(ev.id, 0))})

    # Vergangene, aber noch nicht abgeschlossene Events aus der Hauptliste ausgruppieren
    # (sie machen sie sonst unübersichtlich) → eigene eingeklappte Gruppe oben im Dashboard.
    ueberfaellig_data = [d for d in upcoming_data if d["days_until"] < 0]
    upcoming_data     = [d for d in upcoming_data if d["days_until"] >= 0]

    reservierungen_count = query_filter(db.query(Reservierung), Reservierung.marke,
                                        mfilter, neutral_sichtbar=False).count()
    dringend_count = sum(1 for d in upcoming_data if d["urgent"])

    # Angezeigter Kalendermonat (Navigation per ?month=JJJJ-MM)
    try:
        cur = date.fromisoformat(month + "-01") if month else today.replace(day=1)
    except ValueError:
        cur = today.replace(day=1)
    prev_m = (cur - timedelta(days=1)).replace(day=1)
    next_m = (cur.replace(day=28) + timedelta(days=10)).replace(day=1)

    # Events pro Tag im angezeigten Monat (für die Markierung im Kalender)
    event_map = {}
    for e in events:
        if e.status == "Abgesagt":
            continue  # abgesagte Events nicht im Dashboard-Kalender markieren
        if e.datum and e.datum.year == cur.year and e.datum.month == cur.month:
            event_map.setdefault(e.datum.day, []).append(e)

    # Ausgewählter Tag (?day=JJJJ-MM-TT) -> Events an diesem Tag
    sel_day, sel_events = None, []
    if day:
        try:
            sel_day = date.fromisoformat(day)
            sel_events = sorted([e for e in events if e.datum == sel_day and e.status != "Abgesagt"],
                                key=lambda e: e.startzeit or "")
        except ValueError:
            sel_day = None

    kalender = {
        "weeks": _calendar.Calendar(firstweekday=0).monthdayscalendar(cur.year, cur.month),
        "event_map": event_map,
        "year": cur.year, "month": cur.month,
        "label": f"{MONATE[cur.month - 1]} {cur.year}",
        "today": today,
        "prev": prev_m.strftime("%Y-%m"),
        "next": next_m.strftime("%Y-%m"),
        "sel_day": sel_day, "sel_events": sel_events,
    }

    return templates.TemplateResponse("admin/dashboard.html",
        tpl_context(request, upcoming_data=upcoming_data, upcoming=upcoming,
                    ueberfaellig_data=ueberfaellig_data,
                    past=past, kalender=kalender,
                    reservierungen_count=reservierungen_count,
                    offene_rueckmeldungen=offene_rueckmeldungen,
                    offene_checklisten=offene_checklisten,
                    dringend_count=dringend_count, serien_count=serien_count,
                    marken_filter=mfilter))


@router.post("/marken-ansicht")
def marken_ansicht_setzen(request: Request, wert: str = Form("beide"),
                          weiter: str = Form("/admin/dashboard"),
                          db: Session = Depends(get_db), user=Depends(get_admin_user)):
    """Persönliche Marken-Ansicht umschalten (Dashboard-Chips / Einstellungen).
    Gilt für Dashboard, Reservierungen, Buchhaltung, Glocke und den Mailversand."""
    from marken import normalisieren
    email = (user.get("sub") or user.get("email") or "").strip().lower()
    a = db.query(Admin).filter(func.lower(Admin.email) == email).first()
    if a:
        a.marken_filter = normalisieren(wert)
        db.commit()
    ziel = weiter if weiter.startswith("/admin/") and "//" not in weiter[1:] else "/admin/dashboard"
    return RedirectResponse(ziel, status_code=303)


# ── Reservierungen (unverbindliche Holds vor der Buchung) ───────────────────────

@router.get("/reservierungen", response_class=HTMLResponse)
def reservierungen_list(request: Request, kopie: int = None, datum: str = None,
                        db: Session = Depends(get_db), user=Depends(get_admin_user)):
    from marken import admin_marke, query_filter
    res = query_filter(db.query(Reservierung), Reservierung.marke, admin_marke(db, user),
                       neutral_sichtbar=False).order_by(
        Reservierung.datum, Reservierung.frist.is_(None), Reservierung.frist).all()
    # ?datum=JJJJ-MM-TT → nur die Reservierungen dieses Tages. Der Anfrage-Assistent
    # verlinkt so direkt auf den passenden Termin, wenn ein Kunde abgesagt hat
    # (Aykut 03.10.2026) – dort gibt es dann den Freigeben-Knopf.
    filter_datum = None
    if datum:
        try:
            filter_datum = date.fromisoformat(datum.strip()[:10])
            res = [r for r in res if r.datum == filter_datum]
        except ValueError:
            filter_datum = None
    heute = date.today()
    aktive = [r for r in res if not (r.frist and r.frist < heute)]
    # Abgelaufene eingeklappt darunter, zuletzt abgelaufene zuerst
    abgelaufene = sorted((r for r in res if r.frist and r.frist < heute),
                         key=lambda r: r.frist, reverse=True)
    # Anzahl Termine je Serie (für die 🔗-Markierung an den Karten)
    serien = {}
    for r in res:
        if r.serien_id:
            serien[r.serien_id] = serien.get(r.serien_id, 0) + 1
    # ?kopie=<id> → Neue-Reservierung-Formular mit den Daten dieser Reservierung
    # vorbefüllen (Datum bleibt leer) – Pendant zum Event-„Kopieren".
    kopie_r = db.query(Reservierung).filter(Reservierung.id == kopie).first() if kopie else None
    # ?neu=1&kunde_firma=…&datum=… → Vorlage aus dem Anfrage-Assistenten (Geschäftskunden)
    vorlage = _reservierung_vorlage(request.query_params) if request.query_params.get("neu") == "1" else None
    kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
    return templates.TemplateResponse("admin/reservierungen.html",
        tpl_context(request, aktive=aktive, abgelaufene=abgelaufene, today=heute,
                    frist_default=(vorlage.frist if vorlage and vorlage.frist else heute + timedelta(days=5)),
                    kunden=kunden, serien=serien, kopie=vorlage or kopie_r,
                    filter_datum=filter_datum,
                    vorlage=vorlage, vorabchecks=offene_checks(db)))


# Kombi-Arten fuer Events, bei denen Aykut selbst auftritt UND Stationen laufen
# (Aykut 02.10.2026). Der Anfrage-Assistent schlaegt sie automatisch vor.
_RES_ARTEN = {"Z": "Z", "B": "B", "ZB": "ZB", "WORKSHOP": "WORKSHOP",
              "BALLONKÜNSTLER": "Ballonkünstler",   # Ballons durch Personal (14.12.2026)
              "DIV.": "Div.", "DIV": "Div.",
              "Z+DIV.": "Z+Div.", "Z+DIV": "Z+Div.",
              "ZB+DIV.": "ZB+Div.", "ZB+DIV": "ZB+Div.",
              # 45 Min. Zaubershow + 15 Min. Mini-Workshop (Programm des Assistenten)
              "Z+MINI-WORKSHOP": "Z+Mini-Workshop", "Z+MINI WORKSHOP": "Z+Mini-Workshop"}


def _reservierung_vorlage(q):
    """Formular-Vorbefüllung per Link (Anfrage-Assistent → „Als Reservierung in der
    Events-App anlegen"). Wird NICHT gespeichert – Aykut prüft und klickt Speichern.
    Ungültige Werte werden leer gelassen und als Hinweis gemeldet, statt still zu raten."""
    from types import SimpleNamespace
    hinweise = []

    def _datum(name, label):
        wert = (q.get(name) or "").strip()
        if not wert:
            return None
        try:
            return date.fromisoformat(wert)
        except ValueError:
            hinweise.append(f"{label} „{wert}“ nicht lesbar – bitte eintragen.")
            return None

    def _zeit(name, label):
        wert = (q.get(name) or "").strip()
        if not wert:
            return ""
        if wert in ZEITEN:
            return wert
        try:
            h, m = (int(x) for x in wert.split(":"))
            gerundet = f"{h:02d}:{(m // 15) * 15:02d}"
        except ValueError:
            gerundet = ""
        if gerundet in ZEITEN:
            hinweise.append(f"{label} {wert} auf {gerundet} gerundet – bitte prüfen.")
            return gerundet
        hinweise.append(f"{label} „{wert}“ nicht lesbar – bitte wählen.")
        return ""

    art_roh = (q.get("art") or "").strip()
    art = _RES_ARTEN.get(art_roh.upper())
    if not art:
        # „Div." schickt der Anfrage-Assistent seit 02.10.2026 bewusst, wenn Aykut selbst
        # nicht auftritt – dann ist „blockiert nicht" richtig und kein Hinweis nötig.
        hinweise.append("Art bitte wählen – ohne Kürzel steht im Kalender nur „(Div.)“, "
                        "und der Termin blockiert im Anfrage-Assistenten nicht.")
    startzeit = _zeit("startzeit", "Beginn")
    if not startzeit:
        hinweise.append("Ohne Beginn wird der Kalender-Block ganztägig – der Anfrage-Assistent übersieht ihn.")
    marke = (q.get("marke") or "").strip().capitalize()
    return SimpleNamespace(
        datum=_datum("datum", "Termin"), frist=_datum("frist", "Frist"),
        startzeit=startzeit, endzeit=_zeit("endzeit", "Ende"),
        art=art,          # auch „Div." wird übernommen (bewusste Wahl des Assistenten)
        marke=marke if marke in ("Kindsalabim", "Knallfrosch") else "Kindsalabim",
        kunde_firma=(q.get("kunde_firma") or "").strip(),
        kunde_kontakt=(q.get("kunde_kontakt") or "").strip(),
        kunde_telefon=(q.get("kunde_telefon") or "").strip(),
        kunde_email=(q.get("kunde_email") or "").strip(),
        anlass=(q.get("anlass") or "").strip(),
        veranstaltungsort=(q.get("veranstaltungsort") or "").strip(),
        notiz=(q.get("notiz") or "").strip(),
        hinweise=hinweise)

@router.post("/reservierungen/new")
def reservierung_create(
    request: Request, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    datum: str = Form(...), kunde_firma: str = Form(...),
    startzeit: str = Form(""), endzeit: str = Form(""), art: str = Form("Div."),
    anlass: str = Form(""), veranstaltungsort: str = Form(""),
    kunde_kontakt: str = Form(""), kunde_telefon: str = Form(""), kunde_email: str = Form(""),
    marke: str = Form("Kindsalabim"), frist: str = Form(""), notiz: str = Form(""),
    extra_datum: list = Form([]), extra_startzeit: list = Form([]),
    extra_endzeit: list = Form([]),
):
    try:
        datum_d = date.fromisoformat(datum)
    except ValueError:
        return RedirectResponse("/admin/reservierungen?error=datum", status_code=303)
    # Weitere Termintage (mehrtägige Reservierung) – gleiche Logik wie beim Event
    extra_tage, extra_fehler = _parse_extra_tage(extra_datum, extra_startzeit, extra_endzeit,
                                                 startzeit.strip(), endzeit.strip())
    if extra_fehler:
        return RedirectResponse("/admin/reservierungen?error=datum", status_code=303)
    frist_d = None
    if frist.strip():
        try: frist_d = date.fromisoformat(frist)
        except ValueError: frist_d = None
    if frist_d is None:
        frist_d = datum_d  # Fallback; wird sonst über das Formular gesetzt
    r = Reservierung(
        datum=datum_d, kunde_firma=kunde_firma, anlass=anlass.strip() or None,
        startzeit=startzeit.strip() or None, endzeit=endzeit.strip() or None, art=art.strip() or "Div.",
        veranstaltungsort=veranstaltungsort.strip() or None,
        kunde_kontakt=kunde_kontakt.strip() or None, kunde_telefon=kunde_telefon.strip() or None,
        kunde_email=kunde_email.strip() or None, marke=marke,
        frist=frist_d, notiz=notiz.strip() or None,
        serien_id=secrets.token_hex(8) if extra_tage else None,
        erstellt_am=datetime.now().isoformat(timespec="seconds"),
    )
    db.add(r)
    geschwister = []
    for (d, sz, ez) in extra_tage:
        g = Reservierung(
            datum=d, startzeit=sz or None, endzeit=ez or None,
            kunde_firma=r.kunde_firma, anlass=r.anlass, art=r.art,
            veranstaltungsort=r.veranstaltungsort,
            kunde_kontakt=r.kunde_kontakt, kunde_telefon=r.kunde_telefon,
            kunde_email=r.kunde_email, marke=r.marke,
            frist=r.frist, notiz=r.notiz, serien_id=r.serien_id,
            erstellt_am=r.erstellt_am,
        )
        db.add(g); geschwister.append(g)
    db.commit(); db.refresh(r)
    import calendar_service
    background_tasks.add_task(calendar_service.sync_reservierung_async, r.id)
    for g in geschwister:
        background_tasks.add_task(calendar_service.sync_reservierung_async, g.id)
    return RedirectResponse("/admin/reservierungen", status_code=303)

@router.get("/reservierungen/{res_id}/edit", response_class=HTMLResponse)
def reservierung_edit_form(res_id: int, request: Request,
                           db: Session = Depends(get_db), _=Depends(get_admin_user)):
    r = db.query(Reservierung).filter(Reservierung.id == res_id).first()
    if not r:
        return RedirectResponse("/admin/reservierungen", status_code=303)
    return templates.TemplateResponse("admin/reservierung_edit.html",
        tpl_context(request, r=r))

@router.post("/reservierungen/{res_id}/edit")
def reservierung_edit_save(
    res_id: int, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    datum: str = Form(...), kunde_firma: str = Form(...),
    startzeit: str = Form(""), endzeit: str = Form(""), art: str = Form("Div."),
    anlass: str = Form(""), veranstaltungsort: str = Form(""),
    kunde_kontakt: str = Form(""), kunde_telefon: str = Form(""), kunde_email: str = Form(""),
    marke: str = Form("Kindsalabim"), frist: str = Form(""), notiz: str = Form(""),
):
    r = db.query(Reservierung).filter(Reservierung.id == res_id).first()
    if not r:
        return RedirectResponse("/admin/reservierungen", status_code=303)
    try:
        r.datum = date.fromisoformat(datum)
    except ValueError:
        return RedirectResponse(f"/admin/reservierungen/{res_id}/edit?error=datum", status_code=303)
    frist_d = None
    if frist.strip():
        try: frist_d = date.fromisoformat(frist)
        except ValueError: frist_d = None
    r.frist = frist_d or r.datum
    r.kalender_abgelaufen_markiert = False  # Frist evtl. geändert → Cron prüft die Kalenderfarbe neu
    r.kunde_firma = kunde_firma
    r.startzeit = startzeit.strip() or None
    r.endzeit = endzeit.strip() or None
    r.art = art.strip() or "Div."
    r.anlass = anlass.strip() or None
    r.veranstaltungsort = veranstaltungsort.strip() or None
    r.kunde_kontakt = kunde_kontakt.strip() or None
    r.kunde_telefon = kunde_telefon.strip() or None
    r.kunde_email = kunde_email.strip() or None
    r.marke = marke
    r.notiz = notiz.strip() or None
    db.commit()
    import calendar_service
    background_tasks.add_task(calendar_service.sync_reservierung_async, r.id)
    return RedirectResponse("/admin/reservierungen", status_code=303)

def social_warnung(db, ev) -> str:
    """Warnhinweis, bevor Eventfotos in die Social-Media-App wandern. Keine Sperre –
    Aykut entscheidet (02.10.2026). Fehlt die Kundenfreigabe oder hat die Teamleitung
    bei erkennbaren Kindergesichtern kein „Ja" gesetzt, fragt die App vorher nach."""
    gruende = []
    freigabe = ev.cl_foto_freigabe
    if not freigabe and ev.kunde_id:
        from models import Kunde
        kunde = db.query(Kunde).filter(Kunde.id == ev.kunde_id).first()
        freigabe = kunde.foto_freigabe if kunde else None
    if freigabe == "Nein":
        gruende.append("Der Kunde hat der Nutzung widersprochen.")
    elif not freigabe:
        gruende.append("Der Kunde wurde nicht nach einer Freigabe gefragt.")
    if ev.bericht_eltern_ok == "Nein":
        gruende.append("Die Teamleitung hat keine Zustimmung der Eltern bestätigt.")
    return " ".join(gruende)


def _sparten_text(werte) -> str:
    """Mehrfach angekreuzte Künstler-Sparten als kommagetrennter Text (None = keine).
    Künstler können mehreres können, z. B. Ballon UND Showact (Aykut, 24.09.2026)."""
    from choices import SPARTE_ICON
    gewaehlt = [w.strip() for w in (werte or []) if w and w.strip() in SPARTE_ICON]
    return ", ".join(gewaehlt) or None


def _kalender_titel(obj, art: str = "") -> str:
    """Lesbarer Name eines Kalendereintrags – für die Liste noch zu löschender Blöcke."""
    name = obj.kunde_firma or obj.anlass or "Termin"
    datum = obj.datum.strftime("%d.%m.%Y") if obj.datum else ""
    return " ".join(t for t in (art, name, f"({datum})" if datum else "") if t)


@router.post("/reservierungen/{res_id}/freigeben")
def reservierung_freigeben(res_id: int, background_tasks: BackgroundTasks,
                           zurueck: str = Form(""),
                           db: Session = Depends(get_db), _=Depends(get_admin_user)):
    r = db.query(Reservierung).filter(Reservierung.id == res_id).first()
    if r:
        import calendar_service
        from routes.vorab import entwarnung_senden, reservierung_abschliessen
        if r.kalender_event_id:
            background_tasks.add_task(calendar_service.delete_event_async, r.kalender_event_id,
                                      r.marke, _kalender_titel(r, "Reservierung"))
        # Wer uns den Tag freihält, erfährt sofort, dass er wieder frei ist
        for aid in reservierung_abschliessen(db, r.id, gebucht=False):
            background_tasks.add_task(entwarnung_senden, aid, False)
        db.delete(r); db.commit()
    # Vom Doppel-Hinweis auf der Event-Seite aus zurück dorthin – nur interne Pfade
    if zurueck.startswith("/admin/") and "//" not in zurueck:
        return RedirectResponse(zurueck, status_code=303)
    return RedirectResponse("/admin/reservierungen", status_code=303)

@router.post("/reservierungen/{res_id}/umwandeln")
def reservierung_umwandeln(res_id: int, background_tasks: BackgroundTasks,
                           db: Session = Depends(get_db), _=Depends(get_admin_user)):
    r = db.query(Reservierung).filter(Reservierung.id == res_id).first()
    if not r:
        return RedirectResponse("/admin/reservierungen", status_code=303)
    ziel_ev = reservierung_buchen(db, r, background_tasks)
    # Zum Bearbeiten öffnen – Uhrzeiten/Details vervollständigen
    return RedirectResponse(f"/admin/events/{ziel_ev.id}/edit", status_code=303)


def reservierung_buchen(db, r, background_tasks):
    """Reservierung (bei einer Serie alle Tage) in gebuchte Events umwandeln. Genutzt
    vom Knopf „In Buchung umwandeln“ und von der Meldung „AB verschickt“ des
    Assistenten (Aykut 11.10.2026). Gibt das Event zur angeklickten Reservierung zurück."""
    # Mehrtägige Reservierung: alle Termine der Serie werden gemeinsam zu einer
    # Termin-Serie (verknüpfte Events). Tage, die der Kunde nicht bucht, vorher löschen.
    gruppe = [r]
    if r.serien_id:
        gruppe = db.query(Reservierung).filter(Reservierung.serien_id == r.serien_id)\
                   .order_by(Reservierung.datum).all()
    ev_serien_id = secrets.token_hex(8) if len(gruppe) > 1 else None
    import calendar_service
    events, ziel_ev = [], None
    for res in gruppe:
        ev = Event(
            anlass=res.anlass or "—", datum=res.datum,
            startzeit=res.startzeit or "10:00", endzeit=res.endzeit or "16:00",
            veranstaltungsort=res.veranstaltungsort or "—", kunde_firma=res.kunde_firma,
            kunde_kontakt=res.kunde_kontakt, kunde_telefon=res.kunde_telefon, kunde_email=res.kunde_email,
            marke=res.marke, status="Gebucht", serien_id=ev_serien_id,
            # „Ballonkünstler“: Personal macht die Ballons → ein Künstler wird gebraucht,
            # sonst stünde das Event im Kalender wieder als (B) (Aykut 14.12.2026)
            anzahl_kuenstler=1 if (res.art or "") == "Ballonkünstler" else 0,
        )
        db.add(ev); events.append(ev)
        if res.id == r.id:
            ziel_ev = ev
            db.flush()      # ev.id für die Bastelsets unten
            # Recherchierte Bastelsets der Reservierung wandern ans neue Event
            from models import Bastelvorschlag
            for v in db.query(Bastelvorschlag).filter(
                    Bastelvorschlag.reservierung_id == res.id).all():
                v.event_id = ev.id
                v.reservierung_id = None
        if res.kalender_event_id:
            background_tasks.add_task(calendar_service.delete_event_async, res.kalender_event_id,
                                      res.marke, _kalender_titel(res, "Reservierung"))
        from routes.vorab import entwarnung_senden, reservierung_abschliessen
        db.flush()
        for aid in reservierung_abschliessen(db, res.id, gebucht=True,
                                             event_id=(ziel_ev.id if ziel_ev else None)):
            background_tasks.add_task(entwarnung_senden, aid, True)
        db.delete(res)
    # Kunde im CRM verknüpfen: Aus einem Akquise-Kontakt wird so ein gebuchter Kunde,
    # die Pipeline-Karte springt auf „Gebucht“ (wie beim Anlegen eines Events).
    for ev in events:
        link_kunde(db, ev, ev.kunde_firma, ev.kunde_kontakt, ev.kunde_telefon,
                   ev.kunde_email, ev.marke)
    db.commit()
    for ev in events:
        db.refresh(ev)
        background_tasks.add_task(calendar_service.sync_event_async, ev.id)
    return ziel_ev


# ── Events ─────────────────────────────────────────────────────────────────────

# Art-Kürzel aus Reservierung/Assistent → Aktionen im Event-Formular. Nur ein Vorschlag,
# Aykut prüft das Formular vor dem Speichern.
_ART_PRODUKTE = {"Z": ["Zaubershow"], "B": ["Ballonmodellage"],
                 "ZB": ["Zaubershow + Ballonmodellage"], "WORKSHOP": ["Zauberworkshop"],
                 "Z+DIV.": ["Zaubershow"], "ZB+DIV.": ["Zaubershow + Ballonmodellage"],
                 "Z+MINI-WORKSHOP": ["Zaubershow", "Mini-Workshop"],
                 "Z+MINI WORKSHOP": ["Zaubershow", "Mini-Workshop"]}


def _event_vorlage(q):
    """„Neues Event“ per Link vorbefüllen (Meldung „AB verschickt“ des Assistenten bei
    Privatkunden oder ohne passende Reservierung). Gespeichert wird erst auf Aykuts
    Klick, wie bei der Reservierungs-Vorlage."""
    def g(name):
        return (q.get(name) or "").strip()
    zeiten = set(ZEITEN)
    start, ende = g("startzeit"), g("endzeit")
    marke = g("marke").capitalize()
    hinweis = f"Aus der Auftragsbestätigung {g('ab_nummer')}".strip() if g("ab_nummer") else ""
    return _event_form_echo(
        None, g("datum"), g("anlass"), start if start in zeiten else "",
        ende if ende in zeiten else "", g("veranstaltungsort"), g("kunde_firma"),
        g("kunde_kontakt"), g("kunde_telefon"), g("kunde_email"),
        _ART_PRODUKTE.get(g("art").upper(), []), 0, 0, hinweis, False,
        marke if marke in ("Kindsalabim", "Knallfrosch") else "Kindsalabim", "Gebucht",
        privatkunde=(g("privat") == "1"))


def _weitere_tage(text: str) -> list[dict]:
    """`weitere_tage` aus dem AB-Fenster-Link des Assistenten (Vertrag 1.1a, 30.11.2026):
    „YYYY-MM-DD[ HH:MM[-HH:MM]]“, durch „;“ getrennt. Zeiten nur im Raster ZEITEN,
    unlesbare Einträge werden still übersprungen."""
    zeiten = set(ZEITEN)
    tage = []
    for teil in (text or "").split(";"):
        m = re.fullmatch(r"\s*(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2})(?:\s*-\s*(\d{2}:\d{2}))?)?\s*", teil)
        if not m:
            continue
        try:
            date.fromisoformat(m.group(1))
        except ValueError:
            continue
        start, ende = m.group(2) or "", m.group(3) or ""
        tage.append({"datum": m.group(1), "start": start if start in zeiten else "",
                     "ende": ende if ende in zeiten else "", "teamer": None, "kuenstler": None})
    return tage


@router.get("/events/new", response_class=HTMLResponse)
def event_new(request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
    q = request.query_params
    vorlage = _event_vorlage(q) if q.get("vorlage") else None
    weitere = _weitere_tage(q.get("weitere_tage", "")) if vorlage else []
    hinweis = ("Vorausgefüllt aus der Auftragsbestätigung. Bitte kurz prüfen und dann "
               "speichern.") if vorlage else None
    if weitere:
        hinweis += (f" {len(weitere) + 1} Termintage erkannt, die weiteren stehen unter "
                    "„Weitere Aktionstage“.")
    return templates.TemplateResponse("admin/event_form.html",
        tpl_context(request, event=vorlage, produkte_list=PRODUKTE_LIST, anlass_list=ANLASS_LIST,
                    kunden=kunden, error=None, vorlage_hinweis=hinweis, vorlage_tage=weitere))


@router.post("/events/new/aus-ab", response_class=HTMLResponse)
async def event_new_aus_ab(request: Request, db: Session = Depends(get_db),
                           _=Depends(get_admin_user)):
    """AB hochladen → „Neues Event“ vorausgefüllt (Aykut 26.11.2026). Das Event legt erst
    Aykut mit „Speichern“ an. Die PDF liegt ab hier schon im R2 (Aykut 09.12.2026) und
    wird beim Speichern als Auftragsbestätigung angehängt – kein zweites Hochladen."""
    from ab_vorfuellen import auslesen
    from choices import PRODUKT_SPARTE
    form = await request.form()
    datei = form.get("ab")
    kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
    try:
        inhalt = await datei.read() if datei and hasattr(datei, "read") else b""
        erg = auslesen(inhalt, PRODUKTE_LIST, set(PRODUKT_SPARTE)) if inhalt else None
    except Exception as e:
        print(f"[AB-VORFUELLEN] Lesen fehlgeschlagen: {type(e).__name__}: {e}")
        erg = None
    if not erg:
        return templates.TemplateResponse("admin/event_form.html",
            tpl_context(request, event=None, produkte_list=PRODUKTE_LIST, anlass_list=ANLASS_LIST,
                        kunden=kunden, error="Die Datei ließ sich nicht auslesen. Bitte eine "
                        "Auftragsbestätigung als PDF aus Lexoffice wählen."))
    tage = erg.get("tage") or []
    erster = tage[0] if tage else {}
    zeiten = set(ZEITEN)
    zeit = lambda z: z if z in zeiten else ""
    vorlage = _event_form_echo(
        None, erster.get("datum", ""), erg.get("anlass", ""), zeit(erster.get("start", "")),
        zeit(erster.get("ende", "")), erg.get("kunde_adresse", ""), erg.get("kunde_firma", ""),
        "", "", "", erg.get("produkte", []), erg.get("anzahl_teamer", 0),
        erg.get("anzahl_kuenstler", 0), "", False, erg.get("marke", "Kindsalabim"), "Gebucht",
        kunde_adresse=erg.get("kunde_adresse", ""))
    weitere = [{"datum": t["datum"], "start": zeit(t["start"]), "ende": zeit(t["ende"]),
                "teamer": t.get("teamer"), "kuenstler": t.get("kuenstler")}
               for t in tage[1:]]
    hinweis = (f"Vorausgefüllt aus {erg.get('ab_nummer') or 'der Auftragsbestätigung'}. Bitte "
               "prüfen und dann speichern. Die Firmenadresse ist die Rechnungsadresse: Findet das "
               "Event woanders statt, „Andere Veranstaltungsadresse“ ankreuzen.")
    if len(tage) > 1:
        hinweis += f" {len(tage)} Termintage erkannt, die weiteren stehen unter „Weitere Aktionstage“."
    for h in erg.get("hinweise", []):
        hinweis += f" {h}"
    ab_vorlage = _ab_vorlage_ablegen(inhalt, getattr(datei, "filename", ""))
    if ab_vorlage:
        hinweis += " Die Auftragsbestätigung wird beim Speichern automatisch angehängt."
    return templates.TemplateResponse("admin/event_form.html",
        tpl_context(request, event=vorlage, produkte_list=PRODUKTE_LIST, anlass_list=ANLASS_LIST,
                    kunden=kunden, error=None, vorlage_hinweis=hinweis, vorlage_tage=weitere,
                    ab_vorlage=ab_vorlage))


_AB_VORLAGE_KEY = re.compile(r"^ab-vorlage/[0-9a-f]{32}\.pdf$")


def _ab_vorlage_ablegen(inhalt: bytes, dateiname: str):
    """Ausgelesene AB im R2 ablegen, damit sie beim Speichern am Event hängt.
    None, wenn das Ablegen scheitert – dann bleibt es beim Hochladen von Hand."""
    import uuid
    from routes.fotos import _r2_put
    key = f"ab-vorlage/{uuid.uuid4().hex}.pdf"
    try:
        if not _r2_put(key, inhalt, "application/pdf"):
            return None
    except Exception as e:
        print(f"[AB-VORFUELLEN] Ablegen fehlgeschlagen: {type(e).__name__}: {e}")
        return None
    return {"key": key, "name": (dateiname or "Auftragsbestaetigung.pdf")[:200]}


def _ab_vorlage_anhaengen(db, events, key: str, name: str):
    """Die beim Ausfüllen abgelegte AB an alle neu angelegten Termintage hängen."""
    if not _AB_VORLAGE_KEY.match(key or ""):
        return
    jetzt = datetime.now().isoformat(timespec="seconds")
    for e in events:
        db.add(EventDatei(event_id=e.id, r2_key=key, filename=name or "Auftragsbestaetigung.pdf",
                          typ="auftragsbestaetigung", uploaded_at=jetzt))
    db.commit()


@router.get("/events/{event_id}/kopieren", response_class=HTMLResponse)
def event_kopieren(event_id: int, request: Request, db: Session = Depends(get_db),
                   _=Depends(get_admin_user)):
    """Neues-Event-Formular mit den Stammdaten eines bestehenden Events vorbefüllen –
    für Stammkunden, die dieselbe Aktion wieder buchen (z. B. jedes Jahr). Datum bleibt
    leer, Status startet bei „Gebucht"; Dienstleister, Checkliste, Bericht und
    Rechnungs-Status werden bewusst nicht übernommen."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev:
        raise HTTPException(404)
    kopie = _event_form_echo(
        None, "", ev.anlass or "", ev.startzeit or "", ev.endzeit or "",
        ev.veranstaltungsort or "", ev.kunde_firma or "", ev.kunde_kontakt or "",
        ev.kunde_telefon or "", ev.kunde_email or "",
        (ev.produkte or "").split(", ") if ev.produkte else [],
        ev.anzahl_teamer or 0, ev.anzahl_kuenstler or 0, ev.hinweise or "",
        bool(ev.material_mitnahme), ev.marke, "Gebucht",
        zaubershow_event=bool(ev.zaubershow_event),
        material_info=ev.material_info or "",
        transporter_angeboten=bool(ev.transporter_angeboten),
        ankunft_modus=ev.ankunft_modus or "auto", ankunft_text=ev.ankunft_text or "",
        treffpunkt=ev.treffpunkt or "", kunde_adresse=ev.kunde_adresse or "",
        vor_ort_name=ev.vor_ort_name or "", vor_ort_telefon=ev.vor_ort_telefon or "",
        weitere_ansprechpartner=ev.weitere_ansprechpartner,
        privatkunde=bool(ev.privatkunde))
    kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
    return templates.TemplateResponse("admin/event_form.html",
        tpl_context(request, event=kopie, produkte_list=PRODUKTE_LIST, anlass_list=ANLASS_LIST,
                    kunden=kunden, error=None))

def _event_form_echo(datum_d, datum, anlass, startzeit, endzeit, veranstaltungsort,
                     kunde_firma, kunde_kontakt, kunde_telefon, kunde_email, produkte,
                     anzahl_teamer, anzahl_kuenstler, hinweise, material_mitnahme,
                     marke, status, event_id=None, serien_id=None,
                     checkliste_uebersprungen=False, zaubershow_event=False,
                     material_info="", transporter_angeboten=False,
                     ankunft_modus="auto", ankunft_text="", treffpunkt="",
                     kunde_adresse="", vor_ort_name="", vor_ort_telefon="",
                     weitere_ansprechpartner=None, privatkunde=False,
                     show_startzeit="", show_endzeit="", interne_notiz=""):
    """Baut ein leichtes Objekt mit den eingegebenen Werten, damit das Formular bei
    einem Validierungsfehler die Eingaben behält (statt sie zu verlieren)."""
    from types import SimpleNamespace
    d = datum_d
    if d is None:
        try:
            d = date.fromisoformat(datum)
        except (ValueError, TypeError):
            d = None
    return SimpleNamespace(
        id=event_id, serien_id=serien_id, anlass=anlass, datum=d,
        startzeit=startzeit, endzeit=endzeit, veranstaltungsort=veranstaltungsort,
        kunde_firma=kunde_firma, kunde_adresse=kunde_adresse, kunde_kontakt=kunde_kontakt,
        kunde_telefon=kunde_telefon, kunde_email=kunde_email,
        vor_ort_name=vor_ort_name, vor_ort_telefon=vor_ort_telefon,
        weitere_ansprechpartner=weitere_ansprechpartner, privatkunde=privatkunde,
        produkte=", ".join(produkte), anzahl_teamer=anzahl_teamer,
        anzahl_kuenstler=anzahl_kuenstler, hinweise=hinweise, interne_notiz=interne_notiz,
        material_mitnahme=material_mitnahme, marke=marke, status=status,
        checkliste_uebersprungen=checkliste_uebersprungen,
        zaubershow_event=zaubershow_event,
        material_info=material_info, transporter_angeboten=transporter_angeboten,
        ankunft_modus=ankunft_modus, ankunft_text=ankunft_text, treffpunkt=treffpunkt,
        show_startzeit=show_startzeit, show_endzeit=show_endzeit,
    )


@router.post("/events/new")
def event_create(
    request: Request, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    anlass: str = Form(...), datum: str = Form(...),
    startzeit: str = Form(...), endzeit: str = Form(""),
    veranstaltungsort: str = Form(""), ort_abweichend: bool = Form(False),
    kunde_firma: str = Form(""), kunde_adresse: str = Form(""),
    kunde_kontakt: str = Form(""),
    kunde_telefon: str = Form(""), kunde_email: str = Form(""),
    vor_ort_name: str = Form(""), vor_ort_telefon: str = Form(""),
    wap_name: list = Form([]), wap_telefon: list = Form([]),
    produkte: list = Form([]), produkte_freitext: str = Form(""),
    anzahl_teamer: int = Form(0), anzahl_kuenstler: int = Form(0),
    hinweise: str = Form(""), interne_notiz: str = Form(""), material_mitnahme: bool = Form(False),
    material_info_choice: str = Form(""), material_info_text: str = Form(""),
    transporter_angeboten: bool = Form(False),
    ankunft_modus: str = Form("auto"), ankunft_text: str = Form(""), treffpunkt: str = Form(""),
    checkliste_uebersprungen: bool = Form(False), zaubershow_event: bool = Form(False),
    privatkunde: bool = Form(False),
    show_startzeit: str = Form(""), show_endzeit: str = Form(""),
    status: str = Form("Gebucht"),
    marke: str = Form("Kindsalabim"), crm_verknuepfen: bool = Form(False),
    extra_datum: list = Form([]), extra_startzeit: list = Form([]),
    extra_endzeit: list = Form([]),
    extra_teamer: list = Form([]), extra_kuenstler: list = Form([]),
    ab_vorlage_key: str = Form(""), ab_vorlage_name: str = Form(""),
):
    produkte = _mit_freitext(produkte, produkte_freitext)
    material_info = material_info_text.strip() if material_info_choice == "Sonstige" else material_info_choice
    wap_json = weitere_ap_json(wap_name, wap_telefon)
    # Veranstaltungsort = Firmenadresse, außer der Admin hat „andere Adresse" gewählt
    if not ort_abweichend:
        veranstaltungsort = (kunde_adresse or "").strip()
    datum_d, fehler = validate_event_form(datum, startzeit, endzeit, kunde_telefon, veranstaltungsort, produkte, zaubershow=zaubershow_event, abgesagt=(status == "Abgesagt"))
    fehler = fehler or _show_zeiten_fehler(show_startzeit, show_endzeit)
    extra_tage, extra_fehler = _parse_extra_tage(extra_datum, extra_startzeit, extra_endzeit, startzeit, endzeit)
    fehler = fehler or extra_fehler
    if fehler:
        kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
        echo = _event_form_echo(datum_d, datum, anlass, startzeit, endzeit, veranstaltungsort,
                                kunde_firma, kunde_kontakt, kunde_telefon, kunde_email, produkte,
                                anzahl_teamer, anzahl_kuenstler, hinweise, material_mitnahme,
                                marke, status, checkliste_uebersprungen=checkliste_uebersprungen,
                                zaubershow_event=zaubershow_event,
                                material_info=material_info, transporter_angeboten=transporter_angeboten,
                                ankunft_modus=ankunft_modus, ankunft_text=ankunft_text, treffpunkt=treffpunkt,
                                kunde_adresse=kunde_adresse, vor_ort_name=vor_ort_name,
                                vor_ort_telefon=vor_ort_telefon,
                                weitere_ansprechpartner=wap_json, privatkunde=privatkunde,
                                show_startzeit=show_startzeit, show_endzeit=show_endzeit,
                                interne_notiz=interne_notiz)
        ab_vorlage = ({"key": ab_vorlage_key, "name": ab_vorlage_name}
                      if _AB_VORLAGE_KEY.match(ab_vorlage_key or "") else None)
        return templates.TemplateResponse("admin/event_form.html",
            tpl_context(request, event=echo, produkte_list=PRODUKTE_LIST, kunden=kunden,
                        anlass_list=ANLASS_LIST, error=fehler, ab_vorlage=ab_vorlage))
    ev = Event(
        anlass=anlass, datum=datum_d, startzeit=startzeit, endzeit=endzeit,
        veranstaltungsort=veranstaltungsort, kunde_firma=kunde_firma,
        kunde_adresse=kunde_adresse.strip() or None,
        kunde_kontakt=kunde_kontakt, kunde_telefon=kunde_telefon,
        kunde_email=kunde_email,
        vor_ort_name=vor_ort_name.strip() or None, vor_ort_telefon=vor_ort_telefon.strip() or None,
        weitere_ansprechpartner=wap_json, privatkunde=privatkunde,
        produkte=", ".join(produkte),
        anzahl_teamer=anzahl_teamer, anzahl_kuenstler=anzahl_kuenstler,
        hinweise=hinweise, interne_notiz=interne_notiz.strip() or None,
        material_mitnahme=material_mitnahme,
        material_info=material_info, transporter_angeboten=transporter_angeboten,
        ankunft_modus=ankunft_modus, ankunft_text=ankunft_text.strip() or None,
        treffpunkt=treffpunkt.strip() or None,
        checkliste_uebersprungen=checkliste_uebersprungen,
        zaubershow_event=zaubershow_event,
        show_startzeit=show_startzeit.strip() or None, show_endzeit=show_endzeit.strip() or None,
        marke=marke, status=status
    )
    db.add(ev)
    if crm_verknuepfen:
        link_kunde(db, ev, kunde_firma, kunde_kontakt, kunde_telefon, kunde_email, marke)
    db.commit(); db.refresh(ev)
    # Mehrtägiges Event: weitere Termintage als verknüpfte Geschwister-Events anlegen
    geschwister = []
    if extra_tage:
        ev.serien_id = secrets.token_hex(8)
        # Teamer/Künstler je weiterem Tag (leer = wie der erste Tag), gleiche Reihenfolge
        # wie extra_tage: _parse_extra_tage überspringt nur Zeilen ohne Datum.
        def _zahl(liste, i):
            w = (liste[i] if i < len(liste) else "") or ""
            return int(w) if str(w).strip().isdigit() else None
        anzahlen = [(_zahl(extra_teamer, i), _zahl(extra_kuenstler, i))
                    for i, ds in enumerate(extra_datum) if (ds or "").strip()]
        for k, (d, sz, ez) in enumerate(extra_tage):
            sib = _neues_geschwister_event(ev, d, sz, ez, ev.serien_id)
            t_n, k_n = anzahlen[k] if k < len(anzahlen) else (None, None)
            if t_n is not None:
                sib.anzahl_teamer = t_n
            if k_n is not None:
                sib.anzahl_kuenstler = k_n
            db.add(sib); geschwister.append(sib)
        db.commit()
    _ab_vorlage_anhaengen(db, [ev] + geschwister, ab_vorlage_key, ab_vorlage_name)
    import calendar_service
    background_tasks.add_task(calendar_service.sync_event_async, ev.id)
    for sib in geschwister:
        background_tasks.add_task(calendar_service.sync_event_async, sib.id)
    return RedirectResponse(f"/admin/events/{ev.id}", status_code=303)

def _workflow_steps(ev, anfragen, externe_n=None):
    """Berechnet die 5 Workflow-Stufen samt Status für die Chevron-Leiste im Event-Detail
    (und die Mini-Variante auf der Dashboard-Karte).
    state: 'done' (grün/erledigt) · 'doing' (in Arbeit, grau) · 'todo' (offen, grau) · 'na' (nicht nötig).
    externe_n: Anzahl externer Teamer – wenn nicht mitgegeben (Event-Detail, 1 Event),
    aus ev.externe_teamer gelesen; im Dashboard-Massenaufruf wird die schon vorhandene
    Aggregat-Zahl übergeben, um eine Query pro Karte (N+1) zu vermeiden."""
    confirmed = [a for a in anfragen if a.status == "Ja"]
    if externe_n is None:
        externe_n = len(ev.externe_teamer or [])
    teamer_ok    = (sum(1 for a in confirmed if a.rolle_anfrage == "Teamer") + externe_n) >= ev.anzahl_teamer
    kuenstler_ok = sum(1 for a in confirmed if a.rolle_anfrage == "Künstler") >= ev.anzahl_kuenstler
    logistiker_ok = (not ev.material_mitnahme) or bool(ev.logistiker_id) or any(
        a.dienstleister.logistiker for a in confirmed if a.dienstleister)
    team_komplett = (bool(confirmed) or externe_n > 0) and teamer_ok and kuenstler_ok and logistiker_ok

    if (ev.zaubershow_event or ev.checkliste_uebersprungen) and not ev.cl_eingereicht_am:
                                  checkliste = ("na", "nicht nötig")
    elif ev.cl_eingereicht_am:    checkliste = ("done", "eingegangen")
    elif ev.checklist_token:      checkliste = ("doing", "abgeschickt")
    else:                         checkliste = ("todo", "offen")

    if ev.zaubershow_event:       team = ("na", "nicht nötig")
    elif team_komplett:           team = ("done", "Team komplett")
    elif anfragen:                team = ("doing", "angefragt")
    else:                         team = ("todo", "offen")

    if not ev.bestellung_noetig:  bestellungen = ("na", "nicht nötig")
    elif ev.material_bestellt:    bestellungen = ("done", "bestellt")
    else:                         bestellungen = ("todo", "offen")

    if ev.zaubershow_event:       briefing = ("na", "nicht nötig")
    elif ev.status in ("Briefing gesendet", "Abgeschlossen"): briefing = ("done", "gesendet")
    else:                         briefing = ("todo", "offen")
    abschluss = ("done", "abgeschlossen") if ev.status == "Abgeschlossen" else ("todo", "offen")

    steps = [
        {"key": "checkliste",   "label": "Checkliste",    "short": "Checkliste", "target": "wf-checkliste", "state": checkliste[0],   "tag": checkliste[1]},
        {"key": "team",         "label": "Team",         "short": "Team",       "target": "wf-team",       "state": team[0],         "tag": team[1], "open_anfragen": True},
        {"key": "bestellungen", "label": "Bestellungen",  "short": "Bestellung", "target": "bestellungen",   "state": bestellungen[0], "tag": bestellungen[1]},
        {"key": "briefing",     "label": "Briefing",      "short": "Briefing",   "target": "wf-briefing",   "state": briefing[0],     "tag": briefing[1]},
        {"key": "abschluss",    "label": "Abschluss",     "short": "Abschluss",  "target": "wf-abschluss",  "state": abschluss[0],    "tag": abschluss[1]},
    ]
    aktiv_idx = next((i for i, s in enumerate(steps) if s["state"] in ("todo", "doing")), len(steps) - 1)
    for i, s in enumerate(steps):
        s["active"] = (i == aktiv_idx)
    return steps


def _briefing_luecken(ev, anfragen) -> list:
    """Was vor dem Briefing noch fehlt – für die Rückfrage am Knopf „Briefing senden“
    (Aykut 21.11.2026: „Es fehlt noch 1 Teamer – trotzdem senden?“, auch offene Bestellung)."""
    zu = [a for a in anfragen if a.status == "Ja"]
    luecken = []
    if not ev.zaubershow_event:
        t = ev.anzahl_teamer - sum(1 for a in zu if a.rolle_anfrage == "Teamer") - len(ev.externe_teamer or [])
        k = ev.anzahl_kuenstler - sum(1 for a in zu if a.rolle_anfrage == "Künstler")
        if t > 0:
            luecken.append(f"Es fehlt noch {t} Teamer.")
        if k > 0:
            luecken.append(f"Es fehlt noch {k} Künstler.")
        if ev.material_mitnahme and not ev.logistiker_id and not any(
                a.dienstleister.logistiker for a in zu if a.dienstleister):
            luecken.append("Es ist noch kein Logistiker eingeteilt.")
    if ev.bestellung_noetig and not ev.material_bestellt:
        luecken.append("Die Bestellung ist noch offen.")
    return luecken


# ── Nachtrag aus einer Kundenmail (Link vom Anfrage-Assistenten) ──────────────
# Der Kunde schickt nach der AB neue Angaben (Adresse, Rechnungsadresse, Ansprech-
# partner vor Ort, Uhrzeit). Der Assistent öffnet diesen Link, Aykut prüft und
# speichert. Vertrag: SCHNITTSTELLEN.md 1.x „Nachtrag-Link“ / 2.2 (Fall Spiegelhoff,
# AB0650, Aykut 21.12.2026).

_NACHTRAG_FELDER = ("veranstaltungsort", "rechnungsadresse", "vor_ort_name",
                    "vor_ort_telefon", "startzeit")


def _nachtrag_suchen(db, q: dict) -> tuple:
    """(Treffer, Kandidaten). Stufen: event_id → AB-Nummer im Dateinamen einer
    angehängten AB → Datum + Kunden-Mail → Datum + Firma. Die erste Stufe mit genau
    einem Event gewinnt; findet eine Stufe mehrere, sind das die Kandidaten."""
    eid = (q.get("event_id") or "").strip()
    if eid.isdigit():
        ev = db.query(Event).filter(Event.id == int(eid)).first()
        if ev:
            return ev, []
    try:
        tag = date.fromisoformat((q.get("datum") or "").strip())
    except ValueError:
        tag = None
    stufen = []
    nr = (q.get("ab_nummer") or "").strip()
    if nr:
        s = (db.query(Event).join(EventDatei, EventDatei.event_id == Event.id)
             .filter(EventDatei.typ == "auftragsbestaetigung",
                     func.lower(EventDatei.filename).contains(nr.lower())))
        stufen.append(s)
        if tag:
            stufen.append(s.filter(Event.datum == tag))
    mail = (q.get("kunde_email") or "").strip().lower()
    firma = (q.get("kunde_firma") or "").strip().lower()
    if tag and mail:
        stufen.append(db.query(Event).filter(Event.datum == tag,
                                             func.lower(Event.kunde_email) == mail))
    if tag and firma:
        stufen.append(db.query(Event).filter(Event.datum == tag,
                                             func.lower(Event.kunde_firma) == firma))
    kandidaten = []
    for s in stufen:
        treffer = s.distinct().order_by(Event.datum, Event.startzeit).all()
        if len(treffer) == 1:
            return treffer[0], []
        if treffer and not kandidaten:
            kandidaten = treffer
    if not kandidaten and tag:
        kandidaten = (db.query(Event).filter(Event.datum == tag)
                      .order_by(Event.startzeit).all())
    return None, kandidaten


def _rechnung_text(ev) -> str:
    return ", ".join(p for p in (ev.cl_rechnung_firma, ev.cl_rechnung_strasse,
                                  ev.cl_rechnung_plz_ort) if p)


def _vor_ort_alt(ev) -> tuple:
    return (ev.cl_ansprechpartner_name or ev.vor_ort_name or "",
            ev.cl_ansprechpartner_mobil or ev.vor_ort_telefon or "")


@router.get("/events/nachtrag", response_class=HTMLResponse)
def nachtrag_form(request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    q = dict(request.query_params)
    neu = {f: (q.get(f) or "").strip() for f in _NACHTRAG_FELDER if (q.get(f) or "").strip()}
    ev, kandidaten = _nachtrag_suchen(db, q)
    if not ev:
        weiter = {k: v for k, v in q.items() if k != "event_id"}
        return templates.TemplateResponse("admin/nachtrag.html", tpl_context(
            request, ev=None, kandidaten=kandidaten, neu=neu, quelle=q.get("quelle", ""),
            such=q, weiter=weiter))
    vo_name, vo_tel = _vor_ort_alt(ev)
    alt = {"veranstaltungsort": ev.veranstaltungsort or "", "rechnungsadresse": _rechnung_text(ev),
           "vor_ort_name": vo_name, "vor_ort_telefon": vo_tel, "startzeit": ev.startzeit or ""}
    from routes.checklist import serie_von
    return templates.TemplateResponse("admin/nachtrag.html", tpl_context(
        request, ev=ev, kandidaten=[], neu=neu, alt=alt, quelle=q.get("quelle", ""),
        serie=serie_von(db, ev)))


@router.post("/events/{event_id}/nachtrag")
def nachtrag_speichern(
    event_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
    _=Depends(get_admin_user),
    felder: list = Form([]), veranstaltungsort: str = Form(""), rechnungsadresse: str = Form(""),
    vor_ort_name: str = Form(""), vor_ort_telefon: str = Form(""),
    startzeit: str = Form(""), endzeit: str = Form(""), alle_tage: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev:
        raise HTTPException(404)
    from routes.checklist import serie_von, ort_speichern
    tage = (serie_von(db, ev) if alle_tage == "Ja" else []) or [ev]
    for tag in tage:
        if "veranstaltungsort" in felder and veranstaltungsort.strip():
            tag.veranstaltungsort = veranstaltungsort.strip()
            # Briefing und Portal lesen die Anschrift aus den Checklisten-Feldern
            ort_speichern(tag, False, *_ort_aufteilen(veranstaltungsort))
        if "rechnungsadresse" in felder and rechnungsadresse.strip():
            name, strasse, plz_ort = _ort_aufteilen(rechnungsadresse)
            tag.cl_rechnung_firma = name or None
            tag.cl_rechnung_strasse = strasse or None
            tag.cl_rechnung_plz_ort = plz_ort or None
        if "vor_ort_name" in felder or "vor_ort_telefon" in felder:
            # Checkliste hat Vorrang im Briefing → dort mitändern, sonst bliebe der alte Wert
            if "vor_ort_name" in felder:
                tag.vor_ort_name = vor_ort_name.strip() or None
                if tag.cl_ansprechpartner_name:
                    tag.cl_ansprechpartner_name = vor_ort_name.strip()
            if "vor_ort_telefon" in felder:
                tag.vor_ort_telefon = vor_ort_telefon.strip() or None
                if tag.cl_ansprechpartner_mobil:
                    tag.cl_ansprechpartner_mobil = vor_ort_telefon.strip()
    # Neue Uhrzeit gilt nur für diesen Tag, nie für die ganze Serie (Aykut 21.12.2026)
    if "startzeit" in felder and startzeit:
        ev.startzeit = startzeit
        if endzeit:
            ev.endzeit = endzeit
    db.commit()
    import calendar_service
    for tag in tage:
        background_tasks.add_task(calendar_service.sync_event_async, tag.id)
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)


@router.get("/events/{event_id}", response_class=HTMLResponse)
def event_detail(request: Request, event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev:
        raise HTTPException(404)
    anfragen = db.query(Verfuegbarkeitsanfrage).options(
        joinedload(Verfuegbarkeitsanfrage.dienstleister)).filter(
        Verfuegbarkeitsanfrage.event_id == event_id).all()

    anfragen_ids = {a.dienstleister_id: a for a in anfragen}
    workflow = _workflow_steps(ev, anfragen)

    # Termin-Serie (mehrtägiges Event): alle Geschwister-Termine, chronologisch
    serie_events = []
    if ev.serien_id:
        serie_events = db.query(Event).filter(
            Event.serien_id == ev.serien_id).order_by(Event.datum).all()

    active = db.query(Dienstleister).filter(Dienstleister.aktiv == True).all()

    # Doppelbuchung: bestätigte Einsätze anderer Events am selben Tag
    gebucht_map = {}
    if ev.datum:
        konflikte = db.query(Verfuegbarkeitsanfrage).join(
            Event, Verfuegbarkeitsanfrage.event_id == Event.id).options(
            joinedload(Verfuegbarkeitsanfrage.event)).filter(
            Verfuegbarkeitsanfrage.status == "Ja",
            Verfuegbarkeitsanfrage.event_id != ev.id,
            Event.datum == ev.datum,
        ).all()
        for a in konflikte:
            gebucht_map[a.dienstleister_id] = a.event

    # Sperrzeiten-Konflikte: welche Dienstleister haben am Event-Datum eine Sperrzeit?
    sperrzeit_map = {}
    if ev.datum:
        sperrzeiten = db.query(DienstleisterSperrzeit).filter(
            DienstleisterSperrzeit.von_datum <= ev.datum,
            DienstleisterSperrzeit.bis_datum >= ev.datum,
        ).all()
        for sz in sperrzeiten:
            sperrzeit_map[sz.dienstleister_id] = sz

    # Empfehlungs-Ranking: nicht verfügbare (gebucht/Sperrzeit) ans Ende
    unavailable_ids = set(gebucht_map) | set(sperrzeit_map)
    needs_material = bool(ev.material_mitnahme)
    # Stammkunden-Bonus: wer bei anderen Events dieses Kunden schon zugesagt hat,
    # bekommt einen Score-Aufschlag + Hinweis in der Auswahlliste (kennt Kunde/Location).
    from sqlalchemy import or_
    kunde_filter = []
    if ev.kunde_id:
        kunde_filter.append(Event.kunde_id == ev.kunde_id)
    if (ev.kunde_firma or "").strip():
        kunde_filter.append(Event.kunde_firma == ev.kunde_firma)
    bekannt_beim_kunden = {}
    if kunde_filter:
        rows = (db.query(Verfuegbarkeitsanfrage.dienstleister_id, func.count())
                .join(Event, Verfuegbarkeitsanfrage.event_id == Event.id)
                .filter(or_(*kunde_filter), Event.id != ev.id,
                        Verfuegbarkeitsanfrage.status == "Ja")
                .group_by(Verfuegbarkeitsanfrage.dienstleister_id).all())
        bekannt_beim_kunden = dict(rows)
    ranked_teamer = rank_contractors([d for d in active if d.rolle in ("Teamer", "Beides")],
                                     ev.veranstaltungsort, needs_material, unavailable_ids,
                                     bekannt_beim_kunden)
    ranked_kuenstler = rank_contractors([d for d in active if d.rolle in ("Künstler", "Beides")],
                                        ev.veranstaltungsort, needs_material, unavailable_ids,
                                        bekannt_beim_kunden)
    # Passende Sparte (z. B. Kinderschminke) nach oben – stabil, Entfernungs-Reihenfolge
    # bleibt innerhalb der Gruppen erhalten. Niemand wird ausgeblendet.
    benoetigt_kuenstler = benoetigte_sparten(ev.produkte)
    if benoetigt_kuenstler:
        ranked_kuenstler.sort(key=lambda d: 0 if kuenstler_passt(d, benoetigt_kuenstler) else 1)

    # Auto-Nachbesetzung (Vorschlag mit 1-Klick): offene Lücken + bester freier Ersatz.
    # Greift bei jeder Lücke (Absage, abgelaufene Anfrage, Aufstockung) auf einem aktiven,
    # kommenden Event. Der Vorschlag ist nur eine Vorauswahl – die volle Auswahlliste bleibt darunter.
    confirmed_ja = [a for a in anfragen if a.status == "Ja"]
    conf_teamer = sum(1 for a in confirmed_ja if a.rolle_anfrage == "Teamer") + len(ev.externe_teamer or [])
    conf_kuenstler = sum(1 for a in confirmed_ja if a.rolle_anfrage == "Künstler")
    fehlend_teamer = max(0, (ev.anzahl_teamer or 0) - conf_teamer)
    fehlend_kuenstler = max(0, (ev.anzahl_kuenstler or 0) - conf_kuenstler)

    def _erster_freier(ranked, benoetigt=None):
        for d in ranked:
            if (d.id not in anfragen_ids and d.id not in unavailable_ids
                    and kuenstler_passt(d, benoetigt or set())):
                return d
        return None

    nachbesetzung_aktiv = (ev.status not in GESPERRTE_STATUS and not ev.zaubershow_event
                           and bool(ev.datum) and ev.datum >= date.today())
    vorschlag_teamer = _erster_freier(ranked_teamer) if (nachbesetzung_aktiv and fehlend_teamer) else None
    # Künstler-Vorschlag nur mit passender Sparte (sonst kein Vorschlag statt falschem).
    vorschlag_kuenstler = (_erster_freier(ranked_kuenstler, benoetigt_kuenstler)
                           if (nachbesetzung_aktiv and fehlend_kuenstler) else None)

    # "Länger nicht angefragt": letzte Anfrage je Dienstleister älter als 6 Monate
    grenze = date.today() - timedelta(days=180)
    letzte = db.query(Verfuegbarkeitsanfrage.dienstleister_id, func.max(Event.datum)).join(
        Event, Verfuegbarkeitsanfrage.event_id == Event.id).group_by(
        Verfuegbarkeitsanfrage.dienstleister_id).all()
    lange_her_ids = {did for did, last in letzte if last and last < grenze}

    # Kartendaten (Leaflet/OpenStreetMap) – Verortung: PLZ → PLZ in Straße → Stadtname
    event_coords = get_coords_for_address(ev.veranstaltungsort)
    karte_dienstleister = []
    karte_ohne_standort = []
    for d in active:
        c = get_coords_for_dienstleister(d)
        if c:
            karte_dienstleister.append({
                "name": f"{d.vorname} {d.nachname}", "lat": c[0], "lon": c[1],
                "rolle": d.rolle, "sparte": d.kuenstler_sparte or "", "logistiker": bool(d.logistiker),
                "stadt": d.stadt or "",
                "distanz": round(getattr(d, "rang_distanz_km", None)) if getattr(d, "rang_distanz_km", None) is not None else None,
            })
        else:
            karte_ohne_standort.append(f"{d.vorname} {d.nachname}")
    karte_data = {
        "event": list(event_coords) if event_coords else None,
        "ort": ev.veranstaltungsort or "",
        "dienstleister": karte_dienstleister,
    }

    planungsdateien = db.query(EventDatei).filter(
        EventDatei.event_id == event_id,
        EventDatei.typ == "planung"
    ).order_by(EventDatei.uploaded_at).all()
    planungs_urls = [(d, generate_presigned_url(d.r2_key)) for d in planungsdateien]

    # Fotos aus dem Eventbericht (vom Teamleiter im Portal hochgeladen)
    bericht_fotos = db.query(EventDatei).filter(
        EventDatei.event_id == event_id,
        EventDatei.typ == "bericht_foto"
    ).order_by(EventDatei.uploaded_at).all()
    bericht_foto_urls = [(d, generate_presigned_url(d.r2_key)) for d in bericht_fotos]

    ab_dateien = db.query(EventDatei).filter(
        EventDatei.event_id == event_id,
        EventDatei.typ == "auftragsbestaetigung"
    ).order_by(EventDatei.uploaded_at).all()
    ab_urls = [(d, generate_presigned_url(d.r2_key)) for d in ab_dateien]

    # Budget-Vorschläge aus der Auftragsbestätigung (Netto-Position der gebuchten
    # Künstler-Aktion × 80 %). Nur wenn eine AB vorliegt und Künstler-Aktionen gebucht
    # sind – tolerant: ein Parse-Fehler darf die Seite nie beeinträchtigen.
    # Ergebnis wird pro (AB-Datei, Aktionen) gecacht: sonst lädt JEDER Seitenaufruf
    # das komplette PDF aus R2 und parst es neu – unnötiger Speicher-/Zeitfresser
    # (Render-RAM-Limit 31.07.2026).
    from choices import PRODUKT_SPARTE
    ab_vorhanden = bool(ab_dateien)
    kuenstler_aktionen = [p for p in (ev.produkte or "").split(", ") if p in PRODUKT_SPARTE]
    ab_budget_vorschlaege = []
    if ab_dateien and kuenstler_aktionen:
        cache_key = (ab_dateien[0].r2_key, tuple(kuenstler_aktionen))
        if cache_key in _AB_BUDGET_CACHE:
            ab_budget_vorschlaege = _AB_BUDGET_CACHE[cache_key]
        else:
            try:
                from routes.fotos import download_file
                from ab_budget import budget_vorschlaege
                pdf_bytes = download_file(ab_dateien[0].r2_key)
                if pdf_bytes:
                    ab_budget_vorschlaege = budget_vorschlaege(pdf_bytes, kuenstler_aktionen)
                    if len(_AB_BUDGET_CACHE) > 500:   # Schutzkappe, Neustart leert ohnehin
                        _AB_BUDGET_CACHE.clear()
                    _AB_BUDGET_CACHE[cache_key] = ab_budget_vorschlaege
            except Exception as e:
                print(f"[AB-BUDGET] Parsen fehlgeschlagen (Event {event_id}): {e}")

    # Logistiker-Warnung: Material-Mitnahme nötig, aber weder ein Logistiker
    # zugesagt noch manuell einer zugewiesen (ev.logistiker_id)
    logistiker_zugesagt = any(
        a.dienstleister.logistiker for a in anfragen
        if a.status == "Ja" and a.dienstleister)
    logistiker_warnung = bool(ev.material_mitnahme and not ev.logistiker_id
                              and not logistiker_zugesagt)

    # Reservierung, die zu diesem Event gehört, aber nie umgewandelt wurde (Funke-Fall)
    from reservierung_abgleich import passende_reservierungen
    doppel_reservierungen = passende_reservierungen(db, ev)
    import calendar_service
    # Team-Bereich zweigeteilt (24.11.2026): Teamer links, Künstler je gebuchter Aktion rechts
    from choices import nach_status, kuenstler_gruppen, kuenstler_aktionen as _k_aktionen
    teamer_anfragen = nach_status([a for a in anfragen if a.rolle_anfrage != "Künstler"])
    aktion_sparten = {x: sorted(PRODUKT_SPARTE[x]) for x in _k_aktionen(ev.produkte)}

    return templates.TemplateResponse("admin/event_detail.html",
        tpl_context(request, ev=ev, anfragen=anfragen, anfragen_ids=anfragen_ids,
                    teamer_anfragen=teamer_anfragen,
                    kuenstler_gruppen=kuenstler_gruppen(ev.produkte, anfragen),
                    aktion_sparten=aktion_sparten,
                    doppel_reservierungen=doppel_reservierungen,
                    social_warnung=social_warnung(db, ev),
                    show_eigener_eintrag=calendar_service.zaubershow_eigener_eintrag(ev),
                    ranked_teamer=ranked_teamer, ranked_kuenstler=ranked_kuenstler,
                    gebucht_map=gebucht_map, planungs_urls=planungs_urls,
                    bericht_foto_urls=bericht_foto_urls,
                    ab_urls=ab_urls, logistiker_warnung=logistiker_warnung,
                    sperrzeit_map=sperrzeit_map, lange_her_ids=lange_her_ids,
                    karte_data=karte_data, karte_ohne_standort=karte_ohne_standort,
                    needs_material=needs_material, serie_events=serie_events,
                    nachbesetzung_aktiv=nachbesetzung_aktiv,
                    fehlend_teamer=fehlend_teamer, fehlend_kuenstler=fehlend_kuenstler,
                    vorschlag_teamer=vorschlag_teamer, vorschlag_kuenstler=vorschlag_kuenstler,
                    ab_vorhanden=ab_vorhanden, ab_budget_vorschlaege=ab_budget_vorschlaege,
                    workflow=workflow,
                    briefing_luecken=_briefing_luecken(ev, anfragen)))


@router.post("/events/{event_id}/serie/add")
def serie_tag_add(event_id: int, background_tasks: BackgroundTasks,
                  db: Session = Depends(get_db), _=Depends(get_admin_user),
                  neu_datum: str = Form(""), neu_startzeit: str = Form(""),
                  neu_endzeit: str = Form("")):
    """Fügt einem bestehenden Event nachträglich einen weiteren Termintag hinzu
    (legt eine Serie an, falls noch keine besteht)."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    tage, fehler = _parse_extra_tage([neu_datum], [neu_startzeit], [neu_endzeit],
                                     ev.startzeit, ev.endzeit)
    if fehler or not tage:
        return RedirectResponse(f"/admin/events/{event_id}?error=serie_datum", status_code=303)
    if not ev.serien_id:
        ev.serien_id = secrets.token_hex(8)
        db.flush()
    d, sz, ez = tage[0]
    # Neuer Termintag startet frisch als „Gebucht" – nicht den (evtl. weit fortgeschrittenen)
    # Status des Basis-Events erben, sonst wäre der neue Tag sofort „fertig"/gesperrt. (Review M2)
    sib = _neues_geschwister_event(ev, d, sz, ez, ev.serien_id, status="Gebucht")
    db.add(sib); db.commit(); db.refresh(sib)
    import calendar_service
    background_tasks.add_task(calendar_service.sync_event_async, sib.id)
    return RedirectResponse(f"/admin/events/{sib.id}", status_code=303)


@router.get("/events/{event_id}/edit", response_class=HTMLResponse)
def event_edit(request: Request, event_id: int, entsperrt: bool = False,
               db: Session = Depends(get_db), _=Depends(get_admin_user)):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if event_gesperrt(ev, entsperrt):
        return RedirectResponse(f"/admin/events/{event_id}?error=gesperrt", status_code=303)
    kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
    serie_count = db.query(Event).filter(Event.serien_id == ev.serien_id).count() if ev.serien_id else 0
    return templates.TemplateResponse("admin/event_form.html",
        tpl_context(request, event=ev, produkte_list=PRODUKTE_LIST, kunden=kunden,
                    anlass_list=ANLASS_LIST, error=None, entsperrt=entsperrt,
                    serie_count=serie_count))

@router.post("/events/{event_id}/edit")
def event_update(
    request: Request, event_id: int, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    anlass: str = Form(...), datum: str = Form(...),
    startzeit: str = Form(...), endzeit: str = Form(""),
    veranstaltungsort: str = Form(""), ort_abweichend: bool = Form(False),
    kunde_firma: str = Form(""), kunde_adresse: str = Form(""),
    kunde_kontakt: str = Form(""),
    kunde_telefon: str = Form(""), kunde_email: str = Form(""),
    vor_ort_name: str = Form(""), vor_ort_telefon: str = Form(""),
    wap_name: list = Form([]), wap_telefon: list = Form([]),
    produkte: list = Form([]), produkte_freitext: str = Form(""),
    anzahl_teamer: int = Form(0), anzahl_kuenstler: int = Form(0),
    hinweise: str = Form(""), interne_notiz: str = Form(""), material_mitnahme: bool = Form(False),
    material_info_choice: str = Form(""), material_info_text: str = Form(""),
    transporter_angeboten: bool = Form(False),
    ankunft_modus: str = Form("auto"), ankunft_text: str = Form(""), treffpunkt: str = Form(""),
    checkliste_uebersprungen: bool = Form(False), zaubershow_event: bool = Form(False),
    privatkunde: bool = Form(False),
    show_startzeit: str = Form(""), show_endzeit: str = Form(""),
    status: str = Form("Gebucht"),
    marke: str = Form("Kindsalabim"), crm_verknuepfen: bool = Form(False),
    entsperrt: bool = Form(False), serie_propagieren: bool = Form(False),
):
    produkte = _mit_freitext(produkte, produkte_freitext)
    wap_json = weitere_ap_json(wap_name, wap_telefon)
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if event_gesperrt(ev, entsperrt):
        return RedirectResponse(f"/admin/events/{event_id}?error=gesperrt", status_code=303)
    material_info = material_info_text.strip() if material_info_choice == "Sonstige" else material_info_choice
    if not ort_abweichend:
        veranstaltungsort = (kunde_adresse or "").strip()
    datum_d, fehler = validate_event_form(datum, startzeit, endzeit, kunde_telefon, veranstaltungsort, produkte, zaubershow=zaubershow_event, abgesagt=(status == "Abgesagt"))
    fehler = fehler or _show_zeiten_fehler(show_startzeit, show_endzeit)
    if fehler:
        kunden = db.query(Kunde).order_by(func.lower(Kunde.firma)).all()
        serie_count = db.query(Event).filter(Event.serien_id == ev.serien_id).count() if ev.serien_id else 0
        # Eingaben als Echo zurückgeben, damit nichts verloren geht (kein commit -> DB unberührt)
        echo = _event_form_echo(datum_d, datum, anlass, startzeit, endzeit, veranstaltungsort,
                                kunde_firma, kunde_kontakt, kunde_telefon, kunde_email, produkte,
                                anzahl_teamer, anzahl_kuenstler, hinweise, material_mitnahme,
                                marke, status, event_id=ev.id, serien_id=ev.serien_id,
                                checkliste_uebersprungen=checkliste_uebersprungen,
                                zaubershow_event=zaubershow_event,
                                material_info=material_info, transporter_angeboten=transporter_angeboten,
                                ankunft_modus=ankunft_modus, ankunft_text=ankunft_text, treffpunkt=treffpunkt,
                                kunde_adresse=kunde_adresse, vor_ort_name=vor_ort_name,
                                vor_ort_telefon=vor_ort_telefon,
                                weitere_ansprechpartner=wap_json, privatkunde=privatkunde,
                                show_startzeit=show_startzeit, show_endzeit=show_endzeit,
                                interne_notiz=interne_notiz)
        return templates.TemplateResponse("admin/event_form.html",
            tpl_context(request, event=echo, produkte_list=PRODUKTE_LIST, kunden=kunden,
                        anlass_list=ANLASS_LIST, error=fehler, serie_count=serie_count))
    alter_status = ev.status
    ev.datum = datum_d
    ev.anlass = anlass; ev.startzeit = startzeit
    ev.endzeit = endzeit; ev.veranstaltungsort = veranstaltungsort
    ev.kunde_firma = kunde_firma; ev.kunde_adresse = kunde_adresse.strip() or None
    ev.kunde_kontakt = kunde_kontakt
    ev.kunde_telefon = kunde_telefon; ev.kunde_email = kunde_email
    ev.vor_ort_name = vor_ort_name.strip() or None
    ev.vor_ort_telefon = vor_ort_telefon.strip() or None
    ev.weitere_ansprechpartner = wap_json
    ev.produkte = ", ".join(produkte); ev.anzahl_teamer = anzahl_teamer
    ev.anzahl_kuenstler = anzahl_kuenstler; ev.hinweise = hinweise
    ev.interne_notiz = interne_notiz.strip() or None
    ev.material_mitnahme = material_mitnahme; ev.marke = marke; ev.status = status
    ev.material_info = material_info; ev.transporter_angeboten = transporter_angeboten
    ev.ankunft_modus = ankunft_modus; ev.ankunft_text = ankunft_text.strip() or None
    ev.treffpunkt = treffpunkt.strip() or None
    ev.checkliste_uebersprungen = checkliste_uebersprungen
    ev.zaubershow_event = zaubershow_event
    ev.privatkunde = privatkunde
    ev.show_startzeit = show_startzeit.strip() or None
    ev.show_endzeit = show_endzeit.strip() or None
    if crm_verknuepfen:
        link_kunde(db, ev, kunde_firma, kunde_kontakt, kunde_telefon, kunde_email, marke)
    db.commit()
    # Status automatisch neu berechnen – aber nur, wenn er im Formular NICHT bewusst geändert
    # wurde (sonst würde eine manuelle Status-Wahl überschrieben). So schließt z. B. das
    # nachträgliche Setzen von „Zaubershow-Event" bei bereits gestellter Rechnung sofort ab.
    if status == alter_status:
        neu = auto_status(ev, db)
        if neu != ev.status:
            ev.status = neu
            db.commit()
    # Termin-Serie: gemeinsame Stammdaten auf die anderen Tage übernehmen (tagesspezifische
    # Felder – Datum/Uhrzeit/Status/Teamleiter/Checkliste/Bericht/Anfragen – bleiben unberührt)
    geschwister_sync = []
    if serie_propagieren and ev.serien_id:
        geschwister = db.query(Event).filter(
            Event.serien_id == ev.serien_id, Event.id != ev.id).all()
        for g in geschwister:
            g.kunde_firma = ev.kunde_firma; g.kunde_adresse = ev.kunde_adresse
            g.kunde_kontakt = ev.kunde_kontakt
            g.kunde_telefon = ev.kunde_telefon; g.kunde_email = ev.kunde_email
            g.vor_ort_name = ev.vor_ort_name; g.vor_ort_telefon = ev.vor_ort_telefon
            g.weitere_ansprechpartner = ev.weitere_ansprechpartner
            g.veranstaltungsort = ev.veranstaltungsort
            g.anlass = ev.anlass; g.marke = ev.marke; g.kunde_id = ev.kunde_id
            # Zaubershow-Kennzeichen gilt für die ganze Buchung – mit übernehmen (sonst
            # müsste man es pro Termintag einzeln setzen). Der Status bleibt pro Tag.
            g.zaubershow_event = ev.zaubershow_event
            g.privatkunde = ev.privatkunde   # Vorkasse gilt ebenfalls für die ganze Buchung
            geschwister_sync.append(g.id)
        db.commit()
    import calendar_service
    background_tasks.add_task(calendar_service.sync_event_async, event_id)
    for gid in geschwister_sync:
        background_tasks.add_task(calendar_service.sync_event_async, gid)
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

@router.post("/events/{event_id}/social-fotos")
def event_social_fotos(event_id: int, background_tasks: BackgroundTasks,
                       datei_ids: list = Form([]), db: Session = Depends(get_db),
                       _=Depends(get_admin_user)):
    """Ausgewählte Eventfotos als Quick-Post an die Social-Media-App übergeben.
    Beide Apps teilen denselben R2-Speicher – es wandert nur der Schlüssel, kein Bild."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev:
        raise HTTPException(404)
    ids = {int(x) for x in datei_ids if str(x).isdigit()}
    dateien = db.query(EventDatei).filter(
        EventDatei.event_id == event_id, EventDatei.typ == "bericht_foto",
        EventDatei.id.in_(ids)).all() if ids else []
    if not dateien:
        return RedirectResponse(f"/admin/events/{event_id}?social=keine_auswahl#wf-abschluss",
                                status_code=303)
    for d in dateien:
        background_tasks.add_task(social_quickpost_senden, d.id)
    return RedirectResponse(f"/admin/events/{event_id}?social={len(dateien)}#wf-abschluss",
                            status_code=303)


def social_quickpost_senden(datei_id: int):
    """Hintergrund-Versand an die Social-Media-App (eigene DB-Session, Fehler nur ins Log)."""
    import json
    import urllib.request
    import verbindungen
    from database import SessionLocal
    cfg = get_config()
    url, secret = cfg.get("social_api_url"), cfg.get("social_api_secret")
    db = SessionLocal()
    try:
        d = db.query(EventDatei).filter(EventDatei.id == datei_id).first()
        if not d or not d.event:
            return
        if not url or not secret:
            print("[SOCIAL] social_api_url/social_api_secret fehlen – Quick-Post nicht gesendet")
            verbindungen.protokollieren(
                "social.quickpost", False, None,
                "SOCIAL_API_URL oder SOCIAL_API_SECRET fehlt in Render.",
                f"event-{d.event_id}")
            return
        ev = d.event
        daten = {
            "foto": f"r2:{d.r2_key}",
            "kunde": ev.kunde_firma or "",
            "ort": _stadt_kurz(ev.veranstaltungsort),
            "anlass": ev.anlass or "",
            "datum": ev.datum.isoformat() if ev.datum else "",
            "aktionen": ev.produkte or "",
            "marke": ev.marke or "Kindsalabim",
            "kunde_nennen": (ev.cl_foto_freigabe == "Ja"),
            "quelle_id": f"event-{ev.id}-datei-{d.id}",
        }
        req = urllib.request.Request(
            url.rstrip("/") + "/api/quickpost",
            data=json.dumps(daten).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Social-Secret": secret})
        # Die Social-App lässt ihrer KI bis zu 60 s für den Text (Vertrag 3.3). Mit 30 s
        # brach die Events-App vorher ab und hielt ein angekommenes Foto für gescheitert.
        with urllib.request.urlopen(req, timeout=90) as resp:
            resp.read()
            status = getattr(resp, "status", None)
        d.social_gesendet_am = datetime.now().isoformat(timespec="seconds")
        db.commit()
        verbindungen.protokollieren("social.quickpost", True, status, "",
                                    f"event-{ev.id}")
    except Exception as e:
        db.rollback()
        print(f"[SOCIAL] Quick-Post für Datei {datei_id} fehlgeschlagen: {e}")
        verbindungen.protokollieren("social.quickpost", False, getattr(e, "code", None),
                                    f"Foto nicht angekommen: {str(e)[:200]}",
                                    f"datei-{datei_id}")
    finally:
        db.close()


def _stadt_kurz(ort: str) -> str:
    import calendar_service
    return calendar_service._stadt(ort or "")


# ── Rückmeldung der Social-App (Vertrag 1.3a, 04.12.2026) ─────────────────────
# Vorher erfuhr die Events-App nie, ob aus einem übergebenen Foto ein Post wurde.
SOCIAL_STATUS = {"freigegeben", "veroeffentlicht", "verworfen"}
_QUELLE_ID = re.compile(r"^event-(\d+)-datei-(\d+)$")


def social_status_verarbeiten(secret: str, daten) -> tuple:
    """Meldung der Social-App prüfen und am Foto speichern. Gibt (HTTP-Status,
    Antwort) zurück; jeder Aufruf landet im Verbindungs-Monitor (social.status)."""
    import hmac
    import verbindungen
    erwartet = get_config().get("social_api_secret") or ""
    bezug = ""

    def ende(code: int, antwort: dict, fehler: str = ""):
        verbindungen.protokollieren("social.status", code < 400, code, fehler, bezug)
        return code, antwort

    if not erwartet or not hmac.compare_digest(str(secret or ""), erwartet):
        return ende(401, {"detail": "Nicht autorisiert"}, verbindungen.fehlertext(401))
    if not isinstance(daten, dict):
        return ende(422, {"detail": "Kein JSON-Objekt"}, verbindungen.fehlertext(422))
    treffer = _QUELLE_ID.match(str(daten.get("quelle_id") or ""))
    status = daten.get("status")
    if not treffer or status not in SOCIAL_STATUS:
        return ende(422, {"detail": "quelle_id oder status ungültig"},
                    f"{verbindungen.fehlertext(422)} quelle_id={str(daten.get('quelle_id'))[:60]!r} "
                    f"status={str(status)[:30]!r}")
    event_id, datei_id = int(treffer.group(1)), int(treffer.group(2))
    bezug = f"event-{event_id}"
    db = SessionLocal()
    try:
        d = db.query(EventDatei).filter(EventDatei.id == datei_id,
                                        EventDatei.event_id == event_id).first()
        if not d:
            return ende(404, {"detail": "Foto nicht gefunden"},
                        f"Foto {daten.get('quelle_id')} gibt es in der Events-App nicht (mehr).")
        link = str(daten.get("link") or "").strip()
        d.social_status = status
        d.social_status_am = datetime.now().isoformat(timespec="seconds")
        d.social_link = link[:500] if link.startswith(("http://", "https://")) else None
        d.social_plattform = str(daten.get("plattform") or "")[:40] or None
        db.commit()
    finally:
        db.close()
    return ende(200, {"ok": True})


@router.post("/api/social/status")
async def api_social_status(request: Request):
    """Die Social-App meldet Freigabe, Veröffentlichung oder Verwerfen eines Posts."""
    from starlette.concurrency import run_in_threadpool
    try:
        daten = await request.json()
    except Exception:
        daten = None
    code, antwort = await run_in_threadpool(
        social_status_verarbeiten, request.headers.get("X-Social-Secret"), daten)
    return JSONResponse(antwort, status_code=code)


@router.post("/events/{event_id}/delete")
def event_delete(event_id: int, background_tasks: BackgroundTasks,
                 db: Session = Depends(get_db), user=Depends(nur_inhaber)):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if ev:
        import calendar_service
        from papierkorb import archive_event
        archive_event(db, ev, user.get("sub") or user.get("email"))  # Notfall-Sicherung vor dem Löschen
        background_tasks.add_task(calendar_service.delete_event_async, ev.kalender_event_id,
                                  ev.marke, _kalender_titel(ev))
        background_tasks.add_task(calendar_service.delete_event_async, ev.show_kalender_event_id,
                                  ev.marke, _kalender_titel(ev, "Zaubershow"))
        db.delete(ev); db.commit()
    return RedirectResponse("/admin/dashboard", status_code=303)


@router.get("/calendar-test")
def calendar_test(_=Depends(get_admin_user)):
    """Diagnose des Google-Kalender-Sync: zeigt, ob Credentials lesbar sind und
    ob der Zugriff auf den Kindsalabim-Kalender funktioniert."""
    import calendar_service as cs
    cfg = get_config()
    out = {
        "credentials_gesetzt": bool(cfg.get("google_calendar_credentials")),
        "kalender_kindsalabim": cfg.get("calendar_id_kindsalabim"),
        "kalender_knallfrosch": cfg.get("calendar_id_knallfrosch"),
    }
    try:
        svc = cs._service()
        out["service_gebaut"] = bool(svc)
        if svc:
            cid = cfg.get("calendar_id_kindsalabim")
            r = svc.events().list(calendarId=cid, maxResults=1).execute()
            out["kalender_zugriff"] = "ok"
            out["kalender_name"] = r.get("summary")
    except Exception as e:
        out["fehler"] = f"{type(e).__name__}: {e}"
    return JSONResponse(out)


# ── Status-Automatik ───────────────────────────────────────────────────────────

def auto_status(ev, db) -> str:
    """Berechnet automatischen Event-Status basierend auf dem Fortschritt."""
    # "Abgeschlossen" und "Abgesagt" sind final – nie automatisch überschreiben
    if ev.status in ("Abgeschlossen", "Abgesagt"):
        return ev.status
    # Reines Zaubershow-Event: kein Team/Briefing/Eventbericht – Abschluss allein über die Rechnung
    if ev.zaubershow_event and ev.rechnung_gestellt:
        return "Abgeschlossen"
    # Bericht da UND Rechnung gestellt = das Event hat stattgefunden und ist abgerechnet →
    # abschließen, egal ob das Briefing über die App ging (Aykut 12.12.2026, City Initiative:
    # Briefing nicht per App, Status blieb „Dienstleister angefragt“).
    if ev.bericht_eingereicht_am and ev.rechnung_gestellt:
        return "Abgeschlossen"
    if ev.status == "Briefing gesendet":
        return ev.status

    anfragen = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.event_id == ev.id).all()
    confirmed = [a for a in anfragen if a.status == "Ja"]

    teamer_ok    = (sum(1 for a in confirmed if a.rolle_anfrage == "Teamer") + len(ev.externe_teamer or [])) >= ev.anzahl_teamer
    kuenstler_ok = sum(1 for a in confirmed if a.rolle_anfrage == "Künstler")  >= ev.anzahl_kuenstler

    # Logistiker: nur nötig, wenn Material transportiert werden muss
    logistiker_ok = (not ev.material_mitnahme) or bool(ev.logistiker_id) or any(
        a.dienstleister.logistiker for a in confirmed if a.dienstleister)

    # Material: wenn eine Bestellung nötig ist, muss sie auch erledigt sein
    material_ok = (not ev.bestellung_noetig) or ev.material_bestellt

    checkliste_ok = bool(ev.cl_eingereicht_am or ev.checkliste_uebersprungen or ev.zaubershow_event)
    if teamer_ok and kuenstler_ok and logistiker_ok and material_ok and checkliste_ok:
        return "Planung fertig"
    if ev.cl_eingereicht_am:
        return "Checkliste eingegangen"
    if ev.checklist_token and not ev.cl_eingereicht_am:
        return "Checkliste geschickt"
    if anfragen:
        return "Dienstleister angefragt"
    return ev.status  # bleibt "Gebucht" / manuell gesetzt


# ── Verfügbarkeitsanfragen ─────────────────────────────────────────────────────

@router.post("/events/{event_id}/anfragen")
def send_anfragen(
    request: Request, event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    dienstleister_ids: list = Form([]),
    logistiker_ids: list = Form([]),
    rolle: str = Form("Teamer"),
    entsperrt: bool = Form(False),
    serie: bool = Form(False),
    direkt: bool = Form(False),
    budget: str = Form(""),
    einsatz_von: str = Form(""), einsatz_bis: str = Form(""),
    notiz: str = Form(""),
    aktion: str = Form(""),
    windhund_an: bool = Form(False),
    windhund_plaetze: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if event_gesperrt(ev, entsperrt):
        return RedirectResponse(f"/admin/events/{event_id}?error=gesperrt", status_code=303)
    if not dienstleister_ids:
        return RedirectResponse(f"/admin/events/{event_id}?error=keine_auswahl", status_code=303)
    # Für welche Aktion (nur Künstler): aus dem Link unter der Aktions-Überschrift; ist
    # nur eine Künstler-Aktion gebucht, steht sie fest. Unbekanntes wird nicht gespeichert.
    from choices import kuenstler_aktionen
    aktion_val = None
    if rolle == "Künstler":
        gebuchte = kuenstler_aktionen(ev.produkte)
        if aktion.strip() in gebuchte:
            aktion_val = aktion.strip()
        elif len(gebuchte) == 1:
            aktion_val = gebuchte[0]
    logi_ids = {int(x) for x in logistiker_ids}  # als Logistiker (Materialtransport) angefragt
    # Freitext-Hinweis für genau diese Anfrage (Aykut 18.11.2026): z. B. Aufteilung
    # "2 Std. Kinderschminken, 2 Std. Glitzertattoos" – landet im notiz-Feld, sichtbar
    # in Mail/Portal, nicht nur intern wie bisher.
    notiz_val = notiz.strip() or None
    # Künstler-Budget (pauschal, netto, inkl. Fahrtkosten) – leer/ungültig = keine Angabe.
    budget_val = None
    b = (budget or "").strip().replace("€", "").replace(",", ".").strip()
    if b:
        try:
            budget_val = round(float(b), 2)
        except ValueError:
            budget_val = None

    # Ziel-Termine: ganze Serie (alle Tage gleichzeitig anfragen) oder nur dieses Event.
    # Abgesagte/abgeschlossene Serientage überspringen – dafür braucht es keine Anfragen. (Review M3)
    if serie and ev.serien_id:
        ziel_events = db.query(Event).filter(
            Event.serien_id == ev.serien_id,
            Event.status.notin_(GESPERRTE_STATUS)).order_by(Event.datum).all()
    else:
        ziel_events = [ev]

    # Windhundprinzip (Aykut 08.12.2026): Sind mehr Teamer offen angefragt als Plätze
    # frei, bekommt die Anfrage-Mail einen deutlichen Hinweis. Nur Teamer – bei Künstlern
    # kennt die App die Plätze je Aktion nicht (zu viele Sonderfälle, Aykut).
    from besetzung import plaetze_frei
    frei = plaetze_frei(db, ev, rolle) if rolle == "Teamer" else None
    windhund = False
    if frei is not None and not direkt:
        schon = {a.dienstleister_id for a in db.query(Verfuegbarkeitsanfrage).filter(
            Verfuegbarkeitsanfrage.event_id == ev.id).all()}
        offen = db.query(Verfuegbarkeitsanfrage).filter(
            Verfuegbarkeitsanfrage.event_id == ev.id,
            Verfuegbarkeitsanfrage.rolle_anfrage == rolle,
            Verfuegbarkeitsanfrage.status == "Ausstehend").count()
        neu_n = len({int(x) for x in dienstleister_ids} - schon)
        windhund = (offen + neu_n) > frei
    # Windhundprinzip von Hand (Aykut 09.12.2026, Teamer UND Künstler): Häkchen + Platzzahl.
    # Die Runde bekommt eine gemeinsame Gruppe; je Termin nimmt das Portal nur so viele
    # Zusagen an (besetzung.zusage_pruefen). Ohne gültige Platzzahl kein Windhund.
    wh_gruppe, wh_plaetze = None, None
    if windhund_an and not direkt:
        try:
            wh_plaetze = int(windhund_plaetze.strip())
        except ValueError:
            wh_plaetze = None
        if wh_plaetze and wh_plaetze > 0:
            import uuid as _uuid
            wh_gruppe = _uuid.uuid4().hex
            windhund = True
        else:
            wh_plaetze = None

    base_url = str(request.base_url).rstrip("/")
    gesendet, fehler = 0, 0
    for did in dienstleister_ids:
        did = int(did)
        d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
        if not d:
            continue
        # "Ohne Mail" (Altbestand): nur bei echtem Versand wird eine gültige E-Mail benötigt.
        if not direkt and (not d.email or "@" not in d.email):
            fehler += 1
            print(f"[ANFRAGE] übersprungen, keine gültige E-Mail: DL {did}")
            continue
        # Auf welchen Ziel-Tagen besteht noch keine Anfrage für diesen Dienstleister?
        offene_tage = [ze for ze in ziel_events if not db.query(Verfuegbarkeitsanfrage).filter(
            Verfuegbarkeitsanfrage.event_id == ze.id,
            Verfuegbarkeitsanfrage.dienstleister_id == did).first()]
        if not offene_tage:
            continue
        # Direkt-Eintrag ohne Mail: als bereits zugesagt anlegen (Personal aus dem alten System).
        if direkt:
            from honorare import honorar_anlegen
            for ze in offene_tage:
                neu_a = Verfuegbarkeitsanfrage(
                    event_id=ze.id, dienstleister_id=did,
                    rolle_anfrage=rolle, aktion=aktion_val, status="Ja", als_logistiker=(did in logi_ids),
                    erstellt_am=datetime.now().strftime("%d.%m.%Y %H:%M"),
                    notiz=notiz_val or "Manuell als zugesagt eingetragen (ohne Mail)",
                    budget=budget_val,
                    einsatz_von=einsatz_von.strip() or None,
                    einsatz_bis=einsatz_bis.strip() or None,
                )
                db.add(neu_a)
                if did in logi_ids:
                    ze.logistiker_id = did  # direkt eingetragener Logistiker
                db.flush()                  # ids für die Honorarzeile
                honorar_anlegen(db, neu_a)
            db.commit()
            gesendet += 1
            continue
        # Versand pro Dienstleister absichern: ein einzelner Mailfehler darf weder die
        # ganze Aktion zum 500 bringen noch andere Anfragen zurückrollen. Die Anfragen
        # werden nur bei erfolgreichem Versand persistiert -> Fehlgeschlagene sind erneut sendbar.
        try:
            from auth import create_magic_token
            token = create_magic_token(d, db)
            magic_url = f"{base_url}/portal/auth/{token}"
            neue = []
            # Serie „nur komplett“ (Aykut 24.11.2026): alle Tage dieser Anfrage bekommen
            # einen gemeinsamen Schlüssel – die Person sagt im Portal einmal für alle zu/ab.
            import uuid as _uuid
            gruppe = _uuid.uuid4().hex if (ev.serie_komplett and len(offene_tage) > 1) else None
            for ze in offene_tage:
                a = Verfuegbarkeitsanfrage(
                    event_id=ze.id, dienstleister_id=did,
                    rolle_anfrage=rolle, aktion=aktion_val, status="Ausstehend", als_logistiker=(did in logi_ids),
                    komplett_gruppe=gruppe,
                    erstellt_am=datetime.now().strftime("%d.%m.%Y %H:%M"),
                    frist_datum=date.today() + timedelta(days=ANFRAGE_FRIST_TAGE),
                    budget=budget_val,
                    einsatz_von=einsatz_von.strip() or None,
                    einsatz_bis=einsatz_bis.strip() or None,
                    notiz=notiz_val,
                    windhund_gruppe=wh_gruppe,
                    windhund_plaetze=wh_plaetze,
                )
                db.add(a); db.flush()  # a.id für die Antwort-Links verfügbar machen
                neue.append((ze, a))
            # Eine Mail pro Dienstleister: bei mehreren Tagen die kombinierte Serien-Mail
            if len(neue) == 1:
                ze, a = neue[0]
                send_verfuegbarkeitsanfrage(d, ze, a.id, base_url, magic_url=magic_url,
                                            als_logistiker=(did in logi_ids), budget=budget_val,
                                            rolle=rolle, anfrage=a, windhund=windhund)
            else:
                send_serie_anfrage(d, [ze for ze, a in neue], base_url, magic_url=magic_url,
                                   budget=budget_val, rolle=rolle, anfragen=[a for ze, a in neue],
                                   windhund=windhund)
            db.commit()
            gesendet += 1
        except Exception as e:
            db.rollback()
            fehler += 1
            print(f"[ANFRAGE-MAIL FEHLER] DL {did} ({d.email}): {e}")
    for ze in ziel_events:
        ze.status = auto_status(ze, db)
    db.commit()
    if fehler:
        return RedirectResponse(
            f"/admin/events/{event_id}?gesendet={gesendet}&mailfehler={fehler}",
            status_code=303)
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

@router.post("/events/{event_id}/serie-komplett")
def set_serie_komplett(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    wert: str = Form(""),
):
    """Schalter „Nur komplett vergeben“ an der Termin-Serie – gilt für alle Termine
    der Serie und nur für Anfragen, die ab jetzt rausgehen (Aykut 24.11.2026)."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    an = (wert == "1")
    if ev.serien_id:
        for se in db.query(Event).filter(Event.serien_id == ev.serien_id).all():
            se.serie_komplett = an
    else:
        ev.serie_komplett = an
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)


@router.post("/events/{event_id}/material-bestellt")
def toggle_material_bestellt(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    bestellt: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    ev.material_bestellt = (bestellt == "1")
    db.commit()
    ev.status = auto_status(ev, db)
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#bestellungen", status_code=303)


@router.post("/events/{event_id}/bestellung-manuell")
def set_bestellung_manuell(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    wert: str = Form(""),
):
    """Hand-Schalter „Bestellung nötig für dieses Event“: ja / nein / "" (= Automatik)."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    ev.bestellung_manuell = wert if wert in ("ja", "nein") else None
    db.commit()
    ev.status = auto_status(ev, db)
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#bestellungen", status_code=303)

@router.post("/events/{event_id}/rechnung-gestellt")
def toggle_rechnung_gestellt(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    gestellt: str = Form(""), serie: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    wert = (gestellt == "1")
    # Standard (Häkchen gesetzt): eine Buchung = eine Rechnung → für ALLE Termintage der
    # Serie setzen. Häkchen entfernt: nur dieser Tag (getrennte Rechnungen je Aktionstag).
    # auto_status schließt danach jeden Tag ab, sobald DESSEN Bedingungen erfüllt sind
    # (reine Zaubershow sofort, sonst weiter erst mit Bericht).
    ziel = (db.query(Event).filter(Event.serien_id == ev.serien_id).all()
            if ev.serien_id and serie == "1" else [ev])
    for e in ziel:
        e.rechnung_gestellt = wert
    db.commit()
    for e in ziel:
        e.status = auto_status(e, db)
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

@router.post("/events/{event_id}/anfrage/{anfrage_id}/entfernen")
def anfrage_entfernen(
    event_id: int, anfrage_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
):
    """Einen Dienstleister vom Event entfernen (Anfrage löschen) – z. B. wenn er
    versehentlich eingetragen wurde. Betrifft nur diesen einen Termin(-tag); bei einer
    Serie bleiben die anderen Tage unberührt. War die Person Teamleiter/Logistiker
    dieses Events, werden diese Zuordnungen mitgelöst."""
    a = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.id == anfrage_id,
        Verfuegbarkeitsanfrage.event_id == event_id).first()
    if not a:
        raise HTTPException(404)
    ev = db.query(Event).filter(Event.id == event_id).first()
    _anfrage_loesen(db, a, ev)
    return RedirectResponse(f"/admin/events/{event_id}#wf-team", status_code=303)


def _anfrage_loesen(db, a, ev):
    """Anfrage löschen samt Teamleiter-/Logistiker-Zuordnung und erwartetem Honorar
    (außer es liegt schon eine Rechnung vor). Gemeinsam für Mülleimer und Zurückziehen."""
    did = a.dienstleister_id
    if ev and ev.teamleiter_id == did:
        ev.teamleiter_id = None
    if ev and ev.logistiker_id == did:
        ev.logistiker_id = None
    from honorare import honorar_entfernen
    honorar_entfernen(db, a)
    db.delete(a)
    db.commit()
    if ev:
        ev.status = auto_status(ev, db)
        db.commit()


# Gründe fürs Zurückziehen einer Anfrage (mit Aykut abgestimmt, 17.09.2026)
ZURUECKZIEHEN_GRUENDE = {
    "kunde":   "Der Kunde hat die Buchung geändert.",
    "planung": "Uns ist bei der Planung ein Fehler unterlaufen.",
    "besetzt": "Wir sind für diesen Einsatz schon vollständig besetzt.",
}
ZURUECKZIEHBAR = ("Ausstehend", "Ja", "Abgelaufen")


@router.post("/events/{event_id}/anfrage/{anfrage_id}/zurueckziehen")
def anfrage_zurueckziehen(
    event_id: int, anfrage_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    grund: str = Form("kunde"), zusatz: str = Form(""), bedarf_senken: bool = Form(False),
):
    """Anfrage zurückziehen UND dem Dienstleister Bescheid geben – der Gegenpart zum
    stillen Mülleimer. Bei schon gegebener Zusage ist das eine Stornierung der
    Bestellung (Einkaufs-AGB §5). Nachweis: Notiz an der Dienstleister-Karte, weil
    der Anfrage-Datensatz (Quelle des Dossiers) dabei gelöscht wird."""
    a = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.id == anfrage_id,
        Verfuegbarkeitsanfrage.event_id == event_id).first()
    if not a:
        raise HTTPException(404)
    ziel = f"/admin/events/{event_id}"
    if a.status not in ZURUECKZIEHBAR:        # hat selbst abgesagt → nichts zurückzuziehen
        return RedirectResponse(ziel + "#wf-team", status_code=303)
    ev = db.query(Event).filter(Event.id == event_id).first()
    d = a.dienstleister
    war_zugesagt = a.status == "Ja"
    rolle = a.rolle_anfrage
    grund_text = ZURUECKZIEHEN_GRUENDE.get(grund, ZURUECKZIEHEN_GRUENDE["kunde"])
    zusatz = zusatz.strip()

    _anfrage_loesen(db, a, ev)

    if ev and bedarf_senken:
        if rolle == "Künstler":
            ev.anzahl_kuenstler = max(0, (ev.anzahl_kuenstler or 0) - 1)
        else:
            ev.anzahl_teamer = max(0, (ev.anzahl_teamer or 0) - 1)
    if d and ev:
        zeile = (f"{date.today().strftime('%d.%m.%Y')}: Anfrage „{ev.anlass}“ "
                 f"({de_date(ev.datum)}) von uns zurückgezogen"
                 f"{' nach Zusage' if war_zugesagt else ''} – {grund_text}")
        d.notizen = (d.notizen.rstrip() + "\n" + zeile) if (d.notizen or "").strip() else zeile
    db.commit()

    mailfehler = False
    if d and ev:
        if d.email and "@" in d.email:
            try:
                from email_service import send_anfrage_zurueckgezogen
                send_anfrage_zurueckgezogen(d, ev, grund_text, war_zugesagt, zusatz)
            except Exception as e:
                print(f"[ZURUECKZIEHEN] Mail an DL {d.id} fehlgeschlagen: {e}")
                mailfehler = True
        else:
            mailfehler = True
    from urllib.parse import urlencode
    params = {"zurueckgezogen": d.vorname if d else ""}
    if mailfehler:
        params["mailfehler"] = 1
    return RedirectResponse(f"{ziel}?{urlencode(params)}#wf-team", status_code=303)

@router.post("/events/{event_id}/anfrage/{anfrage_id}/aendern")
def anfrage_aendern(
    event_id: int, anfrage_id: int, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    rolle: str = Form("Teamer"), budget: str = Form(""),
    als_logistiker: bool = Form(False), benachrichtigen: bool = Form(False),
    einsatz_von: str = Form(""), einsatz_bis: str = Form(""),
    notiz: str = Form(""),
):
    """Rolle, Budget und Logistik einer verschickten Anfrage nachträglich anpassen
    (z. B. als Teamerin + Logistikerin angefragt, eingesetzt als Kinderschminkerin).

    Zieht nach: Logistiker-Zuordnung am Event, Honorar-Schätzung (solange keine
    Rechnung erfasst ist) und – bei schon gegebener Zusage – eine korrigierte
    Bestellung, weil die alte sonst die falsche Vergütung nennt."""
    a = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.id == anfrage_id,
        Verfuegbarkeitsanfrage.event_id == event_id).first()
    if not a:
        raise HTTPException(404)
    ziel = f"/admin/events/{event_id}"
    if a.status not in ZURUECKZIEHBAR:
        return RedirectResponse(ziel + "#wf-team", status_code=303)
    ev, d = a.event, a.dienstleister

    neue_rolle = "Künstler" if rolle == "Künstler" else "Teamer"
    neues_budget = None
    if neue_rolle == "Künstler":
        b = (budget or "").replace("€", "").strip()
        if "," in b:                         # deutsches Format „1.200,00"
            b = b.replace(".", "").replace(",", ".")
        try:
            neues_budget = round(float(b), 2) if b else None
        except ValueError:
            neues_budget = a.budget          # unlesbar: bisherigen Wert behalten
    neue_notiz = notiz.strip() or None
    vorher = (a.rolle_anfrage, a.budget, bool(a.als_logistiker), a.einsatz_von, a.einsatz_bis, a.notiz)
    nachher = (neue_rolle, neues_budget, bool(als_logistiker),
               einsatz_von.strip() or None, einsatz_bis.strip() or None, neue_notiz)
    if vorher == nachher:
        return RedirectResponse(ziel + "#wf-team", status_code=303)

    (a.rolle_anfrage, a.budget, a.als_logistiker,
     a.einsatz_von, a.einsatz_bis, a.notiz) = nachher
    if ev and not als_logistiker and ev.logistiker_id == a.dienstleister_id:
        ev.logistiker_id = None

    from models import EventHonorar
    from honorare import schaetzung, lernfaktor
    h = db.query(EventHonorar).filter(EventHonorar.event_id == event_id,
                                      EventHonorar.dienstleister_id == a.dienstleister_id).first()
    if h and h.tatsaechlich is None and ev and d:
        h.geschaetzt = schaetzung(a, ev, d, lernfaktor(db))

    neue_bestellung = a.status == "Ja" and bool(a.bestellung_am)
    if neue_bestellung:
        a.bestellung_am = None               # sonst überspringt der Task (idempotent)
        a.bestellung_r2_key = None
    if ev:
        ev.status = auto_status(ev, db)
    db.commit()
    if neue_bestellung:
        from bestellung import bestellung_erzeugen_async
        background_tasks.add_task(bestellung_erzeugen_async, a.id)

    mailfehler = False
    if benachrichtigen and d and ev:
        try:
            if not (d.email and "@" in d.email):
                raise ValueError("keine gültige E-Mail")
            from email_service import send_anfrage_geaendert
            send_anfrage_geaendert(d, ev, a, neue_bestellung)
        except Exception as e:
            print(f"[ANFRAGE-AENDERN] Mail an DL {a.dienstleister_id} fehlgeschlagen: {e}")
            mailfehler = True
    from urllib.parse import urlencode
    params = {"geaendert": d.vorname if d else ""}
    if benachrichtigen:
        params["informiert"] = 1
    if mailfehler:
        params["mailfehler"] = 1
    return RedirectResponse(f"{ziel}?{urlencode(params)}#wf-team", status_code=303)


@router.post("/events/{event_id}/teamleiter")
def set_teamleiter(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    teamleiter_id: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    ev.teamleiter_id = int(teamleiter_id) if teamleiter_id else None
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

@router.post("/events/{event_id}/logistiker")
def set_logistiker(
    event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    logistiker_id: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    ev.logistiker_id = int(logistiker_id) if logistiker_id else None
    db.commit()
    ev.status = auto_status(ev, db)
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#wf-material", status_code=303)

def _material_foto(foto) -> tuple | None:
    """Optionales Handyfoto vom Material (Aykut 01.12.2026: Logistiker wollen sehen, wie
    viel es ist, um das Auto vorzubereiten). Gedreht wie aufgenommen, auf 1600 px
    verkleinert, als JPEG. Nicht gespeichert, nur Mail-Anhang. Unlesbar → None."""
    if not foto or not getattr(foto, "filename", ""):
        return None
    try:
        roh = foto.file.read()
        if not roh:
            return None
        from PIL import Image, ImageOps
        import io
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(roh))).convert("RGB")
        img.thumbnail((1600, 1600), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=True)
        return ("Material.jpg", buf.getvalue())
    except Exception as e:
        print(f"[MATERIAL-FOTO] nicht lesbar: {type(e).__name__}: {e}")
        return None


@router.post("/events/{event_id}/material-bereit")
def material_bereit(
    request: Request, event_id: int, background_tasks: BackgroundTasks,
    foto: UploadFile = File(None),
    db: Session = Depends(get_db), _=Depends(get_admin_user),
):
    """Markiert das Material als abholbereit und benachrichtigt den zugeteilten Logistiker."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if not ev.logistiker_id:
        return RedirectResponse(f"/admin/events/{event_id}?error=kein_logistiker#wf-material", status_code=303)
    ev.material_bereit = True
    mail_ok = False
    log = ev.logistiker
    if log and log.email and "@" in log.email and not ev.material_bereit_gesendet:
        try:
            from email_service import send_material_bereit
            send_material_bereit(ev, log, foto=_material_foto(foto))
            ev.material_bereit_gesendet = True
            mail_ok = True
        except Exception as e:
            print(f"[MATERIAL-BEREIT-MAIL FEHLER] Event {ev.id}: {e}")
    db.commit()
    flag = "material_bereit=1" if mail_ok else "material_bereit_nomail=1"
    return RedirectResponse(f"/admin/events/{event_id}?{flag}#wf-material", status_code=303)

@router.post("/events/{event_id}/checklist")
def send_checklist(
    request: Request, event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    entsperrt: bool = Form(False),
):
    import uuid
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if event_gesperrt(ev, entsperrt):
        return RedirectResponse(f"/admin/events/{event_id}?error=gesperrt", status_code=303)
    if not ev.kunde_email:
        return RedirectResponse(f"/admin/events/{event_id}?error=keine_email", status_code=303)
    # Serie: EINE Checkliste für alle Termintage. Jeder Tag bekommt einen eigenen,
    # gleichwertigen Link (die Statusanzeige je Tag hängt daran), verschickt wird
    # eine Mail mit allen Terminen.
    from routes.checklist import serie_von
    serie = serie_von(db, ev)
    for tag in (serie or [ev]):
        if not tag.checklist_token:
            tag.checklist_token = str(uuid.uuid4())
        # (Erneut) senden öffnet die Checkliste wieder: Der Kunde soll ausfüllen bzw.
        # abgleichen können. Vorhandene Angaben (z. B. vorab „selbst ausgefüllt")
        # bleiben erhalten und stehen im Kundenformular vorbefüllt.
        tag.cl_eingereicht_am = None
    db.commit()
    base_url = str(request.base_url).rstrip("/")
    from email_service import send_checklist_email
    send_checklist_email(ev, base_url, serie=serie or None)
    for tag in (serie or [ev]):
        tag.status = auto_status(tag, db)
    db.commit()
    return RedirectResponse(f"/admin/events/{event_id}?checklist_sent=1", status_code=303)


def _briefing_versenden_async(event_id: int, base_url: str):
    """Lädt die Planungsdateien aus R2 und verschickt das Briefing an alle Zusagen.
    Läuft als BackgroundTask mit eigener DB-Session – der R2-Download (bis 20 MB je
    Datei) und der Versand pro Empfänger blockieren so nicht mehr den Request. (Review H6)"""
    db = SessionLocal()
    try:
        ev = db.query(Event).filter(Event.id == event_id).first()
        if not ev:
            return
        confirmed = db.query(Verfuegbarkeitsanfrage).options(
            joinedload(Verfuegbarkeitsanfrage.dienstleister)).filter(
            Verfuegbarkeitsanfrage.event_id == event_id,
            Verfuegbarkeitsanfrage.status == "Ja").all()
        dienstleister = [a.dienstleister for a in confirmed if a.dienstleister]
        rollen = {a.dienstleister_id: a.rolle_anfrage for a in confirmed}
        zeiten = {a.dienstleister_id: einsatzzeit_text(a) for a in confirmed
                  if einsatzzeit_text(a)}
        planung = db.query(EventDatei).filter(
            EventDatei.event_id == event_id, EventDatei.typ == "planung").all()
        anhaenge = [(d.filename, download_file(d.r2_key)) for d in planung]
        anhaenge = [(fn, data) for fn, data in anhaenge if data]
        externe = db.query(ExternerTeamer).filter(ExternerTeamer.event_id == event_id).all()
        from notifications import get_setting
        from choices import BRIEFING_REGELN_DEFAULT
        from routes.wissen import anleitungen_fuer
        regeln = get_setting(db, "briefing_regeln", BRIEFING_REGELN_DEFAULT).strip() or None
        # Briefing zusätzlich als PDF an die Mail hängen – so kann der Teamer es
        # direkt aufs Handy speichern (offline, ohne Login).
        pdf_dabei = False
        try:
            from briefing_pdf import build_briefing_pdf
            pdf = build_briefing_pdf(ev, dienstleister, externe, regeln=regeln, rollen=rollen,
                             zeiten=zeiten)
            pdf_name = f"Briefing_{(ev.anlass or 'Event').replace(' ', '_')}_{ev.datum.strftime('%Y-%m-%d')}.pdf"
            anhaenge = (anhaenge or []) + [(pdf_name, pdf)]
            pdf_dabei = True
        except Exception as e:
            print(f"[BRIEFING-PDF FEHLER] Event {event_id}: {e}")
        try:
            send_briefing(dienstleister, ev, base_url, anhaenge or None, externe=externe,
                          regeln=regeln, pdf_hinweis=pdf_dabei, rollen=rollen,
                          zeiten=zeiten,
                          anleitungen=[(w.id, w.titel) for w in anleitungen_fuer(db, ev)])
        except Exception as e:
            print(f"[BRIEFING-VERSAND FEHLER] Event {event_id}: {e}")
    finally:
        db.close()


@router.post("/events/{event_id}/briefing")
def send_briefing_route(
    request: Request, event_id: int, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    entsperrt: bool = Form(False),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if event_gesperrt(ev, entsperrt):
        return RedirectResponse(f"/admin/events/{event_id}?error=gesperrt", status_code=303)
    base_url = str(request.base_url).rstrip("/")
    ev.status = "Briefing gesendet"
    ev.briefing_gesendet_am = datetime.now().isoformat(timespec="seconds")  # schaltet den Portal-Download frei
    db.commit()
    # Versand (R2-Download + Mails) im Hintergrund – die Seite kehrt sofort zurück.
    background_tasks.add_task(_briefing_versenden_async, event_id, base_url)
    return RedirectResponse(f"/admin/events/{event_id}?briefing_sent=1", status_code=303)


@router.get("/events/{event_id}/briefing/pdf")
def briefing_pdf_download(event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Briefing als PDF zum Download (z. B. für externe Agentur-Leute ohne Portal)."""
    from fastapi.responses import StreamingResponse
    from briefing_pdf import build_briefing_pdf
    import io
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    confirmed = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.event_id == event_id,
        Verfuegbarkeitsanfrage.status == "Ja").all()
    dienstleister = [a.dienstleister for a in confirmed if a.dienstleister]
    rollen = {a.dienstleister_id: a.rolle_anfrage for a in confirmed}
    zeiten = {a.dienstleister_id: einsatzzeit_text(a) for a in confirmed
              if einsatzzeit_text(a)}
    externe = db.query(ExternerTeamer).filter(ExternerTeamer.event_id == event_id).all()
    from notifications import get_setting
    from choices import BRIEFING_REGELN_DEFAULT
    regeln = get_setting(db, "briefing_regeln", BRIEFING_REGELN_DEFAULT).strip() or None
    pdf = build_briefing_pdf(ev, dienstleister, externe, regeln=regeln, rollen=rollen,
                             zeiten=zeiten)
    fname = f"Briefing_{(ev.anlass or 'Event').replace(' ', '_')}_{ev.datum.strftime('%Y-%m-%d')}.pdf"
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/events/{event_id}/extern-teamer")
def extern_teamer_add(event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
                      name: str = Form(""), telefon: str = Form("")):
    """Einmaligen (externen) Teamer fürs Event eintragen – erscheint in der Team-Liste."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if name.strip():
        db.add(ExternerTeamer(event_id=event_id, name=name.strip(), telefon=telefon.strip() or None))
        db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#wf-briefing", status_code=303)


@router.post("/events/{event_id}/extern-teamer/{teamer_id}/delete")
def extern_teamer_delete(event_id: int, teamer_id: int,
                         db: Session = Depends(get_db), _=Depends(get_admin_user)):
    t = db.query(ExternerTeamer).filter(
        ExternerTeamer.id == teamer_id, ExternerTeamer.event_id == event_id).first()
    if t:
        db.delete(t); db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#wf-briefing", status_code=303)


@router.post("/events/{event_id}/bestellungen")
def bestellung_add(event_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
                   bezeichnung: str = Form(""), betrag: str = Form("")):
    """Material-Bestellung zum Event eintragen (Bezeichnung + Betrag). Die Summe wird
    in der Buchhaltung als Materialkosten-Vorschlag angeboten."""
    from models import EventBestellung
    from routes.buchhaltung import parse_float
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    if bezeichnung.strip():
        db.add(EventBestellung(event_id=event_id, bezeichnung=bezeichnung.strip(),
                               betrag=parse_float(betrag),
                               erstellt_am=datetime.now().isoformat(timespec="seconds")))
        db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#bestellungen", status_code=303)


@router.post("/events/{event_id}/bestellungen/{best_id}/delete")
def bestellung_delete(event_id: int, best_id: int,
                      db: Session = Depends(get_db), _=Depends(get_admin_user)):
    from models import EventBestellung
    b = db.query(EventBestellung).filter(
        EventBestellung.id == best_id, EventBestellung.event_id == event_id).first()
    if b:
        db.delete(b); db.commit()
    return RedirectResponse(f"/admin/events/{event_id}#bestellungen", status_code=303)


def _letztes_briefing_event(db: Session, ev: Event):
    """Jüngstes anderes Event desselben Kunden, das schon Briefing-Daten hat.
    Quelle für „Briefing übernehmen" bei Stammkunden (gleicher Ort/Ablauf wie immer).
    Kundenzuordnung über die CRM-Verknüpfung, sonst über den Firmennamen."""
    q = db.query(Event).filter(Event.id != ev.id,
                               Event.cl_eingereicht_am.isnot(None))
    if ev.kunde_id:
        q = q.filter(Event.kunde_id == ev.kunde_id)
    elif ev.kunde_firma:
        q = q.filter(Event.kunde_firma == ev.kunde_firma)
    else:
        return None
    return q.order_by(Event.datum.desc()).first()


def _ort_aufteilen(ort) -> tuple:
    """Event-Feld Veranstaltungsort → (Name, Straße, PLZ & Ort) fürs Briefing-Formular.
    „Schlosspark Heltorf, Am Froschenteich 18A, 40489 Düsseldorf": ab der PLZ ist es
    „PLZ & Ort", das Stück davor die Straße, alles noch davor der Name (Aykut 02.12.2026:
    bisher landete der Name in der Straße und die Straße bei PLZ & Ort)."""
    ort = (ort or "").strip()
    m = re.search(r"\b\d{5}\b", ort)
    if m:
        davor = [t.strip() for t in ort[:m.start()].split(",") if t.strip()]
        plz_ort = ort[m.start():].strip(" ,")
    else:
        teile = [t.strip() for t in ort.split(",") if t.strip()]
        if len(teile) >= 3:
            return teile[0], teile[1], ", ".join(teile[2:])
        davor, plz_ort = teile[:1], ", ".join(teile[1:])
    strasse = davor[-1] if davor else ""
    name = ", ".join(davor[:-1])
    return name, strasse, plz_ort


def _alte_checkliste_als_ort(vor: dict, quelle, firma: str):
    """Checklisten von vor dem 12.11.2026 (cl_ort_gleich leer) hatten nur einen Block
    „Veranstaltungsort“, gespeichert in cl_firma_name/cl_strasse/cl_plz_ort. Im Formular
    gehört das unter „Veranstaltungsort“, nicht unter „Firmendaten“ mit Haken „gleich“
    (Aykut 26.11.2026). Firmendaten = Firma aus dem Event, wie bei neuen Events."""
    if quelle.cl_ort_gleich is not None:
        return
    alt = [quelle.cl_firma_name or "", quelle.cl_strasse or "", quelle.cl_plz_ort or ""]
    if not any(alt):
        return
    vor.update(firma_name=firma or "", strasse="", plz_ort="", ort_gleich=False,
               ort_name=alt[0], ort_strasse=alt[1], ort_plz_ort=alt[2])


@router.get("/events/{event_id}/checklist/edit", response_class=HTMLResponse)
def briefing_edit(request: Request, event_id: int, uebernehmen: int = 0,
                  db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Admin-Formular, um die Checklisten-/Briefing-Daten (cl_*) selbst auszufüllen
    oder zu korrigieren – falls der Kunde die Checkliste nicht (rechtzeitig) schickt.
    Leere Felder werden aus den Event-Daten vorbelegt (Checklisten-Werte haben Vorrang).
    Mit ?uebernehmen=1 werden die Felder aus dem letzten Event desselben Kunden
    vorbefüllt – gespeichert wird erst beim Absenden des Formulars."""
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    from routes.checklist import serie_von
    name_def, strasse_def, plz_ort_def = _ort_aufteilen(ev.veranstaltungsort)
    vor = {
        "ansprechpartner_name":  ev.cl_ansprechpartner_name  or ev.vor_ort_name or ev.kunde_kontakt or "",
        "ansprechpartner_mobil": ev.cl_ansprechpartner_mobil or ev.vor_ort_telefon or ev.kunde_telefon or "",
        "firma_name":            ev.cl_firma_name or ev.kunde_firma or "",
        "strasse":               ev.cl_strasse or "",
        "plz_ort":               ev.cl_plz_ort or "",
        # Veranstaltungsort: alte Events (cl_ort_gleich None) mit ausgefüllter Anschrift
        # hatten dort schon den Ort → „gleich"; sonst aus dem Event-Feld Veranstaltungsort
        "ort_gleich":  ev.cl_ort_gleich if ev.cl_ort_gleich is not None else bool(ev.cl_strasse),
        "ort_name":    ev.cl_ort_name or ("" if ev.cl_ort_gleich or ev.cl_ort_strasse else name_def),
        "ort_strasse": ev.cl_ort_strasse or ("" if ev.cl_ort_gleich else strasse_def),
        "ort_plz_ort": ev.cl_ort_plz_ort or ("" if ev.cl_ort_gleich else plz_ort_def),
        "aufbauort":   ev.cl_aufbauort  or (ev.outdoor_indoor or ""),
        "verpflegung": ev.cl_verpflegung or "",
        "teamkleidung": ev.cl_teamkleidung or ("Ja" if ev.teamkleidung else ""),
        "parkplatz":   ev.cl_parkplatz or (ev.parkplatz or ""),
        "weitere_details": ev.cl_weitere_details or "",
    }
    _alte_checkliste_als_ort(vor, ev, ev.kunde_firma)
    quelle = _letztes_briefing_event(db, ev)
    uebernommen = bool(uebernehmen and quelle)
    if uebernommen:
        # Werte des Vorgänger-Events gewinnen – leere Felder dort lassen die Vorbelegung stehen.
        for ziel, feld in [
            ("ansprechpartner_name", "cl_ansprechpartner_name"),
            ("ansprechpartner_mobil", "cl_ansprechpartner_mobil"),
            ("firma_name", "cl_firma_name"), ("strasse", "cl_strasse"),
            ("plz_ort", "cl_plz_ort"), ("ort_name", "cl_ort_name"),
            ("ort_strasse", "cl_ort_strasse"), ("ort_plz_ort", "cl_ort_plz_ort"),
            ("aufbauort", "cl_aufbauort"),
            ("verpflegung", "cl_verpflegung"), ("teamkleidung", "cl_teamkleidung"),
            ("parkplatz", "cl_parkplatz"), ("weitere_details", "cl_weitere_details"),
        ]:
            wert = getattr(quelle, feld, None)
            if wert:
                vor[ziel] = wert
        if quelle.cl_ort_gleich is not None:
            vor["ort_gleich"] = quelle.cl_ort_gleich
        else:
            _alte_checkliste_als_ort(vor, quelle, ev.kunde_firma)
    return templates.TemplateResponse("admin/briefing_edit.html", tpl_context(
        request, ev=ev, vor=vor, quelle=quelle, uebernommen=uebernommen,
        serie=serie_von(db, ev)))


@router.post("/events/{event_id}/checklist/edit")
def briefing_edit_save(
    request: Request, event_id: int, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), _=Depends(get_admin_user),
    ansprechpartner_name: str = Form(""), ansprechpartner_mobil: str = Form(""),
    firma_name: str = Form(""), strasse: str = Form(""), plz_ort: str = Form(""),
    ort_gleich: str = Form(""), ort_name: str = Form(""), ort_strasse: str = Form(""),
    ort_plz_ort: str = Form(""),
    aufbauort: list = Form([]), verpflegung: str = Form(""),
    teamkleidung: str = Form(""), parkplatz: str = Form(""),
    weitere_details: str = Form(""),
    wap_name: list = Form([]), wap_telefon: list = Form([]),
    alle_tage: str = Form(""),
):
    ev = db.query(Event).filter(Event.id == event_id).first()
    if not ev: raise HTTPException(404)
    from routes.checklist import ort_speichern, serie_von
    # Mehrtägig: standardmäßig für alle Termintage der Serie speichern, wie die
    # Kunden-Checkliste. Haken raus = nur dieser Tag (Aykut 02.12.2026).
    tage = (serie_von(db, ev) if alle_tage == "Ja" else []) or [ev]
    for tag in tage:
        tag.cl_ansprechpartner_name  = ansprechpartner_name
        tag.cl_ansprechpartner_mobil = ansprechpartner_mobil
        # Weitere Ansprechpartner: dasselbe Feld wie im Event-Formular (Aykut 25.11.2026)
        tag.weitere_ansprechpartner  = weitere_ap_json(wap_name, wap_telefon)
        tag.cl_firma_name            = firma_name
        tag.cl_strasse               = strasse
        tag.cl_plz_ort               = plz_ort
        ort_speichern(tag, ort_gleich == "Ja", ort_name, ort_strasse, ort_plz_ort)
        # Auf-/Abbauzeiten (cl_aufbau_*/cl_abbau_*) bleiben unangetastet – sie gehören der
        # Kunden-Checkliste; das Briefing nutzt sie nicht mehr.
        tag.cl_aufbauort             = ", ".join(aufbauort)
        tag.cl_verpflegung           = verpflegung
        tag.cl_teamkleidung          = teamkleidung
        tag.cl_parkplatz             = parkplatz
        tag.cl_weitere_details       = weitere_details.strip() or None
        # Markiert die Daten als vorhanden (Workflow „eingegangen"); Kunden-Einreichzeit bleibt erhalten
        if not tag.cl_eingereicht_am:
            tag.cl_eingereicht_am = datetime.now().strftime("%d.%m.%Y %H:%M") + " (selbst ausgefüllt)"
    db.commit()
    for tag in tage:
        tag.status = auto_status(tag, db)
    db.commit()
    # Ansprechpartner vor Ort steht in der Kalenderbeschreibung → neu schreiben
    import calendar_service
    for tag in tage:
        background_tasks.add_task(calendar_service.sync_event_async, tag.id)
    return RedirectResponse(f"/admin/events/{event_id}?briefing_edit=1", status_code=303)


# ── Dienstleister Einladung ────────────────────────────────────────────────────

@router.post("/dienstleister/{did}/einladung")
def dienstleister_einladung(request: Request, did: int,
                             db: Session = Depends(get_db), _=Depends(get_admin_user)):
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)
    base_url = str(request.base_url).rstrip("/")
    from email_service import send_einladung
    send_einladung(d, base_url)
    # Gewerbeschein-Erinnerung starten: erste Mail 7 Tage nach der Einladung,
    # danach wöchentlich (Cron), bis der Schein hochgeladen/als vorliegend markiert ist.
    if not d.gewerbeschein_ok and d.gewerbeschein_erinnert_am is None:
        d.gewerbeschein_erinnert_am = date.today()
        db.commit()
    return RedirectResponse(f"/admin/dienstleister?einladung_sent={d.id}", status_code=303)


# ── Dienstleister ──────────────────────────────────────────────────────────────

def _dl_form_echo(form, bestehend=None):
    """Formular-Echo nach einem Validierungsfehler: gibt die EINGEGEBENEN Werte
    ans Template zurück, damit nichts verloren geht (vorher wurde das Formular
    leer neu gerendert). `bestehend` = DB-Objekt beim Bearbeiten – liefert die id
    (steuert Formular-Ziel und Löschen-Knopf) und die reinen Anzeige-Felder."""
    from types import SimpleNamespace

    def txt(name, default=""):
        return (form.get(name) or default).strip()

    def an(name):
        return form.get(name) is not None      # Checkbox angehakt?

    def zahl(name):
        roh = txt(name).replace(",", ".")
        try:
            return float(roh) if roh else None
        except ValueError:
            return None                        # ungültig → Feld bleibt leer

    bewertung = txt("lieferantenbewertung")
    return SimpleNamespace(
        id=getattr(bestehend, "id", None),
        vorname=txt("vorname"), nachname=txt("nachname"), email=txt("email"),
        telefon=txt("telefon"), strasse=txt("strasse"), plz=txt("plz"), stadt=txt("stadt"),
        rolle=txt("rolle", "Teamer"),
        kuenstler_sparte=_sparten_text(form.getlist("kuenstler_sparte")),
        lieferantenbewertung=int(bewertung) if bewertung.isdigit() else None,
        mobilitaet=txt("mobilitaet", "Auto"), kleidergroesse=txt("kleidergroesse"),
        geburtsdatum=parse_geburtsdatum(txt("geburtsdatum"))[1],
        aktiv=an("aktiv"), logistiker=an("logistiker"), fuehrerschein=an("fuehrerschein"),
        teamshirt_kindsalabim=an("teamshirt_kindsalabim"),
        teamshirt_knallfrosch=an("teamshirt_knallfrosch"),
        gebiet=txt("gebiet"), verfuegbarkeit=txt("verfuegbarkeit"),
        vertragstyp=txt("vertragstyp"),
        stundensatz_teamer=zahl("stundensatz_teamer"),
        stundensatz_kuenstler=zahl("stundensatz_kuenstler"),
        dsgvo_unterzeichnet=an("dsgvo_unterzeichnet"),
        gewerbeschein_vorliegt=an("gewerbeschein_vorliegt"),
        website=txt("website"), notizen=txt("notizen"),
        # reine Anzeige-Felder (nicht im Formular) – nur beim Bearbeiten vorhanden
        dsgvo_knallfrosch_am=getattr(bestehend, "dsgvo_knallfrosch_am", None),
        gewerbeschein_r2_key=getattr(bestehend, "gewerbeschein_r2_key", None),
    )


@router.get("/dienstleister", response_class=HTMLResponse)
def dienstleister_list(request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    all_d = db.query(Dienstleister).order_by(Dienstleister.nachname).all()
    return templates.TemplateResponse("admin/contractors.html",
        tpl_context(request, dienstleister=all_d))

# ── Stundensätze pflegen (alle auf einer Seite) ───────────────────────────────

STUNDENSATZ_STANDARD = 20.0   # Regelsatz Teamer (mit Aykut abgestimmt, 06.09.2026)


def _teamer_query(db):
    """Alle, die als Teamer eingesetzt werden – reine Künstler bleiben außen vor.

    Künstler bekommen keinen Stundensatz, sondern je Job eine Pauschale (das
    Budget an der Anfrage). Ein „Beides"-Eintrag arbeitet aber auch als Teamer
    und braucht den Satz."""
    return db.query(Dienstleister).filter(
        Dienstleister.aktiv == True,                                  # noqa: E712
        or_(Dienstleister.rolle == None, Dienstleister.rolle != "Künstler")  # noqa: E711
    ).order_by(Dienstleister.nachname, Dienstleister.vorname)


@router.get("/stundensaetze", response_class=HTMLResponse)
def stundensaetze_form(request: Request, gespeichert: int = -1,
                       db: Session = Depends(get_db), user=Depends(nur_inhaber)):
    """Sammel-Formular für die Teamer-Stundensätze.

    Ohne hinterlegten Satz entsteht weder eine Auto-Bestellung noch eine
    Honorar-Schätzung – deshalb sind leere Felder mit dem Regelsatz vorbelegt.
    Gespeichert wird ausschließlich, was hier sichtbar im Feld steht."""
    return templates.TemplateResponse("admin/stundensaetze.html",
        tpl_context(request, leute=_teamer_query(db).all(),
                    standard=STUNDENSATZ_STANDARD, gespeichert=gespeichert))


@router.post("/stundensaetze")
async def stundensaetze_speichern(request: Request, db: Session = Depends(get_db),
                                  user=Depends(nur_inhaber)):
    form = await request.form()
    geaendert = 0
    for d in _teamer_query(db).all():
        roh = (form.get(f"satz_{d.id}") or "").strip()
        try:
            wert = float(roh.replace(",", ".")) if roh else None
        except ValueError:
            continue          # unlesbare Eingabe: lieber den alten Wert behalten
        if wert != d.stundensatz_teamer:
            d.stundensatz_teamer = wert
            geaendert += 1
    db.commit()
    return RedirectResponse(f"/admin/stundensaetze?gespeichert={geaendert}",
                            status_code=303)


@router.get("/dienstleister/export.csv")
def dienstleister_export(db: Session = Depends(get_db), _=Depends(get_admin_user)):
    import io, csv
    from fastapi.responses import StreamingResponse
    alle = db.query(Dienstleister).order_by(Dienstleister.nachname).all()
    out = io.StringIO()
    out.write("sep=;\n")  # Excel-Hint
    w = csv.writer(out, delimiter=";")
    w.writerow([
        "Vorname", "Nachname", "E-Mail", "Telefon", "Straße", "PLZ", "Stadt",
        "Rolle", "Künstler-Sparte", "Lieferantenbewertung (1-10)", "Mobilität", "Kleidergröße", "Gebiet",
        "Verfügbarkeit", "Vertragstyp", "Stundensatz Teamer", "Stundensatz Künstler",
        "DSGVO", "Logistiker", "Führerschein", "Website", "Aktiv", "Notizen",
    ])
    for d in alle:
        def euro(v):
            return f"{v:.2f}".replace(".", ",") if v else ""
        w.writerow([
            d.vorname or "", d.nachname or "", d.email or "", d.telefon or "",
            d.strasse or "", d.plz or "", d.stadt or "", d.rolle or "",
            d.kuenstler_sparte or "",
            d.lieferantenbewertung or "", d.mobilitaet or "", d.kleidergroesse or "",
            d.gebiet or "", d.verfuegbarkeit or "", d.vertragstyp or "",
            euro(d.stundensatz_teamer), euro(d.stundensatz_kuenstler),
            "ja" if d.dsgvo_unterzeichnet else "nein",
            "ja" if d.logistiker else "nein",
            "ja" if d.fuehrerschein else "nein",
            d.website or "", "ja" if d.aktiv else "nein", d.notizen or "",
        ])
    content = "﻿" + out.getvalue()
    return StreamingResponse(
        io.BytesIO(content.encode("utf-8")),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=dienstleister.csv"},
    )

@router.get("/dienstleister/new", response_class=HTMLResponse)
def dienstleister_new(request: Request, _=Depends(get_admin_user)):
    return templates.TemplateResponse("admin/contractor_form.html",
        tpl_context(request, d=None, error=None))

@router.post("/dienstleister/new")
async def dienstleister_create(
    request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user),
    vorname: str = Form(...), nachname: str = Form(...),
    email: str = Form(...), telefon: str = Form(""),
    strasse: str = Form(""), plz: str = Form(""), stadt: str = Form(""),
    rolle: str = Form("Teamer"), kuenstler_sparte: list = Form([]),
    lieferantenbewertung: str = Form(""),
    mobilitaet: str = Form("Auto"), kleidergroesse: str = Form(""),
    geburtsdatum: str = Form(""),
    aktiv: bool = Form(False), logistiker: bool = Form(False),
    fuehrerschein: bool = Form(False),
    teamshirt_kindsalabim: bool = Form(False), teamshirt_knallfrosch: bool = Form(False),
    portal_passwort: str = Form(""),
    gebiet: str = Form(""), verfuegbarkeit: str = Form(""),
    vertragstyp: str = Form(""), stundensatz_teamer: str = Form(""),
    stundensatz_kuenstler: str = Form(""),
    dsgvo_unterzeichnet: bool = Form(False),
    gewerbeschein_vorliegt: bool = Form(False),
    website: str = Form(""), notizen: str = Form(""),
):
    existing = db.query(Dienstleister).filter(Dienstleister.email == email).first()
    fehler = None
    if existing:
        fehler = "E-Mail bereits vorhanden"
    else:
        fehler = validate_dienstleister_form(telefon, plz, stundensatz_teamer,
                                             stundensatz_kuenstler, portal_passwort,
                                             geburtsdatum)
    if fehler:
        # Eingaben zurück ins Formular spiegeln – sonst wäre alles Getippte weg
        return templates.TemplateResponse("admin/contractor_form.html",
            tpl_context(request, d=_dl_form_echo(await request.form()), error=fehler))
    pw_hash = hash_password(portal_passwort) if portal_passwort else None

    def _f(s):
        try: return float(s.replace(",", ".")) if s.strip() else None
        except: return None

    def _bew(s):
        return int(s) if s.strip() in [str(i) for i in range(1, 11)] else None

    d = Dienstleister(
        vorname=vorname, nachname=nachname, email=email, telefon=telefon,
        strasse=strasse, plz=plz, stadt=stadt, rolle=rolle,
        kuenstler_sparte=_sparten_text(kuenstler_sparte),
        lieferantenbewertung=_bew(lieferantenbewertung),
        mobilitaet=mobilitaet,
        kleidergroesse=kleidergroesse,
        geburtsdatum=parse_geburtsdatum(geburtsdatum)[1],
        aktiv=aktiv, logistiker=logistiker,
        fuehrerschein=fuehrerschein,
        teamshirt_kindsalabim=teamshirt_kindsalabim, teamshirt_knallfrosch=teamshirt_knallfrosch,
        password_hash=pw_hash,
        gebiet=gebiet.strip() or None, verfuegbarkeit=verfuegbarkeit.strip() or None,
        vertragstyp=vertragstyp.strip() or None,
        stundensatz_teamer=_f(stundensatz_teamer),
        stundensatz_kuenstler=_f(stundensatz_kuenstler),
        dsgvo_unterzeichnet=dsgvo_unterzeichnet,
        gewerbeschein_vorliegt=gewerbeschein_vorliegt,
        website=website.strip() or None, notizen=notizen.strip() or None,
    )
    db.add(d); db.commit()
    return RedirectResponse("/admin/dienstleister", status_code=303)

@router.get("/dienstleister/{did}", response_class=HTMLResponse)
def dienstleister_detail(request: Request, did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)
    anfragen = db.query(Verfuegbarkeitsanfrage).options(
        joinedload(Verfuegbarkeitsanfrage.event)).filter(
        Verfuegbarkeitsanfrage.dienstleister_id == did
    ).all()
    anfragen = sorted(anfragen, key=lambda a: a.event.datum or date.min, reverse=True)
    import scoring
    sc_werte = scoring.parse_werte(d.scoring_json)
    sc_score = scoring.gesamt_score(sc_werte)
    return templates.TemplateResponse("admin/contractor_detail.html",
        tpl_context(request, d=d, anfragen=anfragen,
                    sc_kriterien=scoring.KRITERIEN, sc_werte=sc_werte,
                    sc_score=sc_score, sc_ampel=scoring.ampel(sc_score),
                    sc_kritisch=scoring.KRITISCH, sc_warn=scoring.WARN,
                    sc_auspraegungen=scoring.AUSPRAEGUNGEN))


@router.post("/dienstleister/{did}/scoring")
async def dienstleister_scoring_save(request: Request, did: int,
                                     db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Speichert das Scheinselbstständigkeits-Scoring (Anwalts-System V7) aus der Karte."""
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)
    import json as _json
    import scoring
    form = await request.form()
    werte = {}
    for key, _, _gewicht in scoring.KRITERIEN:
        try:
            werte[key] = min(3, max(0, int(form.get(f"sc_{key}", "0"))))
        except (ValueError, TypeError):
            werte[key] = 0
    d.scoring_json = _json.dumps(werte)
    d.scoring_datum = date.today().isoformat()
    db.commit()
    return RedirectResponse(f"/admin/dienstleister/{did}?scoring=1#scoring", status_code=303)


@router.get("/dienstleister/{did}/dossier.pdf")
def dienstleister_dossier_pdf(did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Nachweis-Dossier: dokumentierte freie Auftragsannahme, Unterlagen-Status,
    komplette Anfrage-Historie und Sperrzeiten – für den Prüfungs-/Streitfall."""
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)
    anfragen = db.query(Verfuegbarkeitsanfrage).options(
        joinedload(Verfuegbarkeitsanfrage.event)).filter(
        Verfuegbarkeitsanfrage.dienstleister_id == did).all()
    sperrzeiten = db.query(DienstleisterSperrzeit).filter(
        DienstleisterSperrzeit.dienstleister_id == did
    ).order_by(DienstleisterSperrzeit.von_datum).all()
    import io
    from fastapi.responses import StreamingResponse
    from dossier_pdf import build_dossier_pdf
    pdf = build_dossier_pdf(d, anfragen, sperrzeiten)
    fname = f"Dossier_{d.vorname}_{d.nachname}.pdf".replace(" ", "_")
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/anfragen/{anfrage_id}/bestellung")
def anfrage_bestellung_view(anfrage_id: int, db: Session = Depends(get_db),
                            _=Depends(get_admin_user)):
    """Archivierte Auto-Bestellung (PDF) einer Zusage ansehen (Nachweis)."""
    a = db.query(Verfuegbarkeitsanfrage).filter(
        Verfuegbarkeitsanfrage.id == anfrage_id).first()
    if not a or not a.bestellung_r2_key:
        raise HTTPException(404, "Keine Bestellung archiviert.")
    from routes.fotos import generate_presigned_url
    url = generate_presigned_url(a.bestellung_r2_key)
    if not url:
        raise HTTPException(500, "Datei-Speicher nicht konfiguriert.")
    return RedirectResponse(url, status_code=307)


@router.post("/dienstleister/agb-anfrage")
def dienstleister_agb_anfrage(request: Request, db: Session = Depends(get_db),
                              _=Depends(get_admin_user)):
    """Schickt allen aktiven Dienstleistern OHNE AGB-Bestätigung das Anschreiben
    mit Link ins Portal (Bestands-Rollout, bewusst nur per Admin-Klick)."""
    base_url = str(request.base_url).rstrip("/")
    offene = db.query(Dienstleister).filter(
        Dienstleister.aktiv == True,                 # noqa: E712
        Dienstleister.agb_akzeptiert_am == None,     # noqa: E711
    ).all()
    from email_service import send_agb_anfrage
    count = 0
    for d in offene:
        if not (d.email and "@" in d.email):
            continue
        try:
            send_agb_anfrage(d, base_url)
            count += 1
        except Exception as e:
            print(f"AGB-Anschreiben fehlgeschlagen für {d.email}: {e}")
    return RedirectResponse(f"/admin/dienstleister?agb_angefragt={count}", status_code=303)

@router.get("/dienstleister/{did}/dsgvo.pdf")
def dienstleister_dsgvo_pdf(did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Nachweis-PDF der Online-DSGVO-Einwilligung – jederzeit aus der Karte abrufbar
    (wird aus den gespeicherten Einwilligungsdaten neu erzeugt)."""
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d or not (d.dsgvo_knallfrosch_am and d.dsgvo_kindsalabim_am):
        raise HTTPException(404, "Keine Online-Einwilligung hinterlegt.")
    import io
    from fastapi.responses import StreamingResponse
    from dsgvo_pdf import build_dsgvo_pdf
    pdf = build_dsgvo_pdf(d)
    fname = f"DSGVO-Einwilligung_{d.vorname}_{d.nachname}.pdf".replace(" ", "_")
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/dienstleister/{did}/edit", response_class=HTMLResponse)
def dienstleister_edit(request: Request, did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)
    return templates.TemplateResponse("admin/contractor_form.html",
        tpl_context(request, d=d, error=None))

@router.post("/dienstleister/{did}/edit")
async def dienstleister_update(
    request: Request, did: int, db: Session = Depends(get_db), user=Depends(get_admin_user),
    vorname: str = Form(...), nachname: str = Form(...),
    email: str = Form(...), telefon: str = Form(""),
    strasse: str = Form(""), plz: str = Form(""), stadt: str = Form(""),
    rolle: str = Form("Teamer"), kuenstler_sparte: list = Form([]),
    lieferantenbewertung: str = Form(""),
    mobilitaet: str = Form("Auto"), kleidergroesse: str = Form(""),
    geburtsdatum: str = Form(""),
    aktiv: bool = Form(False), logistiker: bool = Form(False),
    fuehrerschein: bool = Form(False),
    teamshirt_kindsalabim: bool = Form(False), teamshirt_knallfrosch: bool = Form(False),
    portal_passwort: str = Form(""),
    gebiet: str = Form(""), verfuegbarkeit: str = Form(""),
    vertragstyp: str = Form(""), stundensatz_teamer: str = Form(""),
    stundensatz_kuenstler: str = Form(""),
    dsgvo_unterzeichnet: bool = Form(False),
    gewerbeschein_vorliegt: bool = Form(False),
    website: str = Form(""), notizen: str = Form(""),
):
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if not d: raise HTTPException(404)

    fehler = validate_dienstleister_form(telefon, plz, stundensatz_teamer,
                                         stundensatz_kuenstler, portal_passwort,
                                         geburtsdatum)
    if fehler:
        # Eingaben zurück ins Formular spiegeln (nicht den alten DB-Stand zeigen)
        return templates.TemplateResponse("admin/contractor_form.html",
            tpl_context(request, d=_dl_form_echo(await request.form(), d), error=fehler))

    def _f(s):
        try: return float(s.replace(",", ".")) if s.strip() else None
        except: return None

    d.vorname = vorname; d.nachname = nachname; d.email = email
    d.telefon = telefon; d.strasse = strasse; d.plz = plz; d.stadt = stadt
    d.rolle = rolle; d.kuenstler_sparte = _sparten_text(kuenstler_sparte)
    d.lieferantenbewertung = (int(lieferantenbewertung)
                              if lieferantenbewertung.strip() in [str(i) for i in range(1, 11)] else None)
    d.mobilitaet = mobilitaet; d.kleidergroesse = kleidergroesse
    d.geburtsdatum = parse_geburtsdatum(geburtsdatum)[1]
    d.aktiv = aktiv; d.logistiker = logistiker; d.fuehrerschein = fuehrerschein
    d.teamshirt_kindsalabim = teamshirt_kindsalabim
    d.teamshirt_knallfrosch = teamshirt_knallfrosch
    d.gebiet = gebiet.strip() or None
    d.verfuegbarkeit = verfuegbarkeit.strip() or None
    d.vertragstyp = vertragstyp.strip() or None
    # Büro-Zugänge sehen die Stundensätze gar nicht – dann bleiben sie unangetastet,
    # statt beim Speichern geleert zu werden.
    if not ist_buero(db, user):
        d.stundensatz_teamer = _f(stundensatz_teamer)
        d.stundensatz_kuenstler = _f(stundensatz_kuenstler)
    d.dsgvo_unterzeichnet = dsgvo_unterzeichnet
    d.gewerbeschein_vorliegt = gewerbeschein_vorliegt
    d.website = website.strip() or None
    d.notizen = notizen.strip() or None
    if portal_passwort:
        d.password_hash = hash_password(portal_passwort)
    db.commit()
    return RedirectResponse("/admin/dienstleister", status_code=303)

@router.post("/dienstleister/{did}/delete")
def dienstleister_delete(did: int, db: Session = Depends(get_db), user=Depends(nur_inhaber)):
    d = db.query(Dienstleister).filter(Dienstleister.id == did).first()
    if d:
        from papierkorb import archive_dienstleister
        archive_dienstleister(db, d, user.get("sub") or user.get("email"))  # Notfall-Sicherung (inkl. Anfragen/Sperrzeiten)
        # Verknüpfte Daten zuerst lösen, sonst blockiert der Fremdschlüssel die Löschung
        db.query(Verfuegbarkeitsanfrage).filter(
            Verfuegbarkeitsanfrage.dienstleister_id == did).delete(synchronize_session=False)
        db.query(DienstleisterSperrzeit).filter(
            DienstleisterSperrzeit.dienstleister_id == did).delete(synchronize_session=False)
        # Teamleiter- und Logistiker-Verknüpfung an Events lösen (FK ohne Cascade)
        db.query(Event).filter(Event.teamleiter_id == did).update(
            {Event.teamleiter_id: None}, synchronize_session=False)
        db.query(Event).filter(Event.logistiker_id == did).update(
            {Event.logistiker_id: None}, synchronize_session=False)
        db.delete(d)
        db.commit()
    return RedirectResponse("/admin/dienstleister?geloescht=1", status_code=303)
