"""„Aus Event übernehmen“ aufgeräumt (Aykut 30.11.2026): Gruppen, ohne Abgesagte,
kommende Events nicht mehr abgeschnitten, Serien als eine Zeile."""
from datetime import date, timedelta

from factories import make_event
from routes.buchhaltung import _event_vorschlaege

HEUTE = date.today()


def _jahr_seite(admin):
    return admin.get(f"/admin/buchhaltung?jahr={HEUTE.year}").text


def test_gruppen_und_abgesagte(admin, db):
    frisch = make_event(datum=HEUTE - timedelta(days=5), kunde_firma="Frisch Gruppe GmbH")
    alt = make_event(datum=HEUTE - timedelta(days=100), kunde_firma="Alt Gruppe GmbH")
    bald = make_event(datum=HEUTE + timedelta(days=20), kunde_firma="Bald Gruppe GmbH")
    weg = make_event(datum=HEUTE - timedelta(days=3), kunde_firma="Abgesagt Gruppe GmbH",
                     status="Abgesagt")
    v = {e["id"]: e for e in _event_vorschlaege(db, "beide")}
    assert v[frisch]["gruppe"] == "offen"
    assert v[alt]["gruppe"] == "aelter"
    assert v[bald]["gruppe"] == "kommend"
    assert weg not in v
    h = _jahr_seite(admin)
    assert h.index('label="Noch abzurechnen') < h.index('label="Kommend') < h.index('label="Älter"')
    assert 'id="bh-event-suche"' in h


def test_kommende_werden_nicht_abgeschnitten(admin, db):
    for i in range(65):
        make_event(datum=HEUTE - timedelta(days=60 + i), kunde_firma=f"Masse {i} GmbH")
    bald = make_event(datum=HEUTE + timedelta(days=30), kunde_firma="Vorkasse Ganz Hinten GmbH")
    v = _event_vorschlaege(db, "beide")
    assert any(e["id"] == bald for e in v)
    assert sum(1 for e in v if e["gruppe"] == "aelter") <= 60


def test_serientage_nicht_in_der_hauptliste(admin, db):
    import uuid
    sid = uuid.uuid4().hex[:8]
    t1 = make_event(datum=HEUTE - timedelta(days=4), kunde_firma="Serie Auswahl GmbH", serien_id=sid)
    make_event(datum=HEUTE - timedelta(days=3), kunde_firma="Serie Auswahl GmbH", serien_id=sid)
    h = _jahr_seite(admin)
    haupt = h[h.index('id="bh-event-wahl"'):h.index('id="bh-tage-box"')]
    tage = h[h.index('id="bh-tage-wahl"'):h.index('name="event_id" value=""')]
    assert f'data-id="{t1}"' in haupt and f'data-serie="{sid}"' in haupt
    assert f'data-id="{t1}-tag"' not in haupt
    assert f'data-id="{t1}-tag"' in tage
