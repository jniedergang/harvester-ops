"""2.11.2 (point 369) : collecte des pilotes invités depuis la fenêtre
d'audit. Administrateur seulement, contrôlé par le serveur ; droit pods/exec
vérifié avant le lancement ; drivers.csv téléchargeable.

Mutations rapportées (rapport 2.11.2) : contrôle d'administrateur retiré de
`_reports_flags` -> test_guest_drivers_role[viewer] et [operator] échouent ;
`--guest-drivers` jamais ajouté à la commande -> test_run_with_drivers
échoue ; drivers.csv absent de REPORT_TYPES -> test_drivers_csv_download
échoue.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_reports_routes_2110 import env, launch, listener, rs, wait, wapp  # noqa: E402,F401


@pytest.mark.parametrize("role,code", [("viewer", 403), ("operator", 403), ("admin", 202)])
def test_guest_drivers_role(env, role, code):
    env["user"]["role"] = role
    r = launch(env, ("h1",), guest_drivers=True)
    assert r.status_code == code, r.get_json()
    if code == 403:
        assert r.get_json()["code"] == "admin-required" and not wapp.ACTIONS
    else:
        wait(r.get_json()["action_id"])


@pytest.mark.parametrize("role,code", [("viewer", 403), ("admin", 200)])
def test_check_with_drivers_role(env, role, code):
    env["user"]["role"] = role
    r = env["client"].post("/api/reports/check", json={"clusters": ["h1"], "guest_drivers": True})
    assert r.status_code == code
    if code == 200:
        row = r.get_json()["clusters"][0]
        assert row["exec"]["state"] in ("yes", "unknown")
        assert not wapp.ACTIONS


@pytest.mark.parametrize("path,body,code", [
    ("/api/reports", {"clusters": ["h1"], "guest_drivers": "yes"}, "invalid-guest-drivers"),
    ("/api/reports/check", {"clusters": ["h1"], "guest_drivers": 1}, "invalid-guest-drivers"),
    ("/api/reports/check", {"clusters": ["h1"], "guest": "no"}, "invalid-guest"),
])
def test_invalid_flags(env, path, body, code):
    env["user"]["role"] = "admin"
    r = env["client"].post(path, json=body)
    assert r.status_code == 400 and r.get_json()["code"] == code


def test_check_without_drivers_has_no_exec(env):
    r = env["client"].post("/api/reports/check", json={"clusters": ["h1"]})
    row = r.get_json()["clusters"][0]
    assert "exec" not in row and "GuestExec" not in row["can_list"] and row["can_list"]["GuestOSInfo"] is True
    assert {"DRIVER-MIX", "DRIVER-OUTDATED", "DRIVER-NOT-WHQL"} <= set(row["not_evaluable"])


def test_check_passes_the_flags(env, monkeypatch):
    seen = {}
    real = wapp.subprocess.run

    def spy(cmd, **kw):
        seen["cmd"] = cmd
        return real(cmd, **kw)
    monkeypatch.setattr(wapp.subprocess, "run", spy)
    env["user"]["role"] = "admin"
    env["client"].post("/api/reports/check", json={"clusters": ["h1"], "guest": False, "guest_drivers": True})
    assert "--no-guest" in seen["cmd"] and "--guest-drivers" in seen["cmd"]
    env["client"].post("/api/reports/check", json={"clusters": ["h1"]})
    assert "--no-guest" not in seen["cmd"] and "--guest-drivers" not in seen["cmd"]


def test_run_with_drivers(env):
    env["user"]["role"] = "admin"
    got = launch(env, ("h1",), guest_drivers=True).get_json()
    run = wait(got["action_id"])
    assert run.status == "done", run.error_summary
    assert "--guest-drivers" in run.cmd and run.result["guest_drivers"] is True
    seen = [json.loads(x) for x in env["log"].read_text().splitlines()]
    assert seen[-1]["collect_guest_drivers"] is True
    meta = env["client"].get(f"/api/reports/{got['report_id']}").get_json()
    assert meta["guest_drivers"] is True and "drivers.csv" in meta["files"]


def test_run_without_drivers_is_the_default(env):
    env["user"]["role"] = "admin"
    got = launch(env, ("h1",)).get_json()
    run = wait(got["action_id"])
    assert "--guest-drivers" not in run.cmd and run.result["guest_drivers"] is False
    assert json.loads(env["log"].read_text().splitlines()[-1])["collect_guest_drivers"] is False


def test_drivers_csv_download(env):
    rid = rs.new_id()
    scope, sid = rs.scope_of(["h1"])
    rs.save(env["state"], rid, {"report.html": "<html></html>", "report.json": "{}", "vms.csv": "cluster\n",
                                "findings.csv": "cluster\n", "drivers.csv": "cluster,namespace,vm\nh1,=x,vm\n"},
            {"created_at": "2026-12-03T10:00:00Z", "author": "alice", "role": "viewer", "mode": "delegated",
             "clusters": ["h1"], "scope": scope, "scope_id": sid})
    r = env["client"].get(f"/api/reports/{rid}/download/drivers.csv")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/csv")
    assert r.headers["Content-Disposition"] == f'attachment; filename="harvester-audit-{rid}-drivers.csv"'
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_older_report_without_drivers_csv_is_404(env):
    rid = rs.new_id()
    scope, sid = rs.scope_of(["h1"])
    rs.save(env["state"], rid, {"report.html": "<html></html>", "report.json": "{}", "vms.csv": "c\n",
                                "findings.csv": "c\n"},
            {"created_at": "2026-12-03T10:00:00Z", "author": "alice", "role": "viewer", "mode": "delegated",
             "clusters": ["h1"], "scope": scope, "scope_id": sid})
    assert env["client"].get(f"/api/reports/{rid}/download/drivers.csv").status_code == 404
