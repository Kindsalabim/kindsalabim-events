from fastapi import APIRouter, Request, Depends, Form, HTTPException, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from datetime import datetime
import json
import re
import uuid
from pathlib import Path
import bleach
from bleach.css_sanitizer import CSSSanitizer

from database import get_db
from models import Wissensartikel, Dienstleister, WissenDatei
from auth import get_admin_user, get_portal_user
from config import get_config

templates = Jinja2Templates(directory="templates")

ALLOWED_TAGS = list(bleach.sanitizer.ALLOWED_TAGS) + [
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "hr", "br",
    "img", "table", "thead", "tbody", "tr", "th", "td", "span", "div",
    "u", "s", "strong", "em", "blockquote", "ol", "ul", "li",
]
ALLOWED_ATTRS = {
    **bleach.sanitizer.ALLOWED_ATTRIBUTES,
    "a": ["href", "title", "target", "rel"],
    "img": ["src", "alt", "title", "width", "style"],
    "p": ["class", "style"], "span": ["class", "style"], "div": ["class", "style"],
    "h1": ["class", "style"], "h2": ["class", "style"], "h3": ["class", "style"],
    # data-list: Quill-Listen (bullet/ordered) und Checklisten (checked/unchecked)
    "li": ["class", "data-list"], "ol": ["class"], "ul": ["class"],
}
_CSS = CSSSanitizer(allowed_css_properties=["color", "background-color", "text-align", "font-weight", "text-decoration"])


def render_markdown(text: str) -> str:
    """Inhalt ist HTML (WYSIWYG/Import) – nur gegen XSS säubern, Farben + Bild-Daten erlauben."""
    return bleach.clean(text or "", tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS,
                        css_sanitizer=_CSS, protocols=["http", "https", "mailto", "data"],
                        strip=True)


def tpl_context(request, **kw):
    return {"request": request, "cfg": get_config(), **kw}


def breadcrumb(db, artikel):
    """Liste vom Wurzel-Element bis zum aktuellen (für Brotkrümel-Navigation)."""
    chain = []
    cur = artikel
    seen = set()
    while cur and cur.id not in seen:
        seen.add(cur.id)
        chain.insert(0, cur)
        cur = db.query(Wissensartikel).filter(Wissensartikel.id == cur.parent_id).first() if cur.parent_id else None
    return chain


# ── Admin ────────────────────────────────────────────────────────────────────

admin_router = APIRouter(prefix="/admin/wissen")


