import base64
import json
import os
import re
import urllib.request
import urllib.error
from html import unescape, escape as _esc
from datetime import datetime
from config import get_config
from choices import (anfrage_ort, de_date, de_euro, plz_ort, rechnung_anschrift, sparte_label, weitere_ap_liste,
                     regeln_abschnitte, rollen_label, zeit_bis_text)


def _html_to_text(html: str) -> str:
    """Erzeugt eine lesbare Plain-Text-Version aus dem Mail-HTML. Ein Text-Teil
    neben dem HTML verbessert die Zustellbarkeit (multipart/alternative)."""
    text = re.sub(r'(?is)<(style|script|head)[^>]*>.*?</\1>', '', html)
    text = re.sub(r'(?is)<img[^>]*>', '', text)          # Inline-Logos etc. raus
    text = re.sub(r'(?i)<br\s*/?>', '\n', text)
    text = re.sub(r'(?i)</(p|div|tr|h[1-6]|li|table)>', '\n', text)
    text = re.sub(r'(?i)</td>', '  ', text)              # Tabellenzelle -> Abstand
    text = re.sub(r'(?s)<[^>]+>', '', text)              # restliche Tags
    text = unescape(text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

# Empfänger für den wöchentlichen CSV-Backup-Export
BACKUP_EMPFAENGER = "a.malca@kindsalabim.de"

# Antwortfrist für Verfügbarkeitsanfragen (Tage). EINE Quelle für Mailtext UND das
# in der DB gesetzte frist_datum, damit beide nie auseinanderlaufen. (Review H5)
ANFRAGE_FRIST_TAGE = 3

# Logos als Base64 (inline – funktioniert in allen E-Mail-Clients)
try:
    from logo_b64 import KS_B64, KF_B64, KS_W, KS_H, KF_W, KF_H
except ImportError:
    KS_B64 = KF_B64 = ""
    KS_W = KS_H = KF_W = KF_H = 0


def _absender(cfg: dict, marke: str | None) -> tuple[str, str | None]:
    """(From, Reply-To) je Marke. Knallfrosch-Kunden dürfen nichts von Kindsalabim
    sehen (Aykut 27.11.2026): Name „Knallfrosch Kinderevents“, Antworten an das
    Knallfrosch-Postfach. Die From-Adresse wechselt erst auf die Knallfrosch-Domain,
    wenn `mail_from_knallfrosch` gesetzt ist (Domain muss in Resend verifiziert sein,
    sonst lehnt Resend jede Mail ab)."""
    if marke == "Knallfrosch":
        adresse = cfg.get("mail_from_knallfrosch") or cfg["mail_from"]
        return (f"Knallfrosch Kinderevents <{adresse}>",
                cfg.get("mail_reply_to_knallfrosch") or "info@knallfrosch-kinderevents.de")
    return (f'{cfg.get("company_name", "Kindsalabim")} <{cfg["mail_from"]}>',
            cfg.get("mail_reply_to"))


def _deliver(to: str, subject: str, html: str, attachments=None, marke: str | None = None):
    """Verschickt eine E-Mail über die Resend HTTP-API (Render blockt ausgehendes SMTP).
    attachments: optionale Liste von (dateiname, bytes). marke: Absender je Marke."""
    cfg = get_config()
    api_key = cfg.get("resend_api_key")
    if not api_key:
        info = f" | Anhänge: {[a[0] for a in attachments]}" if attachments else ""
        print(f"[MOCK E-MAIL] An: {to} | Betreff: {subject}{info}")
        return

    absender, reply_to = _absender(cfg, marke)
    payload = {
        "from": absender,
        "to": [to],
        "subject": subject,
        "html": html,
        "text": _html_to_text(html),
    }
    if reply_to:
        payload["reply_to"] = reply_to
    if attachments:
        payload["attachments"] = [
            {"filename": fn, "content": base64.b64encode(data).decode()}
            for fn, data in attachments
        ]

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            # Cloudflare (vor Resend) blockt den Default-UA von urllib (Fehler 1010)
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Resend HTTP {e.code}: {body}") from None


def _send(to: str, subject: str, body_html: str, marke: str | None = None):
    _deliver(to, subject, body_html, marke=marke)

# Alias für die Test-Route
send_email = _send


def _logo_img(brand_color: str) -> str:
    """Gibt passendes Logo-Tag zurück (Base64 inline, transparent, für weißen Header).
    width/height als HTML-Attribute, damit auch Outlook die Größe respektiert."""
    is_kf = brand_color == "#1a7a1a"
    b64 = KF_B64 if is_kf else KS_B64
    w, h = (KF_W, KF_H) if is_kf else (KS_W, KS_H)
    alt = "Knallfrosch" if is_kf else "KindSalabim"
    if not b64:
        return ""
    return (f'<img src="data:image/png;base64,{b64}" alt="{alt}" width="{w}" height="{h}" '
            f'style="width:{w}px;height:{h}px;display:inline-block;border:0;outline:none;text-decoration:none;">')


def _logo_img_beide() -> str:
    """Beide Logos nebeneinander (für markenübergreifende Mails wie die Einladung –
    neue Dienstleister arbeiten für Kindsalabim UND Knallfrosch)."""
    ks, kf = _logo_img("#003864"), _logo_img("#1a7a1a")
    if not (ks and kf):
        return ks or kf
    return ('<table role="presentation" cellpadding="0" cellspacing="0" align="center"><tr>'
            f'<td style="padding-right:18px;vertical-align:middle;">{ks}</td>'
            f'<td style="border-left:1px solid #e5ebf4;padding-left:18px;vertical-align:middle;">{kf}</td>'
            '</tr></table>')


def _wrap(content: str, brand_color: str, cfg: dict, beide_logos: bool = False) -> str:
    """Hüllt E-Mail-Inhalt in ein sauberes HTML-Layout mit Logo.
    Footer/Absender markenabhängig – auf Knallfrosch-Mails wird Kindsalabim nicht erwähnt.
    beide_logos=True zeigt beide Marken (markenübergreifende Mails, z. B. Einladung)."""
    logo = _logo_img_beide() if beide_logos else _logo_img(brand_color)
    is_kf = brand_color == "#1a7a1a"
    if beide_logos:
        foot_title = "Kindsalabim & Knallfrosch Kinderevents"
        foot_name  = "Kindsalabim Kinderevents &amp; Knallfrosch Kinderevents"
        foot_addr  = cfg["company_address"]
        foot_mail  = cfg["company_email"]
    elif is_kf:
        foot_title = "Knallfrosch Kinderevents"
        foot_name  = "Malca &amp; Akmanoglu GbR · Knallfrosch Kinderevents"
        foot_addr  = "Charlottenweg 55, 45289 Essen"
        foot_mail  = "info@knallfrosch-kinderevents.de"
    else:
        foot_title = cfg["company_name"]
        foot_name  = cfg["company_name"]
        foot_addr  = cfg["company_address"]
        foot_mail  = cfg["company_email"]
    foot_phone = cfg.get("company_phone")
    return f"""<!DOCTYPE html>
<html lang="de">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:'Helvetica Neue',Helvetica,Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:32px 16px;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">

        <!-- Header mit Logo (weiß, dezente Markenlinie als Akzent) -->
        <tr>
          <td align="center" style="background:#ffffff;border-radius:12px 12px 0 0;border-bottom:3px solid {brand_color};padding:28px 36px 24px;text-align:center;">
            {logo if logo else f'<p style="margin:0;font-size:20px;font-weight:700;color:{brand_color};">{foot_title}</p>'}
          </td>
        </tr>

        <!-- Body -->
        <tr>
          <td style="background:#ffffff;padding:36px;border-radius:0 0 12px 12px;font-family:{_SCHRIFT};">
            {_mit_schrift(content)}
            <hr style="border:none;border-top:1px solid #f0f0f0;margin:32px 0">
            <p style="margin:0;font-family:{_SCHRIFT};font-size:12px;color:#9ca3af;line-height:1.6;">
              {foot_name} · {foot_addr}<br>
              <a href="mailto:{foot_mail}" style="color:#9ca3af;">{foot_mail}</a>
              {(' · ' + foot_phone) if foot_phone else ''}
            </p>
          </td>
        </tr>

      </table>
    </td></tr>
  </table>
</body>
</html>"""


_SCHRIFT = "'Helvetica Neue',Helvetica,Arial,sans-serif"


def _mit_schrift(html: str) -> str:
    """Schrift an jeden Absatz: Outlook erbt sie nicht vom <body> und zeigt sonst Times
    (Aykut 02.12.2026, Mail an Frau Renz: Anrede/Text in anderer Schrift als die Tabelle)."""
    return html.replace('<p style="', f'<p style="font-family:{_SCHRIFT};')


def _no_none(x) -> str:
    """Leerstring für None und für den (aus dem alten Formular-Bug) gespeicherten Text 'None'."""
    s = x if isinstance(x, str) else ("" if x is None else str(x))
    return "" if s.strip().lower() == "none" else s


def _info_row(label: str, value: str) -> str:
    # HTML-Escaping des Werts: cl_*-Felder etc. stammen z. T. aus der öffentlichen
    # Kunden-Checkliste und dürfen keinen HTML-Code in die Mail einschleusen.
    return f"""
    <tr>
      <td style="padding:8px 16px 8px 0;font-size:14px;color:#6b7280;white-space:nowrap;vertical-align:top;">{label}</td>
      <td style="padding:8px 0;font-size:14px;color:#111827;font-weight:500;">{_esc(_no_none(value)) or '–'}</td>
    </tr>"""


_ROT = "#c0473f"   # roter Akzent für das Kritische (Ankunft/Treffpunkt) – wie im PDF


def _info_row_rot(label: str, value: str) -> str:
    return f"""
    <tr>
      <td style="padding:8px 16px 8px 0;font-size:14px;font-weight:700;color:{_ROT};white-space:nowrap;vertical-align:top;">{label}</td>
      <td style="padding:8px 0;font-size:15px;color:#111827;font-weight:700;">{_esc(_no_none(value)) or '–'}</td>
    </tr>"""


def _notiz_block(notiz) -> str:
    """Freitext-Hinweis zu EINER Anfrage (Aykut 18.11.2026): z. B. Aufteilung „2 Std.
    Kinderschminken, 2 Std. Glitzertattoos" – eigener Kasten statt Tabellenzeile, weil
    der Text mehrzeilig sein kann und auffallen soll. Leer = kein Kasten."""
    txt = _no_none(notiz).strip()
    if not txt:
        return ""
    return f"""
    <div style="background:#fffbeb;border-left:3px solid #f59e0b;border-radius:0 8px 8px 0;padding:14px 18px;margin-bottom:20px;">
      <p style="margin:0;font-size:13px;font-weight:700;color:#92400e;">Hinweis für diesen Einsatz</p>
      <p style="margin:4px 0 0;font-size:14px;color:#78350f;line-height:1.5;">{_esc(txt).replace(chr(10), "<br>")}</p>
    </div>"""


def _kontakt_row(label: str, name: str, telefon: str, hinweis: str,
                 betont: bool = False) -> str:
    """Kontakt mit Rangfolge: Label, Name · Telefon, darunter die kleine Erklärzeile.
    Pendant zum „kontakt"-Typ im Briefing-PDF."""
    teile = [t for t in (_no_none(name).strip(), _no_none(telefon).strip()) if t]
    wert = " · ".join(_esc(t) for t in teile) or "–"
    lab_col, gewicht = (_ROT, 700) if betont else ("#6b7280", 400)
    return f"""
    <tr>
      <td style="padding:8px 16px 0 0;font-size:14px;font-weight:{gewicht};color:{lab_col};white-space:nowrap;vertical-align:top;">{label}</td>
      <td style="padding:8px 0 0;font-size:{15 if betont else 14}px;color:#111827;font-weight:{700 if betont else 500};">{wert}</td>
    </tr>
    <tr>
      <td></td>
      <td style="padding:2px 0 4px;font-size:12px;color:#6b7280;line-height:1.5;">{_esc(hinweis)}</td>
    </tr>"""


# App-Linien-Icons als base64-PNG einbetten (Outlook-fest; für Knallfrosch grün umgefärbt).
_ICON_DIR_MAIL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img", "icons")
_KF_ICON_UMFAERBUNG = {"#1D4E89": "#1a7a1a", "#7FB3D9": "#8FCB8F"}
_icon_cache_mail: dict = {}


def _icon_b64(name: str, is_kf: bool) -> str:
    """SVG-Icon → base64-PNG-Data-URI (gecacht). '' wenn nicht renderbar (Mail bleibt nutzbar)."""
    key = (name, is_kf)
    if key not in _icon_cache_mail:
        uri = ""
        try:
            with open(os.path.join(_ICON_DIR_MAIL, f"{name}.svg"), encoding="utf-8") as f:
                svg = f.read()
            if is_kf:
                for alt, neu in _KF_ICON_UMFAERBUNG.items():
                    svg = svg.replace(alt, neu)
            import fitz
            doc = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
            pix = doc[0].get_pixmap(dpi=180, alpha=True)
            uri = "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode()
            doc.close()
        except Exception:
            uri = ""
        _icon_cache_mail[key] = uri
    return _icon_cache_mail[key]


def _mail_card(titel: str, icon_uri: str, inner_html: str, brand: str) -> str:
    """Weiße Themen-Karte im PDF-Stil: zentrierter Titel mit Icon + markenfarbene Linie."""
    icon = (f'<img src="{icon_uri}" width="15" height="15" alt="" '
            f'style="vertical-align:-2px;margin-right:7px;">' if icon_uri else '')
    return f"""
        <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;margin:0 0 16px;">
          <div style="text-align:center;padding:12px 16px 11px;border-bottom:2px solid {brand};">
            {icon}<span style="font-size:14px;font-weight:700;color:#111827;">{titel}</span>
          </div>
          <div style="padding:14px 20px;">{inner_html}</div>
        </div>"""


def _team_row(name_html: str, telefon, highlight: bool = False, tint: str = "#eef3fb") -> str:
    """Team-Zeile: Name (darf umbrechen) + Telefon rechts, das nie ziffernweise umbricht.
    highlight tönt die Zeile (für den Teamleiter)."""
    tel = _esc(_no_none(telefon).strip()) or "–"
    if highlight:
        cl = f"padding:10px 12px;background:{tint};"
        cr = f"padding:10px 12px;background:{tint};"
    else:
        cl = "padding:8px 12px 8px 0;"
        cr = "padding:8px 0;"
    return f"""
    <tr>
      <td style="{cl}font-size:14px;color:#111827;vertical-align:top;">{name_html}</td>
      <td style="{cr}font-size:14px;color:#111827;font-weight:600;white-space:nowrap;text-align:right;vertical-align:top;">{tel}</td>
    </tr>"""


def _brand_color(marke: str) -> str:
    return "#1a7a1a" if marke == "Knallfrosch" else "#003864"


def _mit_tipp(url: str, dienstleister) -> str:
    """Portal-Link mit Adress-Tipp für die Login-Seite (siehe auth.tipp_token)."""
    from auth import tipp_token
    if getattr(dienstleister, "id", None) is None:
        return url
    return f"{url}{'&' if '?' in url else '?'}tipp={tipp_token(dienstleister)}"


def send_magic_link(dienstleister, token: str, base_url: str):
    cfg = get_config()
    url = f"{base_url}/portal/auth/{token}"
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      Klick auf den Button um dich in deinem Portal anzumelden.
      Der Link ist <strong>24 Stunden gültig</strong>.
    </p>
    <a href="{url}"
       style="display:inline-block;background:#003864;color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Jetzt anmelden →
    </a>
    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Falls der Button nicht funktioniert:<br>
      <a href="{url}" style="color:#6b7280;">{url}</a>
    </p>
    <p style="margin:16px 0 0;font-size:13px;color:#d1d5db;">
      Falls du diese E-Mail nicht angefordert hast, kannst du sie ignorieren.
    </p>"""
    _send(dienstleister.email, f"Dein Anmelde-Link – {cfg['app_name']}", _wrap(content, "#003864", cfg))


def send_admin_reset(admin, token: str, base_url: str):
    cfg = get_config()
    url = f"{base_url}/admin/reset/{token}"
    color = "#1D4E89"
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {admin.name or 'Admin'},</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      Es wurde ein Zurücksetzen deines Admin-Passworts angefordert.
      Klick auf den Button, um ein neues Passwort zu vergeben. Der Link ist <strong>1 Stunde gültig</strong>.
    </p>
    <a href="{url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Neues Passwort festlegen →
    </a>
    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Falls der Button nicht funktioniert:<br>
      <a href="{url}" style="color:#6b7280;">{url}</a>
    </p>
    <p style="margin:16px 0 0;font-size:13px;color:#d1d5db;">
      Falls du das nicht warst, ignoriere diese E-Mail – dein Passwort bleibt unverändert.
    </p>"""
    _send(admin.email, f"Passwort zurücksetzen – {cfg['app_name']}", _wrap(content, color, cfg))


def send_einladung(dienstleister, base_url: str):
    cfg = get_config()
    login_url = _mit_tipp(f"{base_url}/portal/login", dienstleister)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      schön, dass du im Team bist! Ab jetzt läuft alles über dein persönliches Portal:
      Dort bekommst du deine Job-Anfragen, sagst zu oder ab und findest alle Infos zu
      deinen Einsätzen.
    </p>
    <a href="{login_url}"
       style="display:inline-block;background:#003864;color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Zum Portal →
    </a>
    <p style="margin:24px 0 0;font-size:14px;color:#374151;">
      <strong>So funktioniert der Login:</strong><br>
      E-Mail-Adresse eingeben → du bekommst einen Link → klicken → fertig.<br>
      Kein Passwort nötig.
    </p>
    <p style="margin:16px 0 0;font-size:14px;color:#374151;line-height:1.6;">
      <strong>Für einen reibungslosen Start</strong> führt dich das Portal beim ersten
      Login durch ein paar kurze Schritte: deine Daten (Adresse, Kleidergröße&nbsp;…),
      die Datenschutz-Einwilligung und den Upload deines Gewerbescheins. Vorlagen und
      Infos zu Rechnung &amp; Kleingewerbe findest du dort ebenfalls zum Download.
    </p>
    <p style="margin:16px 0 0;font-size:13px;color:#9ca3af;">
      Tipp: Füge das Portal auf deinem Homescreen hinzu, dann hast du es immer griffbereit.
      Und schau ab und zu in deinen Spam-Ordner – falls unsere Mails dort landen, markiere
      den Absender als vertrauenswürdig.
    </p>"""
    _send(dienstleister.email, f"Willkommen bei {cfg['company_name']} – Dein Portal-Zugang",
          _wrap(content, "#003864", cfg, beide_logos=True))


def send_gewerbeschein_erinnerung(dienstleister, base_url: str):
    """Wöchentliche Erinnerung, solange kein Gewerbeschein hochgeladen/vermerkt ist."""
    cfg = get_config()
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      kleine Erinnerung: Wir brauchen noch eine Kopie deines <strong>Gewerbescheins</strong>.
      Ohne ihn kannst du im Portal keine Jobs annehmen.
    </p>
    <p style="margin:0 0 24px;font-size:14px;color:#374151;line-height:1.6;">
      Ein Foto oder Scan reicht völlig – einfach im Portal unter „Mein Profil" hochladen.
      Falls du dein Gewerbe noch nicht angemeldet hast: Das geht in der Regel auch bis zu
      6 Monate rückwirkend, wichtig ist nur, dass wir den Schein vor deinem ersten Event haben.
    </p>
    <a href="{_mit_tipp(base_url + '/portal/profil', dienstleister)}"
       style="display:inline-block;background:#003864;color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Gewerbeschein hochladen →
    </a>
    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Diese Erinnerung kommt wöchentlich, bis der Gewerbeschein da ist.
      Bei Fragen melde dich einfach bei uns.
    </p>"""
    _send(dienstleister.email, "Erinnerung: Dein Gewerbeschein fehlt noch",
          _wrap(content, "#003864", cfg, beide_logos=True))


def send_bestellung(dienstleister, event, pdf: bytes, dateiname: str):
    """Automatische Bestellung (Anwaltsvorlage) direkt nach der Zusage – markenrein."""
    cfg = get_config()
    is_kf = event.marke == "Knallfrosch"
    color = "#1a7a1a" if is_kf else "#003864"
    datum = event.datum.strftime("%d.%m.%Y")
    # Rechnungsadresse explizit im Mailtext (Aykut 15.11.2026): Dienstleister arbeiten
    # oft für beide Marken und verwechseln sonst Knallfrosch mit Kindsalabim.
    ra = rechnung_anschrift(event.marke)
    ra_zeile = ", ".join(ra["zeilen"])
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      danke für deine Zusage zu <strong>{event.anlass or 'unserem Event'}</strong> am
      <strong>{datum}</strong>! Im Anhang findest du unsere <strong>Bestellung</strong> für
      diesen Auftrag – mit den Eckdaten und der voraussichtlichen Vergütung.
    </p>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;line-height:1.6;">
      Abgerechnet wird wie immer deine tatsächlich erbrachte Leistung über deine Rechnung –
      die Bestellung dient der Übersicht und muss nicht unterschrieben werden.
    </p>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;line-height:1.6;">
      <strong>Deine Rechnung bitte an:</strong><br>{ra_zeile}
    </p>
    <p style="margin:0 0 16px;padding:12px 14px;background:#f3f6fa;border-radius:8px;
              font-size:14px;color:#374151;line-height:1.6;">
      <strong>Wichtig:</strong> Die genannte Summe ist eine Kalkulationsgrundlage.
      Dauert der Einsatz länger, sollst du früher da sein oder kommt vor Ort etwas hinzu,
      schreibst du den tatsächlichen Aufwand einfach auf deine Rechnung – Auf- und Abbauzeit,
      Fahrzeit und Nebenkosten wie Parkgebühren inklusive. Eine Rückfrage vorab brauchst du dafür nicht.
    </p>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;line-height:1.6;">
      Alle Details zu Ablauf und Treffpunkt bekommst du wie gewohnt rechtzeitig mit dem Briefing.
    </p>"""
    _deliver(dienstleister.email,
             f"Bestellung: {event.anlass or 'Event'} am {datum}",
             _wrap(content, color, cfg), [(dateiname, pdf)])


def send_agb_anfrage(dienstleister, base_url: str):
    """Bestands-Anschreiben: Bitte um Online-Bestätigung der Einkaufs-AGB im Portal."""
    cfg = get_config()
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      wir haben die Rahmenbedingungen unserer Zusammenarbeit in aktualisierten
      <strong>Einkaufsbedingungen (AGB, Stand 03.03.2025)</strong> festgehalten – sie regeln
      z.&nbsp;B. Vergütung, Rechnungsstellung und Vertraulichkeit für unsere beiden Firmen
      (Kindsalabim &amp; Knallfrosch). Es ändert sich nichts an unserer bisherigen Praxis –
      die Bedingungen halten sie nur sauber fest.
    </p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      Bitte lies sie einmal in Ruhe durch und bestätige sie kurz in deinem Profil.
      Dauert keine Minute.
    </p>
    <a href="{_mit_tipp(base_url + '/portal/profil', dienstleister)}"
       style="display:inline-block;background:#003864;color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Bedingungen lesen &amp; bestätigen →
    </a>
    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Login wie immer per Magic-Link (E-Mail eingeben, Link klicken). Bei Fragen melde dich einfach.
    </p>"""
    _send(dienstleister.email, "Bitte kurz bestätigen: unsere Zusammenarbeits-Bedingungen",
          _wrap(content, "#003864", cfg, beide_logos=True))


def send_dsgvo_nachweis(dienstleister, pdf: bytes, zeitpunkt: str):
    """Nachweis-PDF der Online-Einwilligung: ans Büro (Backup im Postfach) und als
    Kopie an den Dienstleister (Transparenz nach Art. 7 DSGVO)."""
    cfg = get_config()
    d = dienstleister
    name = f"{d.vorname} {d.nachname}"
    dateiname = f"DSGVO-Einwilligung_{name.replace(' ', '_')}.pdf"
    anhang = [(dateiname, pdf)]
    # 1) Ans Büro – dauerhafter Nachweis unabhängig von der Datenbank
    content_admin = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">DSGVO-Einwilligung bestätigt</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      <strong>{name}</strong> ({d.email}) hat die Datenschutz-Einwilligung für beide Firmen
      im Portal bestätigt ({zeitpunkt}). Das Nachweis-PDF hängt an dieser Mail –
      einfach aufbewahren, es ist zusätzlich jederzeit aus der Dienstleisterkarte abrufbar.
    </p>"""
    _deliver(cfg["admin_email"], f"DSGVO-Einwilligung: {name} (Nachweis-PDF)",
             _wrap(content_admin, "#003864", cfg, beide_logos=True), anhang)
    # 2) Kopie an den Dienstleister für die eigenen Unterlagen
    content_dl = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {d.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      danke für deine Datenschutz-Einwilligung. Im Anhang findest du eine Kopie für
      deine Unterlagen. Du kannst die Einwilligung jederzeit mit Wirkung für die
      Zukunft widerrufen – die Kontaktdaten stehen im Dokument.
    </p>"""
    try:
        _deliver(d.email, "Deine Datenschutz-Einwilligung (Kopie für deine Unterlagen)",
                 _wrap(content_dl, "#003864", cfg, beide_logos=True), anhang)
    except Exception as e:
        # Kopie an den Dienstleister ist nice-to-have – der Büro-Nachweis zählt
        print(f"DSGVO-Kopie an Dienstleister fehlgeschlagen ({d.email}): {e}")


def send_warteliste_nachrueckung(dienstleister, event, neue_frist):
    """Ein Platz ist frei geworden – die verspätete Zusage wird wieder zur Anfrage."""
    cfg = get_config()
    color = _brand_color(event.marke)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      gute Nachricht: Für diesen Einsatz ist doch noch ein <strong>Platz frei geworden</strong>.
      Deine Zusage kam nach Ablauf der Frist, deshalb hatten wir sie zunächst zurückgestellt –
      jetzt kannst du wieder zusagen.
    </p>
    <div style="background:#f0fdf4;border-left:3px solid #16a34a;border-radius:0 8px 8px 0;padding:16px 20px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Ort', event.veranstaltungsort)}
        {_info_row('Bitte antworten bis', de_date(neue_frist))}
      </table>
    </div>
    <a href="{_mit_tipp('https://kindsalabim-events.onrender.com/portal', dienstleister)}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Jetzt zusagen →
    </a>
    <p style="margin:16px 0 0;font-size:13px;color:#9ca3af;">
      Wer zuerst antwortet, bekommt den Platz – diesmal bitte innerhalb der Frist.
    </p>"""
    _send(dienstleister.email,
          f"✅ Doch noch ein Platz frei – {event.anlass}",
          _wrap(content, color, cfg))


def send_anfrage_zurueckgezogen(dienstleister, event, grund: str, war_zugesagt: bool,
                                zusatz: str = ""):
    """Wir ziehen eine Anfrage zurück (Kunde hat geändert, Planungsfehler, …).

    Ohne diese Mail blieb die Anfrage im Postfach des Dienstleisters stehen, nur
    im Portal verschwand sie kommentarlos. Bei einer schon gegebenen Zusage ist
    es eine Stornierung der Bestellung (Einkaufs-AGB §5)."""
    cfg = get_config()
    color = _brand_color(event.marke)
    if war_zugesagt:
        # Absage nach Zusage: Der Fehler liegt bei uns – das muss der Text auch so sagen.
        # „Wir brauchen dich doch nicht" kam bei einer Künstlerin zu Recht schlecht an (24.09.2026).
        kern = ("leider müssen wir dir für diesen Einsatz <strong>absagen</strong>. Der Grund "
                "liegt bei uns, nicht bei dir. Danke, dass du zugesagt und dir den Tag "
                "freigehalten hast. Die Bestellung für diesen Einsatz ist damit storniert.")
        betreff = f"Einsatz entfällt: {event.anlass} am {de_date(event.datum)}"
        schluss = ("Das tut uns aufrichtig leid. Wir fragen dich sehr gern bald wieder an.")
    else:
        kern = ("die Anfrage für diesen Einsatz hat sich bei uns <strong>erledigt</strong>. "
                "Du musst nichts weiter tun und auch nicht mehr antworten.")
        betreff = f"Anfrage nicht mehr aktuell: {event.anlass} am {de_date(event.datum)}"
        schluss = ("Entschuldige die Umstände und danke, dass du dir die Anfrage angesehen hast. "
                   "Wir melden uns bald wieder mit neuen Terminen.")
    zusatz_html = (f'<p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">'
                   f'{_esc(zusatz)}</p>') if zusatz else ""
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {_esc(dienstleister.vorname)},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">{kern}</p>
    <div style="background:#f8fafc;border-left:3px solid #94a3b8;border-radius:0 8px 8px 0;padding:16px 20px;margin-bottom:20px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Grund', grund)}
      </table>
    </div>
    {zusatz_html}
    <p style="margin:0;font-size:15px;color:#374151;line-height:1.6;">{schluss}</p>"""
    _send(dienstleister.email, betreff, _wrap(content, color, cfg))


def send_anfrage_geaendert(dienstleister, event, anfrage, neue_bestellung: bool = False):
    """Rolle/Budget/Logistik einer Anfrage wurden nachträglich angepasst (z. B. als
    Teamerin angefragt, eingesetzt wird sie aber als Künstlerin)."""
    cfg = get_config()
    color = _brand_color(event.marke)
    budget = (f"{anfrage.budget:.2f} € pauschal (inkl. Fahrtkosten)".replace(".", ",")
              if anfrage.rolle_anfrage == "Künstler" and anfrage.budget else "")
    if anfrage.status == "Ja":
        kern = "wir haben deinen Einsatz angepasst. Bitte schau kurz drüber, ob das für dich so passt."
        if neue_bestellung:
            kern += " Eine neue Bestellung mit den geänderten Angaben bekommst du gleich per Mail."
        knopf = "Zum Portal →"
    else:
        kern = ("wir haben deine Anfrage angepasst. Bitte entscheide auf Grundlage "
                "dieser neuen Angaben, ob du dabei sein kannst.")
        knopf = "Jetzt antworten →"
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {_esc(dienstleister.vorname)},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">{kern}</p>
    <div style="background:#eff6ff;border-left:3px solid {color};border-radius:0 8px 8px 0;padding:16px 20px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Deine Rolle', anfrage.rolle_anfrage)}
        {_info_row('Budget', budget) if budget else ''}
        {_info_row('Material-Logistik', 'ja, du holst Material im Lager ab' if anfrage.als_logistiker else 'nein, du musst nicht ins Lager')}
      </table>
    </div>
    {_notiz_block(getattr(anfrage, "notiz", None))}
    <a href="{_mit_tipp('https://kindsalabim-events.onrender.com/portal', dienstleister)}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      {knopf}
    </a>"""
    _send(dienstleister.email,
          f"Anfrage angepasst – {event.anlass} am {de_date(event.datum)}",
          _wrap(content, color, cfg))


def send_erinnerung(dienstleister, event):
    cfg = get_config()
    color = _brand_color(event.marke)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      Du hast noch eine offene Anfrage, die Frist läuft <strong>morgen ab</strong>.
    </p>
    <div style="background:#fffbeb;border-left:3px solid #f59e0b;border-radius:0 8px 8px 0;padding:16px 20px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Ort', event.veranstaltungsort)}
      </table>
    </div>
    <a href="{_mit_tipp('https://kindsalabim-events.onrender.com/portal', dienstleister)}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Jetzt antworten →
    </a>"""
    _send(dienstleister.email,
          f"⏰ Erinnerung: Anfrage läuft morgen ab – {event.anlass}",
          _wrap(content, color, cfg))


def _gross(s: str) -> str:
    """Nur den ersten Buchstaben groß – str.capitalize() würde „in 3 Wochen"
    zu „In 3 wochen" verstümmeln."""
    return s[:1].upper() + s[1:]


def send_einsatz_erinnerung(dienstleister, event, anfrage=None):
    """anfrage: die Zusage der Person; hat sie ein eigenes Zeitfenster, steht es unter
    der Uhrzeit als „Deine Einsatzzeit" (Aykut 02.12.2026, wie in der Anfrage-Mail)."""
    cfg = get_config()
    color = _brand_color(event.marke)
    # Versand läuft über ein Fenster [heute, heute+2] – die Restzeit echt ausrechnen
    # statt „In 2 Tagen" fest hinzuschreiben.
    wann = zeit_bis_text(event.datum)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      kleine Erinnerung: <strong>{wann}</strong> hast du folgenden Einsatz. Wir freuen uns auf dich!
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Anlass', event.anlass)}
        {_info_row('Kunde', event.kunde_firma)}
        {_info_row('Datum', de_date(event.datum))}
        {_einsatzzeit_rows(event, anfrage, "Uhrzeit")}
        {_info_row('Ort', event.veranstaltungsort)}
      </table>
    </div>
    <p style="margin:0 0 8px;font-size:14px;color:#374151;">Alle Details findest du in deinem Briefing und im Portal:</p>
    <a href="{_mit_tipp('https://kindsalabim-events.onrender.com/portal', dienstleister)}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Zum Portal →
    </a>"""
    _send(dienstleister.email,
          f"📅 {_gross(wann)}: {event.anlass} bei {event.kunde_firma}",
          _wrap(content, color, cfg))


def send_bericht_erinnerung(dienstleister, event, magic_url: str, team_groesse: int = 2):
    """Erinnert die verantwortliche Person nach dem Event an den Eventbericht.
    magic_url führt nach dem Login direkt zum Bericht-Formular. team_groesse steuert
    die Anrede: allein im Einsatz → „Ansprechpartner vor Ort" statt „Teamleitung"."""
    cfg = get_config()
    color = _brand_color(event.marke)
    rolle = rollen_label(team_groesse)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      du warst {rolle} bei diesem Einsatz. Wie ist es gelaufen? Bitte fülle kurz den
      <strong>Eventbericht</strong> aus. Erst danach gilt das Event als abgeschlossen.
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Anlass', event.anlass)}
        {_info_row('Kunde', event.kunde_firma)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Ort', event.veranstaltungsort)}
      </table>
    </div>
    <a href="{magic_url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Bericht ausfüllen →
    </a>
    <p style="margin:16px 0 0;font-size:13px;color:#9ca3af;">Dauert nur 1–2 Minuten. Fotos vom Event kannst du dort optional gleich mit hochladen.</p>"""
    _send(dienstleister.email,
          f"📝 Eventbericht: {event.anlass} bei {event.kunde_firma}",
          _wrap(content, color, cfg))


def send_teamleiter_info(event):
    """Info-Mail an den Kunden ~14 Tage vor dem Event: nennt den Teamleiter
    als Ansprechpartner am Veranstaltungstag (Name + Telefon)."""
    cfg = get_config()
    color = _brand_color(event.marke)
    tl = event.teamleiter
    tl_name = f"{tl.vorname} {tl.nachname}" if tl else ""
    tl_tel = (tl.telefon or "").strip() if tl else ""
    from anrede import kunden_anrede
    anrede = _esc(kunden_anrede(event.kunde_kontakt))

    tel_row = _info_row('Telefon', tl_tel) if tl_tel else ""
    content = f"""
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">{anrede}</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      bald ist es so weit – Ihr Event am <strong>{de_date(event.datum)}</strong> steht an.
      Wir freuen uns darauf!
    </p>
    <p style="margin:0 0 12px;font-size:15px;color:#374151;line-height:1.6;">
      Am Veranstaltungstag ist Ihr Ansprechpartner vor Ort:
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Ansprechpartner', tl_name)}
        {tel_row}
      </table>
    </div>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      Sollten vorab noch Fragen offen sein, kommen Sie gerne auf uns zu. Ansonsten
      wünschen wir Ihnen schon jetzt eine schöne Feier!
    </p>"""
    _send(event.kunde_email,
          f"Ihr Ansprechpartner für {event.anlass} am {de_date(event.datum)}",
          _wrap(content, color, cfg), marke=event.marke)


def send_frist_verlaengerung(dienstleister, event, admin_email: str):
    cfg = get_config()
    color = _brand_color(event.marke)
    content = f"""
    <p style="margin:0 0 16px;font-size:15px;color:#374151;">
      <strong>{dienstleister.vorname} {dienstleister.nachname}</strong> hat für
      <strong>{event.anlass}</strong> ({de_date(event.datum)}) eine Fristverlängerung angefordert.
    </p>
    <p style="margin:0;font-size:14px;color:#6b7280;">Die Frist wurde automatisch um 2 Tage verlängert.</p>"""
    _send(admin_email,
          f"Fristverlängerung: {dienstleister.vorname} {dienstleister.nachname} – {event.anlass}",
          _wrap(content, color, cfg))


def send_material_erinnerung(event, admin_email: str):
    cfg = get_config()
    color = _brand_color(event.marke)
    # Fenster [heute, heute+3 Wochen] – echte Restzeit statt „In 3 Wochen".
    wann = zeit_bis_text(event.datum)
    content = f"""
    <p style="margin:0 0 16px;font-size:16px;color:#111827;">📦 Material-Erinnerung</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      <strong>{_gross(wann)}</strong> findet folgendes Event statt, für das
      <strong>Material bestellt</strong> werden muss. Bitte rechtzeitig bestellen!
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Kunde', event.kunde_firma)}
        {_info_row('Gebuchte Aktionen', event.produkte)}
      </table>
    </div>
    <p style="margin:0;font-size:13px;color:#9ca3af;">
      Diese Erinnerung wird automatisch bis spätestens 3 Wochen vor dem Event-Datum gesendet.
    </p>"""
    _send(admin_email,
          f"📦 Material bestellen: {event.anlass} am {de_date(event.datum)} – {event.kunde_firma}",
          _wrap(content, color, cfg))


_APP_BASE = "https://kindsalabim-events.onrender.com"


def send_admin_notification(to_email: str, titel: str, text: str = "", link: str = ""):
    """Generische Admin-Benachrichtigung – ein Glocken-Ereignis zusätzlich per E-Mail.
    `link` ist ein interner Pfad (z. B. /admin/events/12); wird absolut gemacht."""
    cfg = get_config()
    color = _brand_color("Kindsalabim")  # intern, neutrale Marke
    url = link if link.startswith("http") else (_APP_BASE + link if link else "")
    button = ""
    if url:
        button = (f'<a href="{url}" style="display:inline-block;background:{color};color:#ffffff;'
                  f'text-decoration:none;padding:12px 24px;border-radius:8px;font-size:14px;font-weight:600;">'
                  f'In der App öffnen →</a>')
    body = (text or "").replace("\n", "<br>")
    content = f"""
    <p style="margin:0 0 12px;font-size:16px;color:#111827;font-weight:600;">{titel}</p>
    {f'<p style="margin:0 0 20px;font-size:15px;color:#374151;line-height:1.6;">{body}</p>' if body else ''}
    {button}
    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Diese E-Mail-Benachrichtigung kannst du in den App-Einstellungen abschalten.
    </p>"""
    _send(to_email, f"🔔 {titel}", _wrap(content, color, cfg))


LAGER_ADRESSE = "Lager Rüttenscheid"  # fester Abholort; bei Bedarf später pro Event/Konfig


def _transport_text(logistik_transport: str) -> str:
    return {"eigenes_auto": "mit deinem eigenen Auto",
            "transporter": "mit unserem Transporter"}.get(logistik_transport or "", "")


def send_material_abhol_erinnerung(event, logistiker, logistik_transport: str = ""):
    """3 Tage vor dem Event an den zugeteilten Logistiker: Material rechtzeitig abholen."""
    cfg = get_config()
    color = _brand_color(event.marke)
    tt = _transport_text(logistik_transport)
    transp_zeile = f"<br>Du nimmst es <strong>{tt}</strong> mit." if tt else ""
    wann = zeit_bis_text(event.datum)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {logistiker.vorname},</p>
    <p style="margin:0 0 20px;font-size:15px;color:#374151;line-height:1.6;">
      kleine Erinnerung: <strong>{wann}</strong> ist dein Einsatz – bitte denk daran, das
      <strong>Material</strong> für das Event mitzunehmen.{transp_zeile}
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:20px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Uhrzeit', f"{event.startzeit} – {event.endzeit} Uhr")}
        {_info_row('Abholort', LAGER_ADRESSE)}
        {_info_row('Material', event.material_info or '–')}
      </table>
    </div>
    <p style="margin:0;font-size:13px;color:#9ca3af;">Wir melden uns nochmal, sobald das Material im Lager abholbereit ist.</p>"""
    subject = f"🚚 Material mitnehmen: {event.anlass} am {de_date(event.datum)}"
    _send(logistiker.email, subject, _wrap(content, color, cfg))


def send_material_bereit(event, logistiker, foto=None):
    """Material steht im Lager bereit zur Abholung – an den zugeteilten Logistiker.
    foto: optional (dateiname, bytes) – Handyfoto vom Material als Anhang."""
    cfg = get_config()
    color = _brand_color(event.marke)
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {logistiker.vorname},</p>
    <p style="margin:0 0 20px;font-size:15px;color:#374151;line-height:1.6;">
      gute Nachricht: Das <strong>Material steht im {LAGER_ADRESSE} bereit zur Abholung</strong>.
      Du kannst es jetzt abholen.
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:20px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Abholort', LAGER_ADRESSE)}
        {_info_row('Material', event.material_info or '–')}
      </table>
    </div>"""
    if foto:
        content += """
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      📷 <strong>Im Anhang ist ein Foto vom Material.</strong> So siehst du, wie viel es ist,
      und kannst dein Auto vorher vorbereiten (zum Beispiel Kofferraum frei räumen oder
      Sitze umklappen).
    </p>"""
    subject = f"📦 Material abholbereit: {event.anlass} am {de_date(event.datum)}"
    _deliver(logistiker.email, subject, _wrap(content, color, cfg), [foto] if foto else None)


def send_checklist_email(event, base_url: str, serie=None):
    """Checkliste an den Kunden. Bei einer Serie (`serie` = alle Termintage) eine Mail
    für alle Tage: Der Kunde füllt einmal aus, nicht je Tag."""
    cfg = get_config()
    color = _brand_color(event.marke)
    url = f"{base_url}/checklist/{event.checklist_token}"
    from anrede import kunden_anrede
    anrede = _esc(kunden_anrede(event.kunde_kontakt))
    if serie:
        termin_zeilen = "".join(
            _info_row(f"Termin {i}", f"{de_date(t.datum)}, {t.startzeit} – {t.endzeit} Uhr")
            for i, t in enumerate(serie, 1))
    else:
        termin_zeilen = (_info_row('Datum', de_date(event.datum))
                         + _info_row('Uhrzeit', f"{event.startzeit} – {event.endzeit} Uhr"))
    content = f"""
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">{anrede}</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      vielen Dank für Ihre Buchung. Damit wir Ihr Event optimal vorbereiten können,
      bitten wir Sie, die folgende Checkliste auszufüllen.
    </p>

    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:28px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Anlass', event.anlass)}
        {termin_zeilen}
      </table>
    </div>

    <a href="{url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Checkliste ausfüllen →
    </a>

    <p style="margin:24px 0 0;font-size:13px;color:#9ca3af;">
      Falls der Button nicht funktioniert, kopieren Sie diesen Link in Ihren Browser:<br>
      <a href="{url}" style="color:#6b7280;">{url}</a>
    </p>"""

    if serie:
        subject = (f"Bitte ausfüllen: Checkliste für {event.anlass}, {len(serie)} Termine "
                   f"ab {de_date(serie[0].datum)}")
    else:
        subject = f"Checkliste: {event.anlass} am {de_date(event.datum)} – bitte ausfüllen"
    _send(event.kunde_email, subject, _wrap(content, color, cfg), marke=event.marke)


def send_checklist_notification(event, admin_email: str, base_url: str):
    cfg = get_config()
    color = _brand_color(event.marke)
    detail_url = f"{base_url}/admin/events/{event.id}"
    content = f"""
    <p style="margin:0 0 16px;font-size:15px;color:#374151;">
      <strong>{event.kunde_firma}</strong> hat die Kunden-Checkliste für
      <strong>{event.anlass}</strong> ({de_date(event.datum)}) ausgefüllt.
    </p>
    <a href="{detail_url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:12px 24px;border-radius:8px;font-size:14px;font-weight:600;">
      Event ansehen →
    </a>"""

    subject = f"Checkliste eingereicht: {event.anlass} – {event.kunde_firma}"
    _send(admin_email, subject, _wrap(content, color, cfg))


def send_absage_admin(dienstleister, event, grund: str, base_url: str):
    """Benachrichtigt den Admin wenn ein bestätigter Dienstleister nachträglich absagt."""
    cfg = get_config()
    admin_email = cfg.get("admin_email", BACKUP_EMPFAENGER)
    color = _brand_color(event.marke)
    event_url = f"{base_url}/admin/events/{event.id}"
    grund_html = f"<p style='margin:12px 0 0;font-size:14px;color:#374151;'><strong>Grund:</strong> {_esc(grund)}</p>" if grund else ""

    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#b91c1c;font-weight:600;">⚠️ Nachträgliche Absage</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      <strong>{dienstleister.vorname} {dienstleister.nachname}</strong> hat seinen bestätigten
      Einsatz für <strong>{event.kunde_firma}</strong> abgesagt.
    </p>
    <div style="background:#fef2f2;border:1px solid #fecaca;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Event', f"{event.anlass} – {event.kunde_firma}")}
        {_info_row('Datum', de_date(event.datum))}
        {_info_row('Dienstleister', f"{dienstleister.vorname} {dienstleister.nachname}")}
        {_info_row('Telefon', dienstleister.telefon or '–')}
      </table>
      {grund_html}
    </div>
    <a href="{event_url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:12px 24px;border-radius:8px;font-size:14px;font-weight:600;">
      Zum Event →
    </a>"""

    subject = f"⚠️ Absage: {dienstleister.vorname} {dienstleister.nachname} – {event.kunde_firma} ({de_date(event.datum)})"
    _send(admin_email, subject, _wrap(content, color, cfg))


def _budget_row(budget):
    """Budget-Zeile für die Anfrage-Mail – nur wenn ein Budget gesetzt ist."""
    if not budget:
        return ""
    return _info_row('Budget', f"{de_euro(budget)} € pauschal (inkl. Fahrtkosten)")


def _einsatzzeit_rows(event, anfrage, label: str = "Aktionszeit") -> str:
    """Zeitzeilen der Anfrage-Mail: immer die Aktionszeit; hat die Person ein eigenes
    Zeitfenster, steht darunter „Deine Einsatzzeit" (Aykut 12.11.2026)."""
    zeilen = _info_row(label, f"{event.startzeit} – {event.endzeit} Uhr")
    von = getattr(anfrage, "einsatz_von", None) if anfrage else None
    if von:
        bis = getattr(anfrage, "einsatz_bis", None)
        zeilen += _info_row('Deine Einsatzzeit', f"{von} – {bis} Uhr" if bis else f"ab {von} Uhr")
    return zeilen


def _eigene_zeit_hinweis(zeit) -> str:
    """Kasten oben im Briefing für Personen mit eigenem Zeitfenster."""
    if not zeit:
        return ""
    return (f'<p style="margin:0 0 22px;padding:12px 16px;border-radius:8px;background:#fdf2f1;'
            f'font-size:15px;color:#111827;line-height:1.5;">'
            f'<strong style="color:{_ROT};">Deine Einsatzzeit: {_esc(zeit)}</strong><br>'
            f'<span style="font-size:13px;color:#6b7280;">Die Zeiten unten gelten für das ganze Event.</span></p>')


def _windhund_hinweis(aktiv: bool) -> str:
    """Kasten in der Anfrage, wenn mehr Personen angefragt sind als Plätze frei
    (Aykut 08.12.2026): Die Leute sollen wissen, dass das die Ausnahme ist."""
    if not aktiv:
        return ""
    return ('<div style="background:#fffbeb;border:2px solid #f59e0b;border-radius:8px;'
            'padding:14px 18px;margin:0 0 24px;">'
            '<p style="margin:0 0 6px;font-size:15px;font-weight:700;color:#92400e;">'
            '&#9889; Windhundprinzip: Wer zuerst zusagt, hat den Job.</p>'
            '<p style="margin:0;font-size:14px;color:#78350f;line-height:1.6;">'
            'Dieser Job ist dringend. Deshalb fragen wir ihn bei mehreren Leuten gleichzeitig an. '
            'Das ist eine <strong>Ausnahme</strong> – normalerweise fragen wir nur so viele an, '
            'wie wir brauchen. Ist der Platz schon vergeben, sagt dir das Portal Bescheid.</p></div>')


def _ort_fallback(event) -> str:
    """PLZ+Ort des Veranstaltungsorts aus der Checkliste, als Fallback für die
    maskierte Künstler-Ansicht (choices.plz_ort) – NICHT der Kunden-Hauptsitz,
    der an einem ganz anderen Ort liegen kann (Aykut 18.11.2026)."""
    import veranstaltungsort as _veranstaltungsort
    return _veranstaltungsort.anschrift(event)[2]


def _teamgroesse_row(event) -> str:
    """Teamgröße direkt unter den Aktionen – leer, wenn im Event kein Bedarf hinterlegt
    ist (Aykut 18.11.2026: kompakte Zahl statt ganzem Satz, beugt der Rückfrage
    „Bin ich da alleine im Einsatz?" vor)."""
    from besetzung import team_anzahl
    n = team_anzahl(event)
    return _info_row('Teamer/Künstler', str(n)) if n else ""


def _ankunft_row(event, anfrage) -> str:
    """Ankunft schon in der Anfrage, rot wie im Briefing: Bei zwei Stunden Aufbau plant
    sonst jeder mit der Aktionszeit. Ohne belastbare Angabe keine Zeile."""
    import ankunft as _ankunft
    txt = _ankunft.ankunft_anfrage(event, anfrage)
    return _info_row_rot('Ankunft', txt) if txt else ""


def send_verfuegbarkeitsanfrage(dienstleister, event, anfrage_id: int, base_url: str,
                                magic_url: str = "", als_logistiker: bool = False,
                                budget=None, rolle: str = "Künstler", anfrage=None,
                                windhund: bool = False):
    cfg = get_config()
    color = _brand_color(event.marke)
    portal_url = magic_url or f"{base_url}/portal/login"

    logistik_block = ""
    if als_logistiker:
        if event.transporter_angeboten:
            transp = "Unser Transporter steht für dich zur Verfügung."
        else:
            transp = "Es steht kein Transporter zur Verfügung – nur mit eigenem Auto möglich."
        mat = f"<br><strong>Material:</strong> {event.material_info}" if event.material_info else ""
        logistik_block = f"""
    <div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;padding:16px 20px;margin-bottom:24px;">
      <p style="margin:0 0 6px;font-size:14px;font-weight:700;color:#1e40af;">🚚 Du wirst auch als Logistiker angefragt</p>
      <p style="margin:0;font-size:14px;color:#1e40af;line-height:1.6;">Du würdest das Material für dieses Event mitnehmen. {transp}{mat}<br>
      Im Portal wählst du, ob du es mit deinem eigenen Auto{(' oder unserem Transporter' if event.transporter_angeboten else '')} mitnimmst – oder ob du es nicht mitnehmen kannst.</p>
    </div>"""

    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      wir würden dich gerne für folgendes Event anfragen. Klick auf den Button: Du landest
      direkt in deinem Portal und kannst uns sagen, ob es bei dir passt oder nicht.
      Bitte antworte auch, wenn du keine Zeit hast.
    </p>
    {_windhund_hinweis(windhund)}

    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:28px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Anlass', event.anlass)}
        {_info_row('Datum', de_date(event.datum))}
        {_einsatzzeit_rows(event, anfrage)}
        {_ankunft_row(event, anfrage)}
        {_info_row('Ort', anfrage_ort(event.veranstaltungsort, rolle, _ort_fallback(event)))}
        {_info_row('Aktionen', event.produkte)}
        {_teamgroesse_row(event)}
        {_budget_row(budget)}
      </table>
    </div>
    {_notiz_block(getattr(anfrage, "notiz", None))}
    {logistik_block}

    <a href="{portal_url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Jetzt antworten →
    </a>

    <p style="margin:20px 0 4px;font-size:13px;color:#9ca3af;">
      Der Link ist <strong>36 Stunden gültig</strong>. Danach kannst du dich jederzeit unter
      <a href="{_mit_tipp(base_url + '/portal/login', dienstleister)}" style="color:#6b7280;">{base_url}/portal/login</a> anmelden.
    </p>
    <p style="margin:0 0 0;font-size:14px;color:#6b7280;">
      Bitte antworte innerhalb von {ANFRAGE_FRIST_TAGE} Tagen.
    </p>"""

    subject = f"Anfrage: {event.anlass} am {de_date(event.datum)}"
    _send(dienstleister.email, subject, _wrap(content, color, cfg))


def send_serie_anfrage(dienstleister, events, base_url: str, magic_url: str = "",
                       budget=None, rolle: str = "Künstler", anfragen=None,
                       windhund: bool = False):
    """Kombinierte Anfrage für ein mehrtägiges Event (mehrere Termintage).
    Eine Mail listet alle Tage; der Dienstleister kann im Portal jeden Tag einzeln zusagen –
    außer bei „nur komplett“ (anfragen mit komplett_gruppe): dann eine Antwort für alle Tage.
    `anfragen` (gleiche Reihenfolge wie `events`) liefert die eigene Aktionszeit je Tag."""
    import ankunft as _ankunft
    cfg = get_config()
    leit = events[0]
    color = _brand_color(leit.marke)
    portal_url = magic_url or f"{base_url}/portal/login"

    # Serie „nur komplett“ (Aykut 24.11.2026): nur eine Antwort für alle Tage
    komplett = bool(anfragen and getattr(anfragen[0], "komplett_gruppe", None))
    wahl_text = (f"Klick auf den Button: In deinem Portal sagst du für <strong>alle {len(events)} Tage "
                 f"zusammen</strong> zu oder ab. Wir suchen eine Person für alle Tage."
                 if komplett else
                 "Klick auf den Button: In deinem Portal kannst du für <strong>jeden Tag einzeln</strong> "
                 "zu- oder absagen.")

    tage_rows = ""
    for i, ev in enumerate(events):
        a = anfragen[i] if anfragen and i < len(anfragen) else None
        von = getattr(a, "einsatz_von", None) if a else None
        zeit = f"Aktionszeit {ev.startzeit} – {ev.endzeit} Uhr" if ev.startzeit and ev.endzeit else ""
        if von:
            bis = getattr(a, "einsatz_bis", None)
            deine = f"Deine Einsatzzeit {von} – {bis} Uhr" if bis else f"Deine Einsatzzeit ab {von} Uhr"
            zeit = f"{zeit}\n{deine}" if zeit else deine
        ank = _ankunft.ankunft_anfrage(ev, a)
        ank_html = (f'<br><span style="color:{_ROT};font-weight:700;">Ankunft: {_esc(ank)}</span>'
                    if ank else "")
        tage_rows += f"""
    <tr>
      <td style="padding:8px 16px 8px 0;font-size:14px;color:#6b7280;white-space:nowrap;vertical-align:top;">{de_date(ev.datum)}</td>
      <td style="padding:8px 0;font-size:14px;color:#111827;font-weight:500;">{_esc(zeit).replace(chr(10), '<br>') or '–'}{ank_html}</td>
    </tr>"""

    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {dienstleister.vorname},</p>
    <p style="margin:0 0 24px;font-size:15px;color:#374151;line-height:1.6;">
      wir haben ein <strong>mehrtägiges Event</strong> und würden dich gerne anfragen.
      {wahl_text}
    </p>
    {_windhund_hinweis(windhund)}

    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:20px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Anlass', leit.anlass)}
        {_info_row('Ort', anfrage_ort(leit.veranstaltungsort, rolle, _ort_fallback(leit)))}
        {_info_row('Aktionen', leit.produkte)}
        {_teamgroesse_row(leit)}
        {(_info_row('Budget je Tag', f"{de_euro(budget)} € pauschal (inkl. Fahrtkosten)") if budget else "")}
      </table>
    </div>
    {_notiz_block(getattr(anfragen[0], "notiz", None) if anfragen else None)}

    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:28px;">
      <p style="margin:0 0 12px;font-size:12px;font-weight:700;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Termine ({len(events)})</p>
      <table cellpadding="0" cellspacing="0" width="100%">
        {tage_rows}
      </table>
    </div>

    <a href="{portal_url}"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Jetzt antworten →
    </a>

    <p style="margin:20px 0 4px;font-size:13px;color:#9ca3af;">
      Der Link ist <strong>36 Stunden gültig</strong>. Danach kannst du dich jederzeit unter
      <a href="{_mit_tipp(base_url + '/portal/login', dienstleister)}" style="color:#6b7280;">{base_url}/portal/login</a> anmelden.
    </p>
    <p style="margin:0 0 0;font-size:14px;color:#6b7280;">
      Bitte antworte innerhalb von {ANFRAGE_FRIST_TAGE} Tagen.
    </p>"""

    subject = f"Anfrage: {leit.anlass} – {len(events)} Termine"
    _send(dienstleister.email, subject, _wrap(content, color, cfg))


def _infoblatt_teamleiter(marke: str):
    """Markengerechtes Teamleiter-Infoblatt aus static/ als Mail-Anhang (Name, Bytes).
    Fehlt die Datei, kommt None zurück – das Briefing geht trotzdem raus."""
    import os
    kf = (marke == "Knallfrosch")
    pfad = os.path.join("static", f"infoblatt-teamleiter-{'knallfrosch' if kf else 'kindsalabim'}.pdf")
    try:
        with open(pfad, "rb") as f:
            return (f"Teamleiter-Infoblatt {'Knallfrosch' if kf else 'Kindsalabim'}.pdf", f.read())
    except OSError:
        return None


def _lager_anleitung():
    """Lager-Anleitung (Lageplan + digitaler Schlüssel) für den Logistiker, beide Marken
    (Aykut 01.12.2026). Gebaut mit doku/build_lager_anleitung.py. Fehlt die Datei, geht
    das Briefing trotzdem raus."""
    import os
    try:
        with open(os.path.join("static", "lager-zugang-logistiker.pdf"), "rb") as f:
            return ("Lager-Zugang Sophienstraße.pdf", f.read())
    except OSError:
        return None


def _anleitung_karte(anleitungen, base_url: str, dienstleister, color: str) -> str:
    if not anleitungen:
        return ""
    knoepfe = "".join(
        f'<a href="{_mit_tipp(f"{base_url}/portal/wissen/{aid}", dienstleister)}" '
        f'style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;'
        f'padding:11px 20px;border-radius:8px;font-size:14px;font-weight:600;margin:0 8px 8px 0;">'
        f'{_esc(titel)} ansehen →</a>'
        for aid, titel in anleitungen)
    return _mail_card("Anleitung zu deiner Aktion", "", (
        '<p style="margin:0 0 12px;font-size:14px;color:#374151;line-height:1.6;">'
        'Bitte schau dir <strong>vor dem Event</strong> an, wie der Aufbau aussehen soll. '
        'Mit Fotos und allen Schritten:</p>' + knoepfe), color)


def send_briefing(dienstleister_list, event, base_url: str, anhaenge=None, externe=None,
                  regeln: str = None, pdf_hinweis: bool = False, rollen=None, zeiten=None,
                  anleitungen=None):
    """anleitungen: [(wissensartikel_id, titel)] zu den gebuchten Aktionen – als Karte mit
    Link ins Portal nach „Aktionen“, nicht für Künstler (Aykut 03.12.2026, Lebkuchenherzen).
    zeiten: {dienstleister_id: „16:00–17:00 Uhr"} für Personen mit eigenem
    Zeitfenster – steht im Team bei der Person und oben in ihrer eigenen Mail
    (Aykut 02.12.2026, wie im Briefing-PDF)."""
    zeiten = zeiten or {}
    cfg = get_config()
    color = _brand_color(event.marke)
    is_kf = event.marke == "Knallfrosch"
    subject = f"Briefing: {event.anlass} bei {event.kunde_firma} am {de_date(event.datum)}"
    T = 'cellpadding="0" cellspacing="0" width="100%"'

    def ic(name):
        return _icon_b64(name, is_kf)

    # ── Team (verantwortliche Person zuerst, Künstler mit Sparte) ──
    # Bei einem Ein-Personen-Einsatz heißt die Rolle „Ansprechpartner vor Ort" –
    # „Teamleitung" ohne Team wäre schlicht falsch.
    rolle_wort = rollen_label(len(dienstleister_list) + len(externe or []))
    tl_tint = "#ecf6ec" if is_kf else "#eef3fb"
    team_rows = ""
    sortiert = sorted(dienstleister_list,
                      key=lambda m: 0 if (event.teamleiter_id and m.id == event.teamleiter_id) else 1)
    for m in sortiert:
        is_tl = bool(event.teamleiter_id and m.id == event.teamleiter_id)
        voll_name = _esc(f"{m.vorname} {m.nachname}")
        # Sparte nur, wenn die Person bei DIESEM Event als Künstler eingesetzt ist
        # (rollen = {dienstleister_id: rolle_anfrage}); ohne rollen wie bisher.
        sparte = sparte_label(m) if (rollen is None or rollen.get(m.id) == "Künstler") else ""
        if sparte:
            voll_name += f' <span style="color:#6b7280;font-weight:400;">{_esc(sparte)}</span>'
        if zeiten.get(m.id):
            voll_name += f' <span style="color:#6b7280;font-weight:400;">{_esc(zeiten[m.id])}</span>'
        if is_tl:
            name = (f'<strong style="color:{_ROT};">{rolle_wort}:</strong> '
                    f'<strong style="color:#111827;">{voll_name}</strong>')
        else:
            name = voll_name
        team_rows += _team_row(name, m.telefon, highlight=is_tl, tint=tl_tint)
    for e in (externe or []):
        ext_name = f'{_esc(e.name)} <span style="color:#6b7280;font-size:12px;">(extern)</span>'
        team_rows += _team_row(ext_name, e.telefon)

    # ── Veranstaltungsanschrift (Checkliste bevorzugt) ──
    import veranstaltungsort as _veranstaltungsort
    an_firma, an_strasse, an_plz_ort = _veranstaltungsort.anschrift(event)
    adr = "<br>".join(_esc(x) for x in (an_firma, an_strasse, an_plz_ort) if x) or "–"

    # ── Ansprechpartner vor Ort: Checkliste (Kunde) → Vor-Ort-Felder → alter Buchungskontakt ──
    ap_name = (_no_none(getattr(event, "cl_ansprechpartner_name", ""))
               or _no_none(getattr(event, "vor_ort_name", ""))
               or _no_none(event.kunde_kontakt)).strip()
    ap_tel = (_no_none(getattr(event, "cl_ansprechpartner_mobil", ""))
              or _no_none(getattr(event, "vor_ort_telefon", ""))
              or _no_none(event.kunde_telefon)).strip()

    import ankunft as _ankunft
    ankunft_str = _ankunft.ankunft_anzeige(event)
    treffpunkt_str = _ankunft.treffpunkt_anzeige(event)
    ra = rechnung_anschrift(event.marke)

    # ── Karten (empfängerunabhängig – einmal bauen) ──────────────────────────────
    karten = _mail_card("Datum &amp; Uhrzeit", ic("zeitplan"), f"""<table {T}>
            {_info_row('Datum', de_date(event.datum))}
            {_info_row('Aktionszeit', f"{event.startzeit} – {event.endzeit} Uhr")}
            {_info_row_rot('Ankunft', ankunft_str)}
            {_info_row_rot('Treffpunkt', treffpunkt_str)}
          </table>""", color)

    karten += _mail_card("Veranstaltungsadresse", ic("standort"),
        f'<p style="margin:0;font-size:14px;color:#374151;line-height:1.6;">{adr}</p>', color)

    weitere_ap = weitere_ap_liste(event)
    weitere_html = ""
    if weitere_ap:
        zeilen = "<br>".join(
            _esc(w["name"]) + (f" · {_esc(w['telefon'])}" if w.get("telefon") else "")
            for w in weitere_ap)
        weitere_html = (f'<p style="margin:12px 0 0;font-size:14px;color:#111827;line-height:1.6;">'
                        f'<span style="font-size:13px;color:#6b7280;">Weitere Ansprechpartner:</span><br>{zeilen}</p>')
    # Reihenfolge statt Bitte: Wer im Briefing unter „Ansprechpartner" ganz oben steht,
    # wird auch angerufen. Mit Teamleitung steht die zuerst, der Kunde erkennbar danach.
    tl = next((m for m in dienstleister_list
               if event.teamleiter_id and m.id == event.teamleiter_id), None)
    if tl and rolle_wort == "Teamleitung":
        ap_titel = "Wen du anrufst"
        ap_rows = (_kontakt_row("Teamleitung", f"{tl.vorname} {tl.nachname}", tl.telefon,
                                "Erste Anlaufstelle für alle Fragen vor Ort.", betont=True)
                   + _kontakt_row("Kunde vor Ort", ap_name, ap_tel,
                                  "Bitte nur über die Teamleitung – direkt nur, "
                                  "wenn sie nicht erreichbar ist."))
    else:
        ap_titel = "Ansprechpartner Kunde"
        ap_rows = _info_row("Name", ap_name) + _info_row("Telefon", ap_tel)
    karten += _mail_card(ap_titel, ic("nachricht"),
                         f'<table {T}>{ap_rows}</table>{weitere_html}', color)

    karten += _mail_card("Team", ic("team"), f'<table {T}>{team_rows}</table>', color)

    karten += _mail_card("Aktionen", ic("kreativaktion"),
        f'<p style="margin:0;font-size:14px;color:#111827;">{_esc(_no_none(event.produkte)) or "–"}</p>', color)
    karten += "__ANLEITUNG__"   # je Person: Anleitungs-Karte direkt nach „Aktionen“

    # Standort & Parken – nur wenn Angaben vorhanden
    sp_rows = ""
    if _no_none(getattr(event, "cl_aufbauort", "")):
        sp_rows += _info_row("Aufbauort", event.cl_aufbauort)
    if _no_none(getattr(event, "cl_parkplatz", "")):
        sp_rows += _info_row("Parkplätze", event.cl_parkplatz)
    if sp_rows:
        karten += _mail_card("Standort &amp; Parken", ic("fahrzeug"), f"<table {T}>{sp_rows}</table>", color)

    # Dresscode & Verpflegung (Kleidungs-Hinweis steht immer)
    dc = (f"<table {T}>"
          + (_info_row("Teamkleidung", event.cl_teamkleidung) if _no_none(getattr(event, "cl_teamkleidung", "")) else "")
          + '<tr><td></td><td style="padding:2px 0 8px;font-size:13px;color:#6b7280;line-height:1.5;">Dazu bitte eine zur Familienveranstaltung passende, gepflegte Hose / Rock / Shorts tragen.</td></tr>'
          + (_info_row("Verpflegung", event.cl_verpflegung) if _no_none(getattr(event, "cl_verpflegung", "")) else "")
          + "</table>")
    karten += _mail_card("Dresscode &amp; Verpflegung", ic("einsatz"), dc, color)

    # Besonderes – nur wenn Inhalt
    bes = ""
    if _no_none(event.hinweise):
        bes += f'<p style="margin:0 0 8px;font-size:14px;color:#374151;line-height:1.55;white-space:pre-line;">{_esc(_no_none(event.hinweise).strip())}</p>'
    if _no_none(getattr(event, "cl_weitere_details", "")):
        bes += f'<p style="margin:0;font-size:14px;color:#374151;line-height:1.55;white-space:pre-line;">{_esc(_no_none(event.cl_weitere_details).strip())}</p>'
    if bes:
        karten += _mail_card("Besonderes", ic("kids_corner"), bes, color)

    # Rechnung senden an (je Marke eigene Anschrift + Mail)
    rechnung_inner = (
        f'<p style="margin:0;font-size:14px;color:#374151;line-height:1.6;">{"<br>".join(_esc(z) for z in ra["zeilen"])}</p>'
        f'<p style="margin:10px 0 0;font-size:14px;color:#374151;">Per Mail an: '
        f'<a href="mailto:{ra["mail"]}" style="color:{color};">{ra["mail"]}</a></p>')
    karten += _mail_card("Rechnung senden an", ic("dokument"), rechnung_inner, color)

    pdf_hinweis_html = ""
    if pdf_hinweis:
        pdf_hinweis_html = (
            '<p style="margin:6px 0 14px;font-size:14px;color:#374151;line-height:1.6;">'
            '&#128206; Dein Briefing hängt auch als <strong>PDF an dieser Mail</strong> – '
            'so kannst du es direkt aufs Handy speichern.</p>')

    portal_btn = f"""
        {pdf_hinweis_html}
        <p style="margin:6px 0 8px;font-size:14px;color:#374151;">Deine Jobs findest du jederzeit in deinem Portal:</p>
        <a href="__PORTAL_URL__" style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;padding:12px 24px;border-radius:8px;font-size:14px;font-weight:600;margin-bottom:8px;">Zum Portal →</a>"""

    # Allgemeine Regeln – je „## "-Abschnitt eine eigene Karte
    regeln_html = ""
    for r_titel, r_punkte in regeln_abschnitte(regeln or "", event.marke):
        li = "".join(
            f'<tr><td style="padding:4px 8px 4px 0;color:{color};font-weight:700;vertical-align:top;">&#9656;</td>'
            f'<td style="padding:4px 0;font-size:14px;color:#374151;line-height:1.55;">{_esc(p)}</td></tr>'
            for p in r_punkte)
        regeln_html += _mail_card(_esc(r_titel), ic("checkliste"), f"<table {T}>{li}</table>", color)

    # Teamleiter-Extras: Hinweis auf die Eventbericht-Mail (inkl. Fotos!) als eigene
    # Karte + das markengerechte Infoblatt als PDF-Anhang. Nur für die Teamleitung –
    # Teamer/Künstler bekommen das normale Briefing.
    infoblatt = _infoblatt_teamleiter(event.marke)
    infoblatt_zeile = ""
    if infoblatt:
        infoblatt_zeile = (
            '<p style="margin:10px 0 0;font-size:13px;color:#6b7280;line-height:1.5;">'
            '&#128206; An dieser Mail hängt außerdem dein <strong>Infoblatt (PDF)</strong> '
            'mit allen wichtigen Infos zu deiner Rolle.</p>')
    tl_karte = _mail_card("Nach dem Event: Eventbericht ausfüllen", ic("checkliste"),
        f'<p style="margin:0;font-size:14px;color:#374151;line-height:1.6;">'
        f'Denk bitte daran: Als <strong>{rolle_wort}</strong> bekommst du kurz nach dem Event '
        f'automatisch eine E-Mail mit dem Link zum <strong>Eventbericht</strong>. '
        f'Bitte fülle ihn zeitnah aus – <strong>inklusive 2–3 Fotos</strong> von der Aktion.</p>'
        f'{infoblatt_zeile}', color)

    for d in dienstleister_list:
        is_tl = bool(event.teamleiter_id and d.id == event.teamleiter_id)
        content = f"""
        <p style="margin:0 0 6px;font-size:16px;color:#111827;">Hallo {_esc(d.vorname)},</p>
        <p style="margin:0 0 22px;font-size:15px;color:#374151;line-height:1.6;">
          hier ist dein Briefing für das bevorstehende Event. Bitte lies es sorgfältig durch.
        </p>
        {_eigene_zeit_hinweis(zeiten.get(d.id))}
        {karten.replace("__ANLEITUNG__", "" if (rollen or {}).get(d.id) == "Künstler"
                        else _anleitung_karte(anleitungen, base_url, d, color))}
        {tl_karte if is_tl else ""}
        {portal_btn.replace('__PORTAL_URL__', _mit_tipp(base_url + '/portal', d))}
        {regeln_html}"""
        anhaenge_d = anhaenge
        if is_tl and infoblatt:
            anhaenge_d = list(anhaenge or []) + [infoblatt]
        # Logistiker: bei jedem Briefing die Lager-Anleitung dazu (Aykut 01.12.2026)
        if getattr(event, "logistiker_id", None) and d.id == event.logistiker_id:
            lager = _lager_anleitung()
            if lager:
                anhaenge_d = list(anhaenge_d or []) + [lager]
        _deliver(d.email, subject, _wrap(content, color, cfg), anhaenge_d)


def send_wiedervorlage_digest(to_email, wvs, heute):
    """Tägliche Sammel-Erinnerung an einen Admin: alle offenen Wiedervorlagen,
    die heute fällig oder überfällig sind. `wvs` = Liste von KundeWiedervorlage."""
    cfg = get_config()
    color = "#1D4E89"
    prio_dot = {"hoch": "#c0473f", "mittel": "#b07d1a", "niedrig": "#9ca3af"}
    anzahl = len(wvs)
    n_ueber = sum(1 for w in wvs if w.faellig and w.faellig < heute)

    rows = ""
    for w in wvs:
        ist_ueber = w.faellig and w.faellig < heute
        label = "überfällig" if ist_ueber else "heute fällig"
        label_color = "#b91c1c" if ist_ueber else "#b07d1a"
        dot = prio_dot.get(w.prioritaet, "#9ca3af")
        firma = w.kunde.firma if w.kunde else "–"
        rows += f"""
        <tr>
          <td style="padding:10px 0;border-bottom:1px solid #f0f0f0;">
            <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:{dot};margin-right:8px;vertical-align:middle;"></span>
            <span style="font-size:14px;color:#111827;font-weight:500;">{w.titel}</span><br>
            <span style="font-size:13px;color:#6b7280;margin-left:16px;">{firma}</span>
          </td>
          <td style="padding:10px 0;border-bottom:1px solid #f0f0f0;text-align:right;white-space:nowrap;vertical-align:top;">
            <span style="font-size:13px;font-weight:600;color:{label_color};">{label}</span><br>
            <span style="font-size:12px;color:#9ca3af;">{de_date(w.faellig)}</span>
          </td>
        </tr>"""

    intro = f"{anzahl} Wiedervorlage{'n' if anzahl != 1 else ''} {'brauchen' if anzahl != 1 else 'braucht'} Aufmerksamkeit"
    if n_ueber:
        intro += f" – davon {n_ueber} überfällig"

    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">🔔 Guten Morgen,</p>
    <p style="margin:0 0 20px;font-size:15px;color:#374151;line-height:1.6;">{intro}.</p>
    <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom:24px;">{rows}</table>
    <a href="https://kindsalabim-events.onrender.com/admin/crm/dashboard"
       style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;
              padding:14px 28px;border-radius:8px;font-size:15px;font-weight:600;">
      Zum CRM-Dashboard →
    </a>
    <p style="margin:20px 0 0;font-size:13px;color:#9ca3af;">
      Diese Erinnerung kommt täglich, solange offene Wiedervorlagen fällig oder überfällig sind.
    </p>"""

    subject = f"🔔 {anzahl} Wiedervorlage{'n' if anzahl != 1 else ''} fällig"
    if n_ueber:
        subject += f" ({n_ueber} überfällig)"
    _send(to_email, subject, _wrap(content, color, cfg))


def send_backup(attachments, counts: dict):
    """Schickt die CSV-Dateien (Liste von (dateiname, bytes)) als Anhang an den Admin.
    counts: Beschriftung -> Anzahl (z. B. {'Events': 42, 'Rechnungen': 47, ...})."""
    cfg = get_config()
    color = "#003864"
    datum = datetime.today().strftime("%d.%m.%Y")
    zeilen = "".join(_info_row(label, str(n)) for label, n in counts.items())
    content = f"""
    <p style="margin:0 0 16px;font-size:16px;color:#111827;">🗄️ Wöchentliches Daten-Backup</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      Im Anhang findest du den aktuellen CSV-Export vom <strong>{datum}</strong>.
      Bewahre die E-Mail auf – sie dient als menschenlesbares Notfall-Backup.
    </p>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">{zeilen}</table>
    </div>
    <p style="margin:0;font-size:13px;color:#9ca3af;">
      Tipp: Die CSV-Dateien lassen sich direkt in Excel öffnen (Umlaute inklusive).
    </p>"""

    _deliver(BACKUP_EMPFAENGER, f"🗄️ Backup {datum} – Kindsalabim Events",
             _wrap(content, color, cfg), attachments)


# ── Vorab-Check: unverbindliche Anfrage vor dem Angebot ──────────────────────

def _vorab_zeile(check):
    zeit = (f"{check.startzeit} – {check.endzeit} Uhr" if check.startzeit and check.endzeit
            else (f"ab {check.startzeit} Uhr" if check.startzeit else ""))
    return zeit


def send_vorabanfrage(dienstleister, check, ja_url: str, nein_url: str, budget=None):
    """Unverbindliche Anfrage, BEVOR der Kunde ein Angebot bekommt.

    Muss ohne jeden Zweifel als „noch keine Buchung" lesbar sein – sonst trägt sich
    jemand den Termin als Auftrag ein (genau der Ärger, den das Feature verhindern
    soll). Antwort per Klick, ohne Portal-Login."""
    cfg = get_config()
    color = _brand_color(check.marke)
    budget_txt = (f"{budget:.2f} € pauschal (inkl. Fahrtkosten)".replace(".", ",")
                  if budget else "")
    frist_txt = de_date(check.frist) if check.frist else ""
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {_esc(dienstleister.vorname)},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">
      wir haben eine Anfrage und möchten dich fragen, <strong>bevor</strong> wir dem Kunden ein
      Angebot schicken: Hättest du an dem Tag Zeit und Lust?
    </p>
    <div style="background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;padding:16px 20px;margin-bottom:20px;">
      <p style="margin:0;font-size:15px;color:#9a3412;line-height:1.6;">
        <strong>Das ist noch keine Buchung.</strong> Sagst du zu, halte uns den Termin bitte
        {("bis " + frist_txt) if frist_txt else "ein paar Tage"} frei. Bis dahin sagen wir dir
        sicher Bescheid, ob der Kunde bucht oder nicht.
      </p>
    </div>
    <div style="background:#f9fafb;border-radius:8px;padding:20px 24px;margin-bottom:24px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Datum', de_date(check.datum))}
        {_info_row('Uhrzeit', _vorab_zeile(check)) if _vorab_zeile(check) else ''}
        {_info_row('Ort', check.veranstaltungsort) if check.veranstaltungsort else ''}
        {_info_row('Aktion', check.aktion) if check.aktion else ''}
        {_info_row('Budget', budget_txt) if budget_txt else ''}
      </table>
    </div>
    <table cellpadding="0" cellspacing="0"><tr>
      <td style="padding-right:10px;">
        <a href="{ja_url}" style="display:inline-block;background:{color};color:#ffffff;
           text-decoration:none;padding:12px 22px;border-radius:8px;font-size:14px;font-weight:600;">
          Ja, ich halte den Termin frei
        </a>
      </td>
      <td>
        <a href="{nein_url}" style="display:inline-block;background:#ffffff;color:#374151;
           border:1px solid #d1d5db;text-decoration:none;padding:12px 22px;border-radius:8px;
           font-size:14px;font-weight:600;">
          Nein, ich kann nicht
        </a>
      </td>
    </tr></table>
    <p style="margin:20px 0 0;font-size:14px;color:#6b7280;line-height:1.6;">
      Ein Klick genügt, du musst dich nirgends anmelden. Bitte antworte kurzfristig.
      Wir brauchen die Rückmeldung für unser Angebot.
    </p>"""
    subject = f"(Unverbindliche Anfrage) {check.aktion or 'Einsatz'} am {de_date(check.datum)}"
    _send(dienstleister.email, subject, _wrap(content, color, cfg))


def send_vorab_entwarnung(dienstleister, check, gebucht: bool = False):
    """Rückmeldung nach der unverbindlichen Anfrage: Der Kunde hat nicht gebucht
    (Termin wieder frei) – oder doch, dann folgt die richtige Anfrage."""
    cfg = get_config()
    color = _brand_color(check.marke)
    if gebucht:
        kern = ("gute Nachricht: Der Kunde hat gebucht. Die richtige Anfrage mit allen "
                "Angaben bekommst du gleich per Mail. Bitte dort noch einmal zusagen.")
        subject = f"Gebucht: {check.aktion or 'Einsatz'} am {de_date(check.datum)}"
        schluss = "Danke, dass du dir den Tag freigehalten hast."
    else:
        kern = ("der Kunde hat sich gegen die Buchung entschieden. Du kannst den Termin "
                "wieder freigeben.")
        subject = f"Termin wieder frei: {de_date(check.datum)}"
        schluss = ("Danke, dass du dir den Tag freigehalten hast. Wir melden uns bald "
                   "wieder mit neuen Anfragen.")
    content = f"""
    <p style="margin:0 0 8px;font-size:16px;color:#111827;">Hallo {_esc(dienstleister.vorname)},</p>
    <p style="margin:0 0 16px;font-size:15px;color:#374151;line-height:1.6;">{kern}</p>
    <div style="background:#f8fafc;border-left:3px solid #94a3b8;border-radius:0 8px 8px 0;padding:16px 20px;margin-bottom:20px;">
      <table cellpadding="0" cellspacing="0" width="100%">
        {_info_row('Datum', de_date(check.datum))}
        {_info_row('Aktion', check.aktion) if check.aktion else ''}
        {_info_row('Ort', check.veranstaltungsort) if check.veranstaltungsort else ''}
      </table>
    </div>
    <p style="margin:0;font-size:15px;color:#374151;line-height:1.6;">{schluss}</p>"""
    _send(dienstleister.email, subject, _wrap(content, color, cfg))
