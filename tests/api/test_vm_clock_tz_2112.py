"""2.11.2 (point 366) : avertissement de l'éditeur de VM quand
`spec.domain.clock.timezone` est posé sur Harvester 1.9.x (image
virt-launcher sans tzdata : la VM démarre en UTC, règle WIN-CLOCK-UTC de
harvester-reports). Seules les versions touchées le portent.

Mutation rapportée (rapport 2.11.2) : motif `v1.x` au lieu de `v1.9.x` ->
les cas v1.8.2 et v1.10.0 échouent.
"""

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "web"))
wapp = importlib.import_module("app")


@pytest.fixture()
def client(monkeypatch):
    wapp.app.config["TESTING"] = True
    monkeypatch.setattr(wapp, "current_role", lambda: "viewer")
    monkeypatch.setattr(wapp, "current_user", lambda: "alice")
    monkeypatch.setattr(wapp, "_visible_cluster_names", lambda: {"h1"})
    ver = {"v": ""}
    monkeypatch.setattr(wapp, "_cluster_harvester_version", lambda c: ver["v"])
    c = wapp.app.test_client()
    c.ver = ver
    return c


@pytest.mark.parametrize("version,ignored", [
    ("v1.9.0", True), ("v1.9.1", True), ("v1.9.2-rc1", True),
    ("v1.8.2", False), ("v1.10.0", False), ("v2.9.1", False), ("", False),
])
def test_advisories(client, version, ignored):
    client.ver["v"] = version
    r = client.get("/api/clusters/h1/vm-advisories")
    assert r.status_code == 200
    assert r.get_json() == {"cluster": "h1", "harvester_version": version or None, "clock_timezone_ignored": ignored}


def test_unknown_or_hidden_cluster(client):
    assert client.get("/api/clusters/nope/vm-advisories").status_code == 404


def test_role_is_viewer():
    assert wapp.required_role_for("/api/clusters/h1/vm-advisories", "GET") == "viewer"


def test_i18n_five_languages():
    src = (ROOT / "web" / "static" / "js" / "i18n.js").read_text()
    assert src.count('"vm.edit.clockTz"') == 5 and src.count('"vm.edit.t.clockTz"') == 5
