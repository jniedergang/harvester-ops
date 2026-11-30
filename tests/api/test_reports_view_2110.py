"""2.11.0 tâche 5 : cadre isolé et téléchargements (décision 341).

Mutations rapportées (rapport 2.11.0, tâche 5) : « CSP globale gardée sur
/view » (route sans ses propres en-têtes) -> test_view_headers échoue ;
« `<base>` inséré à chaque `<head>` » -> test_base_target_once échoue.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(Path(__file__).parent))
from test_reports_routes_2110 import env, listener, stored, wapp  # noqa: E402,F401

CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'self'; sandbox allow-popups allow-popups-to-escape-sandbox")


def test_view_headers(env):
    rid = stored(env)
    r = env["client"].get(f"/api/reports/{rid}/view")
    assert r.status_code == 200
    h = r.headers
    assert h["Content-Type"] == "text/html; charset=utf-8"
    assert h["Content-Security-Policy"] == CSP
    assert h["X-Frame-Options"] == "SAMEORIGIN"
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Referrer-Policy"] == "no-referrer"
    assert h["Cache-Control"] == "no-store"


def test_global_csp_unchanged_elsewhere(env):
    r = env["client"].get("/api/reports")
    assert r.headers["Content-Security-Policy"] == wapp._SECURITY_HEADERS["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]


def test_base_target_once(env):
    rid = stored(env)
    body = env["client"].get(f"/api/reports/{rid}/view").get_data(as_text=True)
    assert body.count('<base target="_blank">') == 1
    assert body.index("<head>") < body.index('<base target="_blank">') < body.index("<title>")


@pytest.mark.parametrize("html,want", [
    (b"<html><HEAD lang='en'><title>x</title></HEAD><head></head>", b"<HEAD lang='en'><base target=\"_blank\"><title>"),
    (b"<p>no head</p>", b"<base target=\"_blank\"><p>no head</p>"),
])
def test_with_base_target(html, want):
    out = wapp._with_base_target(html)
    assert want in out and out.count(b"<base") == 1


@pytest.mark.parametrize("name,ctype,disp", [
    ("report.html", "text/html; charset=utf-8", "harvester-audit-{id}.html"),
    ("report.json", "application/json", "harvester-audit-{id}.json"),
    ("vms.csv", "text/csv; charset=utf-8", "harvester-audit-{id}-vms.csv"),
    ("findings.csv", "text/csv; charset=utf-8", "harvester-audit-{id}-findings.csv"),
])
def test_download_headers(env, name, ctype, disp):
    rid = stored(env)
    r = env["client"].get(f"/api/reports/{rid}/download/{name}")
    assert r.status_code == 200
    assert r.headers["Content-Type"] == ctype
    assert r.headers["Content-Disposition"] == f'attachment; filename="{disp.format(id=rid)}"'
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    if name == "report.html":
        assert r.headers["Content-Security-Policy"] == CSP
    else:
        assert r.headers["Content-Security-Policy"] == wapp._SECURITY_HEADERS["Content-Security-Policy"]


def test_cli_fallback_page_per_cluster(env):
    import reports_store as rs
    rid = rs.new_id()
    scope, sid = rs.scope_of(["h1"])
    rs.save(env["state"], rid, {"report.html": "<html><head></head>index</html>",
                                "report-h1.html": "<html><head></head>legacy h1</html>",
                                "report.json": "{}", "vms.csv": "", "findings.csv": ""},
            {"created_at": "x", "author": "alice", "clusters": ["h1"], "scope": scope, "scope_id": sid})
    c = env["client"]
    assert "legacy h1" in c.get(f"/api/reports/{rid}/view?cluster=h1").get_data(as_text=True)
    assert c.get(f"/api/reports/{rid}/view?cluster=h2").status_code == 404
    assert c.get(f"/api/reports/{rid}/view?cluster=../x").status_code == 400
