"""Kalender-Client je Thread (Vorfall 21.12.2026).

Mehrere Hintergrund-Syncs teilten sich EINEN httplib2-Client. httplib2 ist nicht
thread-sicher: SSL-Fehler („bad record mac") und am Ende Absturz mit Exit 134.
Jetzt baut jeder Thread seinen eigenen Client und nutzt ihn wieder.

conftest.py ersetzt calendar_service._service durch ein No-op, deshalb lädt
dieser Test das Modul frisch unter eigenem Namen.
"""
import importlib.util
import sys
import threading
import types
from pathlib import Path


def _frisches_modul(monkeypatch):
    pfad = Path(__file__).resolve().parent.parent / "calendar_service.py"
    spec = importlib.util.spec_from_file_location("calendar_service_frisch", pfad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "get_config",
                        lambda: {"google_calendar_credentials": {"typ": "test"}})
    # Google-Bibliotheken durch Attrappen ersetzen: kein Netz, kein echter Schlüssel.
    sa = types.SimpleNamespace(Credentials=types.SimpleNamespace(
        from_service_account_info=lambda info, scopes: object()))
    oauth2 = types.ModuleType("google.oauth2")
    oauth2.service_account = sa
    discovery = types.ModuleType("googleapiclient.discovery")
    discovery.build = lambda *a, **kw: object()
    monkeypatch.setitem(sys.modules, "google.oauth2", oauth2)
    monkeypatch.setitem(sys.modules, "google.oauth2.service_account", sa)
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", discovery)
    return mod


def test_gleicher_thread_nutzt_client_wieder(monkeypatch):
    mod = _frisches_modul(monkeypatch)
    a = mod._service()
    assert a is not None
    assert mod._service() is a


def test_jeder_thread_hat_eigenen_client(monkeypatch):
    mod = _frisches_modul(monkeypatch)
    haupt = mod._service()
    andere = []
    t = threading.Thread(target=lambda: andere.append(mod._service()))
    t.start()
    t.join()
    assert andere[0] is not None
    assert andere[0] is not haupt
