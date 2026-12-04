"""2.11.3 : hosts.csv de harvester-reports 0.8.0 dans la console.

Un audit lancé par la console range hosts.csv ; le téléchargement le sert
comme les autres CSV ; un rapport rangé avant la 2.11.3 (sans hosts.csv)
répond 404 pour ce fichier et reste lisible. L'audit de la console reste en
direct seul : la commande lancée ne porte jamais `--bundle` (point 373 B).

Mutations rapportées (rapport 2.11.3) : hosts.csv retiré de REPORT_TYPES ->
test_hosts_csv_download échoue ; hosts.csv retiré de reports_store.FILES ->
test_run_stores_hosts_csv et test_hosts_csv_download échouent.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_reports_routes_2110 import env, launch, listener, rs, wait, wapp  # noqa: E402,F401


def _save(env, files):
    rid = rs.new_id()
    scope, sid = rs.scope_of(["h1"])
    rs.save(env["state"], rid, files,
            {"created_at": "2026-12-04T10:00:00Z", "author": "alice", "role": "viewer", "mode": "delegated",
             "clusters": ["h1"], "scope": scope, "scope_id": sid})
    return rid


BASE_FILES = {"report.html": "<html></html>", "report.json": "{}", "vms.csv": "cluster\n", "findings.csv": "cluster\n"}


def test_run_stores_hosts_csv(env):
    got = launch(env, ("h1",)).get_json()
    run = wait(got["action_id"])
    assert run.status == "done", run.error_summary
    assert "--bundle" not in run.cmd
    meta = env["client"].get(f"/api/reports/{got['report_id']}").get_json()
    assert "hosts.csv" in meta["files"]


def test_hosts_csv_download(env):
    rid = _save(env, dict(BASE_FILES, **{"hosts.csv": "cluster,name\nh1,=node-a\n"}))
    r = env["client"].get(f"/api/reports/{rid}/download/hosts.csv")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/csv")
    assert r.headers["Content-Disposition"] == f'attachment; filename="harvester-audit-{rid}-hosts.csv"'
    assert r.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("filename,code", [("hosts.csv", 404), ("report.html", 200), ("vms.csv", 200)])
def test_older_report_without_hosts_csv(env, filename, code):
    rid = _save(env, dict(BASE_FILES))
    assert env["client"].get(f"/api/reports/{rid}/download/{filename}").status_code == code