@admin_router.get("", response_class=HTMLResponse)
def wissen_browse_root(request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    kinder = db.query(Wissensartikel).filter(Wissensartikel.parent_id == None).order_by(
        Wissensartikel.sortierung, Wissensartikel.titel).all()
    gesamt = db.query(Wissensartikel).count()
    return templates.TemplateResponse("admin/wissen_browse.html",
        tpl_context(request, aktuell=None, kinder=kinder, pfad=[], inhalt_html=None, gesamt=gesamt))


@admin_router.get("/b/{aid}", response_class=HTMLResponse)
def wissen_browse(request: Request, aid: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    kinder = db.query(Wissensartikel).filter(Wissensartikel.parent_id == aid).order_by(
        Wissensartikel.sortierung, Wissensartikel.titel).all()
    return templates.TemplateResponse("admin/wissen_browse.html",
        tpl_context(request, aktuell=a, kinder=kinder, pfad=breadcrumb(db, a),
                    inhalt_html=render_markdown(a.inhalt) if a.inhalt else None, gesamt=None,
                    datei_fehler=_PDF_FEHLER.get(request.query_params.get("datei_fehler", ""))))


def _aktionen():
    from routes.admin import PRODUKTE_LIST
    return [p for p in PRODUKTE_LIST if p != "Kein Material"]


def _alle_als_parent_optionen(db):
    return db.query(Wissensartikel).order_by(Wissensartikel.titel).all()


@admin_router.get("/new", response_class=HTMLResponse)
def wissen_new(request: Request, parent: int = 0, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    return templates.TemplateResponse("admin/wissen_form.html",
        tpl_context(request, a=None, parent_vorauswahl=parent or None,
                    alle=_alle_als_parent_optionen(db), aktionen=_aktionen()))


@admin_router.post("/new")
def wissen_create(
    request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user),
    titel: str = Form(...), inhalt: str = Form(""),
    parent_id: str = Form(""), sichtbarkeit: str = Form("beide"),
    veroeffentlicht: bool = Form(False), sortierung: int = Form(0),
    cover_bild: str = Form(""), aktion: str = Form(""),
):
    now = datetime.now().isoformat(timespec="seconds")
    a = Wissensartikel(
        titel=titel.strip(), inhalt=inhalt,
        parent_id=int(parent_id) if parent_id.strip().isdigit() else None,
        sichtbarkeit=sichtbarkeit if sichtbarkeit in ("admin", "dienstleister", "beide") else "beide",
        veroeffentlicht=veroeffentlicht, sortierung=sortierung,
        cover_bild=cover_bild.strip() or None, aktion=aktion.strip() or None,
        erstellt_am=now, aktualisiert_am=now,
    )
    db.add(a); db.commit()
    ziel = f"/admin/wissen/b/{a.parent_id}" if a.parent_id else "/admin/wissen"
    return RedirectResponse(ziel, status_code=303)


@admin_router.get("/{aid}/edit", response_class=HTMLResponse)
def wissen_edit(request: Request, aid: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    return templates.TemplateResponse("admin/wissen_form.html",
        tpl_context(request, a=a, parent_vorauswahl=a.parent_id,
                    alle=[x for x in _alle_als_parent_optionen(db) if x.id != aid],
                    aktionen=_aktionen()))


@admin_router.post("/{aid}/edit")
def wissen_update(
    request: Request, aid: int, db: Session = Depends(get_db), _=Depends(get_admin_user),
    titel: str = Form(...), inhalt: str = Form(""),
    parent_id: str = Form(""), sichtbarkeit: str = Form("beide"),
    veroeffentlicht: bool = Form(False), sortierung: int = Form(0),
    cover_bild: str = Form(""), aktion: str = Form(""),
):
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    a.titel = titel.strip(); a.inhalt = inhalt
    a.parent_id = int(parent_id) if parent_id.strip().isdigit() else None
    a.sichtbarkeit = sichtbarkeit if sichtbarkeit in ("admin", "dienstleister", "beide") else "beide"
    a.veroeffentlicht = veroeffentlicht; a.sortierung = sortierung
    a.cover_bild = cover_bild.strip() or None
    a.aktion = aktion.strip() or None
    a.aktualisiert_am = datetime.now().isoformat(timespec="seconds")
    db.commit()
    ziel = f"/admin/wissen/b/{a.parent_id}" if a.parent_id else "/admin/wissen"
    return RedirectResponse(ziel, status_code=303)


_CHECK_RE = re.compile(r'data-list="(checked|unchecked)"')


def checkliste_umschalten(inhalt: str, nr: int, wert: str) -> str | None:
    """Setzt den nr-ten Checklisten-Punkt (Zählung wie in der Ansicht) auf wert.
    None, wenn es den Punkt nicht gibt."""
    if wert not in ("checked", "unchecked"):
        return None
    treffer = list(_CHECK_RE.finditer(inhalt or ""))
    if not 0 <= nr < len(treffer):
        return None
    m = treffer[nr]
    return inhalt[:m.start()] + f'data-list="{wert}"' + inhalt[m.end():]


@admin_router.post("/{aid}/check")
def wissen_check(aid: int, nr: int = Form(...), wert: str = Form(...),
                 db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Häkchen in der Ansicht setzen/entfernen, ohne den Editor zu öffnen."""
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    neu = checkliste_umschalten(a.inhalt, nr, wert)
    if neu is None: raise HTTPException(400)
    a.inhalt = neu
    a.aktualisiert_am = datetime.now().isoformat(timespec="seconds")
    db.commit()
    return {"ok": True}


# ── PDFs am Artikel (R2, wie die Event-Dateien) ──────────────────────────────

PDF_MAX_MB = 20
_PDF_FEHLER = {
    "kein_pdf": "Nur PDF-Dateien sind möglich.",
    "zu_gross": f"Die Datei ist zu groß (höchstens {PDF_MAX_MB} MB).",
    "leer": "Bitte zuerst eine PDF-Datei auswählen.",
    "speicher": "Hochladen hat nicht geklappt (Speicher nicht erreichbar). Bitte später noch einmal.",
}


def _r2_loeschen(keys):
    """R2-Objekte entfernen; Fehler nur schlucken, die Datenbank ist maßgeblich."""
    from routes.fotos import _r2_client
    client = _r2_client()
    if not client or not keys:
        return
    bucket = get_config()["r2_bucket"]
    for k in keys:
        try:
            client.delete_object(Bucket=bucket, Key=k)
        except Exception:
            pass


def _keys_mit_unterseiten(db, a) -> list:
    """R2-Keys aller PDFs dieses Artikels und seiner Unterseiten (die mitgelöscht werden)."""
    keys, stapel, gesehen = [], [a], set()
    while stapel:
        cur = stapel.pop()
        if cur.id in gesehen:
            continue
        gesehen.add(cur.id)
        keys += [d.r2_key for d in cur.dateien]
        stapel.extend(db.query(Wissensartikel).filter(Wissensartikel.parent_id == cur.id).all())
    return keys


@admin_router.post("/{aid}/dateien")
async def wissen_pdf_hochladen(aid: int, dateien: list[UploadFile] = File(default=[]),
                               db: Session = Depends(get_db), _=Depends(get_admin_user)):
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    zurueck = f"/admin/wissen/b/{aid}"
    gelesen = []
    for f in dateien:
        if not f.filename:
            continue
        data = await f.read()
        if not data:
            continue
        if not data.startswith(b"%PDF"):
            return RedirectResponse(f"{zurueck}?datei_fehler=kein_pdf#dateien", status_code=303)
        if len(data) > PDF_MAX_MB * 1024 * 1024:
            return RedirectResponse(f"{zurueck}?datei_fehler=zu_gross#dateien", status_code=303)
        gelesen.append((f.filename, data))
    if not gelesen:
        return RedirectResponse(f"{zurueck}?datei_fehler=leer#dateien", status_code=303)
    from routes.fotos import _r2_client
    client = _r2_client()
    if not client:
        return RedirectResponse(f"{zurueck}?datei_fehler=speicher#dateien", status_code=303)
    bucket = get_config()["r2_bucket"]
    jetzt = datetime.now().isoformat(timespec="seconds")
    for name, data in gelesen:
        key = f"wissen/{aid}/{uuid.uuid4().hex}.pdf"
        try:
            client.put_object(Bucket=bucket, Key=key, Body=data, ContentType="application/pdf")
        except Exception:
            db.commit()   # schon hochgeladene PDFs dieser Auswahl behalten
            return RedirectResponse(f"{zurueck}?datei_fehler=speicher#dateien", status_code=303)
        db.add(WissenDatei(artikel_id=aid, r2_key=key, filename=name[:200],
                           groesse=len(data), uploaded_at=jetzt))
    db.commit()
    return RedirectResponse(f"{zurueck}#dateien", status_code=303)


def _pdf_link(d):
    from routes.fotos import generate_presigned_url
    url = generate_presigned_url(d.r2_key)
    if not url:
        raise HTTPException(503, "Die Datei ist gerade nicht erreichbar.")
    return RedirectResponse(url, status_code=303)


@admin_router.get("/datei/{did}")
def wissen_pdf_oeffnen(did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    d = db.get(WissenDatei, did)
    if not d: raise HTTPException(404)
    return _pdf_link(d)


@admin_router.post("/datei/{did}/delete")
def wissen_pdf_loeschen(did: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    d = db.get(WissenDatei, did)
    if not d: raise HTTPException(404)
    aid, key = d.artikel_id, d.r2_key
    db.delete(d); db.commit()
    _r2_loeschen([key])
    return RedirectResponse(f"/admin/wissen/b/{aid}#dateien", status_code=303)


@admin_router.post("/{aid}/delete")
def wissen_delete(aid: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    parent = a.parent_id if a else None
    if a:
        keys = _keys_mit_unterseiten(db, a)
        db.delete(a); db.commit()
        _r2_loeschen(keys)
    return RedirectResponse(f"/admin/wissen/b/{parent}" if parent else "/admin/wissen", status_code=303)


@admin_router.post("/sichtbarkeit/{aid}")
def wissen_set_sichtbarkeit(aid: int, sichtbarkeit: str = Form(...),
                            db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Schnell-Umschalter inkl. aller Unterseiten."""
    a = db.query(Wissensartikel).filter(Wissensartikel.id == aid).first()
    if not a: raise HTTPException(404)
    if sichtbarkeit not in ("admin", "dienstleister", "beide"):
        sichtbarkeit = "admin"
    # rekursiv auf alle Nachfahren anwenden
    stapel = [a]
    while stapel:
        cur = stapel.pop()
        cur.sichtbarkeit = sichtbarkeit
        stapel.extend(db.query(Wissensartikel).filter(Wissensartikel.parent_id == cur.id).all())
    db.commit()
    return RedirectResponse(f"/admin/wissen/b/{aid}", status_code=303)


# ── Einmaliger Confluence-Import (aus wissen_seed.json) ───────────────────────

def _load_seed(db) -> bool:
    seed_path = Path(__file__).parent.parent / "wissen_seed.json"
    if not seed_path.exists():
        return False
    seed = json.loads(seed_path.read_text(encoding="utf-8"))
    root_pid = next((s["page_id"] for s in seed if s["parent_id"] is None), None)
    now = datetime.now().isoformat(timespec="seconds")
    pid_to_db = {}
    for s in seed:
        if s["page_id"] == root_pid:
            continue
        a = Wissensartikel(
            titel=s["title"], inhalt=s.get("inhalt") or "",
            sichtbarkeit="admin",          # sicherer Default – nichts an Dienstleister geleakt
            veroeffentlicht=True,
            sortierung=s.get("order", 0),
            cover_bild=s.get("cover_bild"),
            erstellt_am=now, aktualisiert_am=now,
        )
        db.add(a); db.flush()
        pid_to_db[s["page_id"]] = a.id
    for s in seed:
        if s["page_id"] == root_pid or s["page_id"] not in pid_to_db:
            continue
        ppid = s["parent_id"]
        if ppid and ppid != root_pid and ppid in pid_to_db:
            db.query(Wissensartikel).filter(Wissensartikel.id == pid_to_db[s["page_id"]]).update(
                {"parent_id": pid_to_db[ppid]})
    db.commit()
    return True


@admin_router.post("/import-seed")
def wissen_import_seed(db: Session = Depends(get_db), _=Depends(get_admin_user)):
    if db.query(Wissensartikel).count() > 0:
        return RedirectResponse("/admin/wissen?fehler=nicht_leer", status_code=303)
    if not _load_seed(db):
        return RedirectResponse("/admin/wissen?fehler=kein_seed", status_code=303)
    return RedirectResponse("/admin/wissen?import=ok", status_code=303)


@admin_router.post("/reimport")
def wissen_reimport(db: Session = Depends(get_db), _=Depends(get_admin_user)):
    """Verwirft ALLE Wissensartikel und lädt das Seed neu (überschreibt Anpassungen!)."""
    keys = [d.r2_key for d in db.query(WissenDatei).all()]
    db.query(WissenDatei).delete()
    db.query(Wissensartikel).delete()
    db.commit()
    _r2_loeschen(keys)
    if not _load_seed(db):
        return RedirectResponse("/admin/wissen?fehler=kein_seed", status_code=303)
    return RedirectResponse("/admin/wissen?import=ok", status_code=303)


# ── Portal (Dienstleister) ─────────────────────────────────────────────────────

portal_router = APIRouter(prefix="/portal/wissen")


def _portal_filter(q):
    return q.filter(
        Wissensartikel.veroeffentlicht == True,
        Wissensartikel.sichtbarkeit.in_(("dienstleister", "beide")),
    )


def anleitungen_fuer(db, event):
    """Für Dienstleister freigegebene Wissensartikel zu den gebuchten Aktionen des Events."""
    gebucht = [x.strip() for x in (event.produkte or "").split(",") if x.strip()]
    if not gebucht:
        return []
    return _portal_filter(db.query(Wissensartikel).filter(
        Wissensartikel.aktion.in_(gebucht))).order_by(Wissensartikel.titel).all()


@portal_router.get("", response_class=HTMLResponse)
def portal_wissen_root(request: Request, db: Session = Depends(get_db), user=Depends(get_portal_user)):
    kinder = _portal_filter(db.query(Wissensartikel).filter(Wissensartikel.parent_id == None)).order_by(
        Wissensartikel.sortierung, Wissensartikel.titel).all()
    return templates.TemplateResponse("portal/wissen_browse.html",
        tpl_context(request, aktuell=None, kinder=kinder, pfad=[], inhalt_html=None))


@portal_router.get("/{aid}", response_class=HTMLResponse)
def portal_wissen_node(request: Request, aid: int, db: Session = Depends(get_db), user=Depends(get_portal_user)):
    a = _portal_filter(db.query(Wissensartikel).filter(Wissensartikel.id == aid)).first()
    if not a:
        return RedirectResponse("/portal/wissen", status_code=303)
    kinder = _portal_filter(db.query(Wissensartikel).filter(Wissensartikel.parent_id == aid)).order_by(
        Wissensartikel.sortierung, Wissensartikel.titel).all()
    # Brotkrümel nur über sichtbare Vorfahren
    pfad = [x for x in breadcrumb(db, a) if x.veroeffentlicht and x.sichtbarkeit in ("dienstleister", "beide")]
    return templates.TemplateResponse("portal/wissen_browse.html",
        tpl_context(request, aktuell=a, kinder=kinder, pfad=pfad,
                    inhalt_html=render_markdown(a.inhalt) if a.inhalt else None))


@portal_router.get("/datei/{did}")
def portal_wissen_pdf(did: int, db: Session = Depends(get_db), user=Depends(get_portal_user)):
    """PDF nur, wenn der Artikel im Portal sichtbar ist."""
    d = db.get(WissenDatei, did)
    if not d or not _portal_filter(db.query(Wissensartikel).filter(
            Wissensartikel.id == d.artikel_id)).first():
        raise HTTPException(404)
    return _pdf_link(d)
