"""2.11.0 tâche 5 : routes de la section Rapports (rôles, corps, actions,
concurrence, identité des lectures).

L'outil réel `bin/harvester-audit.py` est lancé par l'action, avec le faux
harvester-reports (API 0.2.0) en tête de PYTHONPATH et un faux `kubectl`
en tête de PATH.

Mutations rapportées (rapport 2.11.0, tâche 5) : « lecture du kubeconfig
dans le fil de travail » (résolution déplacée dans `setup`, hors requête,
identité perdue) -> test_identity_per_mode[delegated] échoue ; « rapport
d'autrui en 403 » -> test_other_viewer_gets_404 échoue ; « suppression
ouverte aux opérateurs » -> test_roles échoue.
"""

import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))

import app as wapp  # noqa: E402
import reports_store as rs  # noqa: E402
from test_harvester_audit_cli_2110 import FAKE, FAKE_KUBECTL  # noqa: E402

CLUSTERS = ("h1", "h2", "h3")


@pytest.fixture()
def listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(64)
    yield f"https://127.0.0.1:{s.getsockname()[1]}"
    s.close()


@pytest.fixture()
def env(tmp_path, monkeypatch, listener):
    wapp.app.config["TESTING"] = True
    state = tmp_path / "state"
    state.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    k = bindir / "kubectl"
    k.write_text(FAKE_KUBECTL.replace("@LOG@", str(tmp_path / "kubectl.log")))
    k.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(FAKE))
    log = tmp_path / "lib.log"
    kcs = {}
    for n in CLUSTERS:
        p = tmp_path / f"{n}.kc"
        p.write_text(json.dumps({"server": listener, "fake": {"log": str(log)}}))
        kcs[n] = str(p)
    user = {"name": "alice", "role": "viewer", "ident": None, "sso": False}
    monkeypatch.setattr(wapp, "_state_dir", lambda: state)
    monkeypatch.setattr(wapp, "current_user", lambda: user["name"])
    monkeypatch.setattr(wapp, "current_role", lambda: user["role"])
    monkeypatch.setattr(wapp, "current_cluster_identity", lambda: user["ident"])
    monkeypatch.setattr(wapp, "_sso_session", lambda: object() if user["sso"] else None)
    monkeypatch.setattr(wapp, "load_config_ro", lambda: {"clusters": [{"name": n} for n in CLUSTERS]})
    monkeypatch.setattr(wapp, "_visible_cluster_names", lambda: {"h1", "h2"} if user["sso"] else set(CLUSTERS))
    resolved = []

    def kfc(name):
        # la vraie fonction lit la requête (session, identité) : on note ce qu'elle voit
        resolved.append((name, user["ident"], user["sso"], wapp.has_request_context()))
        return kcs[name] + (".sso" if user["sso"] else ".as" if user["ident"] else "")
    for n in CLUSTERS:
        for suffix in (".sso", ".as"):
            Path(kcs[n] + suffix).write_text(Path(kcs[n]).read_text())
    monkeypatch.setattr(wapp, "_kubectl_for_cluster", kfc)
    with wapp.ACTIONS_LOCK:
        before = dict(wapp.ACTIONS)
        wapp.ACTIONS.clear()
    yield {"client": wapp.app.test_client(), "state": state, "user": user, "kcs": kcs, "log": log,
           "resolved": resolved, "tmp": tmp_path}
    with wapp.ACTIONS_LOCK:
        wapp.ACTIONS.clear()
        wapp.ACTIONS.update(before)


def wait(aid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        run = wapp.ACTIONS.get(aid)
        if run is not None and run.status in ("done", "error", "cancelled"):
            return run
        time.sleep(0.05)
    raise AssertionError("action did not finish")


def launch(env, clusters=("h1",), **body):
    return env["client"].post("/api/reports", json=dict({"clusters": list(clusters)}, **body),
                              headers={"Origin": "http://localhost"})


def stored(env, author="alice", clusters=("h1",)):
    rid = rs.new_id()
    scope, sid = rs.scope_of(clusters)
    rs.save(env["state"], rid, {"report.html": "<!DOCTYPE html><html><head><title>t</title></head><body>"
                                               "<a href='https://docs.harvesterhci.io/'>doc</a></body></html>",
                                "report.json": "{}", "vms.csv": "cluster\n", "findings.csv": "cluster\n"},
            {"created_at": "2026-11-30T10:00:00Z", "author": author, "role": "viewer", "mode": "delegated",
             "clusters": list(clusters), "scope": scope, "scope_id": sid})
    return rid


# ---------------------------------------------------------------------------
# Rôles et limites
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path,method,role", [
    ("/api/reports", "GET", "viewer"),
    ("/api/reports", "POST", "viewer"),
    ("/api/reports/check", "POST", "viewer"),
    ("/api/reports/ar-0123456789ab", "GET", "viewer"),
    ("/api/reports/ar-0123456789ab/view", "GET", "viewer"),
    ("/api/reports/ar-0123456789ab/download/vms.csv", "GET", "viewer"),
    ("/api/reports/ar-0123456789ab", "DELETE", "admin"),
])
def test_roles(path, method, role):
    assert wapp.required_role_for(path, method) == role


def test_rate_limit_strings_are_valid():
    from limits import parse_many
    src = (ROOT / "web" / "app.py").read_text()
    for fn in ("api_reports_check", "api_reports_run", "api_report_delete"):
        block = src[src.index(f"def {fn}(") - 200:src.index(f"def {fn}(")]
        lim = block.rsplit('@_rate_limit("', 1)[1].split('")', 1)[0]
        assert parse_many(lim), (fn, lim)


def test_metric_labels():
    assert wapp._metric_action("report-run:ar-0123456789ab") == "report:run"
    assert wapp._metric_action("report-delete:ar-0123456789ab") == "report:delete"


# ---------------------------------------------------------------------------
# Lancement
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,body,code,err", [
    ("empty list", {"clusters": []}, 400, "invalid-clusters"),
    ("not a list", {"clusters": "h1"}, 400, "invalid-clusters"),
    ("21 clusters", {"clusters": [f"c{i}" for i in range(21)]}, 400, "too-many-clusters"),
    ("invalid name", {"clusters": ["../x"]}, 400, "invalid-clusters"),
    ("duplicate", {"clusters": ["h1", "h1"]}, 400, "duplicate-cluster"),
    ("unknown cluster", {"clusters": ["nope"]}, 404, "cluster_not_visible"),
    ("label too long", {"clusters": ["h1"], "label": "x" * 81}, 400, "invalid-label"),
    ("label with control char", {"clusters": ["h1"], "label": "a\nb"}, 400, "invalid-label"),
    ("guest not bool", {"clusters": ["h1"], "guest": "yes"}, 400, "invalid-guest"),
])
def test_invalid_bodies(env, label, body, code, err):
    r = env["client"].post("/api/reports", json=body)
    assert r.status_code == code and r.get_json()["code"] == err, label
    assert not wapp.ACTIONS


def test_cluster_hidden_from_the_rancher_session(env):
    env["user"]["sso"] = True
    r = launch(env, ("h1", "h3"))
    assert r.status_code == 404 and r.get_json() == {"error": "unknown cluster", "code": "cluster_not_visible",
                                                     "clusters": ["h3"]}


def test_run_stores_a_combined_report(env):
    r = launch(env, ("h1", "h2"), label="monthly")
    assert r.status_code == 202
    aid, rid = r.get_json()["action_id"], r.get_json()["report_id"]
    run = wait(aid)
    assert run.status == "done", run.error_summary
    assert run.action == f"report-run:{rid}" and run.required_role == "viewer"
    assert run.result["summary"]["vms"] == 4 and run.result["report_id"] == rid
    meta = env["client"].get(f"/api/reports/{rid}").get_json()
    assert meta["clusters"] == ["h1", "h2"] and meta["label"] == "monthly" and meta["author"] == "alice"
    assert meta["action_id"] == aid and meta["can_delete"] is False
    lst = env["client"].get("/api/reports").get_json()
    assert [m["id"] for m in lst["reports"]] == [rid] and lst["settings"] == {"guest_default": True}
    steps = [(e["step_id"], e["status"]) for e in run.events if e.get("type") == "step"]
    assert ("audit:h1", "done") in steps and ("store", "done") in steps


def test_public_command_and_db_have_no_path(env):
    rid = launch(env, ("h1",)).get_json()
    run = wait(rid["action_id"])
    blob = json.dumps({"cmd": run.cmd, "result": run.result,
                       "events": [e for e in run.events]})
    assert str(env["tmp"]) not in blob and "--kubeconfig" not in run.cmd
    db = wapp._actions_db_path() if hasattr(wapp, "_actions_db_path") else None
    if db and Path(db).exists():
        assert str(env["tmp"]) not in Path(db).read_bytes().decode("utf-8", "replace")


def test_partial_report_is_done_with_a_warning(env, monkeypatch):
    Path(env["kcs"]["h2"]).write_text(json.dumps({"server": "https://127.0.0.1:1"}))
    run = wait(launch(env, ("h1", "h2")).get_json()["action_id"])
    assert run.status == "done" and run.error_summary.startswith("partial")
    assert run.result["summary"]["clusters_in_error"] == 1


def test_unresolvable_kubeconfig_never_falls_back(env, monkeypatch):
    real = wapp._kubectl_for_cluster

    def kfc(name):
        if name == "h2":
            raise wapp.IdentityDelegationError("no tmpfs")
        return real(name)
    monkeypatch.setattr(wapp, "_kubectl_for_cluster", kfc)
    r = launch(env, ("h1", "h2"))
    run = wait(r.get_json()["action_id"])
    meta = env["client"].get(f"/api/reports/{r.get_json()['report_id']}").get_json()
    h2 = meta["summary"]["clusters"][1]
    assert h2["errors"][0]["code"] == "identity_unavailable" and h2["vms"] == 0
    assert run.status == "done"                 # rangé, partiel


def test_second_run_of_the_same_person_refused(env):
    Path(env["kcs"]["h1"]).write_text(json.dumps({"server": json.loads(Path(env["kcs"]["h2"]).read_text())["server"],
                                                  "fake": {"sleep": 3}}))
    Path(env["kcs"]["h1"] + ".as").write_text(Path(env["kcs"]["h1"]).read_text())
    first = launch(env, ("h1",)).get_json()
    r = launch(env, ("h2",))
    assert r.status_code == 409 and r.get_json()["code"] == "report-running"
    assert r.get_json()["running"] == first["action_id"]
    wait(first["action_id"])


def test_console_wide_limit(env, monkeypatch):
    (env["state"] / "reports-settings.json").write_text(json.dumps({"max_running": 1, "max_running_per_person": 1}))
    sleepy = json.dumps({"server": json.loads(Path(env["kcs"]["h2"]).read_text())["server"], "fake": {"sleep": 3}})
    Path(env["kcs"]["h1"]).write_text(sleepy)
    first = launch(env, ("h1",)).get_json()
    env["user"]["name"] = "bob"
    r = launch(env, ("h2",))
    assert r.status_code == 429 and r.get_json()["code"] == "reports-busy"
    wait(first["action_id"])


def test_cancel_stores_nothing(env):
    sleepy = json.dumps({"server": json.loads(Path(env["kcs"]["h2"]).read_text())["server"], "fake": {"sleep": 5}})
    Path(env["kcs"]["h1"]).write_text(sleepy)
    got = launch(env, ("h1",)).get_json()
    end = time.time() + 10
    while time.time() < end and (wapp.ACTIONS[got["action_id"]].proc is None):
        time.sleep(0.05)
    time.sleep(0.5)
    env["user"]["name"] = "bob"                 # l'audit d'autrui n'existe pas pour un lecteur
    assert env["client"].delete(f"/api/action/{got['action_id']}").status_code == 404
    env["user"]["name"] = "alice"
    assert wapp.required_role_for(f"/api/action/{got['action_id']}", "DELETE") == "viewer"
    r = env["client"].delete(f"/api/action/{got['action_id']}")
    assert r.status_code in (200, 202), r.get_json()
    run = wait(got["action_id"])
    assert run.status == "cancelled"
    assert not (env["state"] / "reports" / got["report_id"]).exists()
    assert not list((env["state"] / "reports").glob(".ar-*")) if (env["state"] / "reports").exists() else True


def test_run_timeout(env, monkeypatch):
    sleepy = json.dumps({"server": json.loads(Path(env["kcs"]["h2"]).read_text())["server"], "fake": {"sleep": 10}})
    Path(env["kcs"]["h1"]).write_text(sleepy)
    timers = []

    def fake_watch(run, minutes):
        timers.append(minutes)
        import threading
        t = threading.Timer(1.0, lambda: (run.result.update(timed_out=True), run.proc and run.proc.terminate()))
        t.start()
        return t
    monkeypatch.setattr(wapp, "_report_timeout_watch", fake_watch)
    run = wait(launch(env, ("h1",)).get_json()["action_id"])
    assert timers == [30]
    assert run.status == "error" and run.error_summary.startswith("run_timeout")


# ---------------------------------------------------------------------------
# Identité des lectures (décision 339)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode,ident,sso,suffix,who", [
    ("sso", None, True, ".sso", "rancher-session"),
    ("delegated", {"user": "sa:apps:reader"}, False, ".as", "sa:apps:reader"),
    ("console", None, False, "", "console"),
])
def test_identity_per_mode(env, mode, ident, sso, suffix, who):
    env["user"].update(ident=ident, sso=sso)
    r = launch(env, ("h1",))
    run = wait(r.get_json()["action_id"])
    assert run.status == "done", run.error_summary
    assert all(x[3] for x in env["resolved"])          # résolu dans la requête, jamais dans le fil
    seen = json.loads(env["log"].read_text().splitlines()[-1])
    assert seen["kubeconfig"] == env["kcs"]["h1"] + suffix
    meta = env["client"].get(f"/api/reports/{r.get_json()['report_id']}").get_json()
    assert meta["mode"] == mode and meta["identities"] == {"h1": who}
    assert str(env["tmp"]) not in json.dumps(meta)


# ---------------------------------------------------------------------------
# Lecture, visibilité, suppression
# ---------------------------------------------------------------------------
def test_other_viewer_gets_404(env):
    rid = stored(env, author="alice")
    env["user"]["name"] = "bob"
    c = env["client"]
    for path in (f"/api/reports/{rid}", f"/api/reports/{rid}/view", f"/api/reports/{rid}/download/vms.csv"):
        assert c.get(path).status_code == 404, path
    assert c.get("/api/reports").get_json()["reports"] == []
    env["user"]["role"] = "admin"
    assert c.get(f"/api/reports/{rid}").status_code == 200


@pytest.mark.parametrize("path,code", [
    ("/api/reports/ar-XYZ", 400),
    ("/api/reports/ar-0123456789ab", 404),
    ("/api/reports/ar-0123456789abc", 400),
    ("/api/reports/ar-0123456789ab/view", 404),
    ("/api/reports/ar-0123456789ab/download/meta.json", 404),
    ("/api/reports?scope=../x", 400),
])
def test_bad_ids(env, path, code):
    assert env["client"].get(path).status_code == code


def test_delete_is_an_admin_tracked_action(env):
    rid = stored(env)
    c = env["client"]
    assert c.delete(f"/api/reports/{rid}").status_code == 403          # lecteur
    env["user"]["role"] = "operator"
    assert c.delete(f"/api/reports/{rid}").status_code == 403
    env["user"]["role"] = "admin"
    r = c.delete(f"/api/reports/{rid}")
    assert r.status_code == 202
    run = wait(r.get_json()["action_id"])
    assert run.status == "done" and run.action == f"report-delete:{rid}" and run.required_role == "admin"
    assert c.get(f"/api/reports/{rid}").status_code == 404
    assert c.delete(f"/api/reports/{rid}").status_code == 404


def test_check_route(env, listener):
    Path(env["kcs"]["h2"]).write_text(json.dumps({"server": "https://127.0.0.1:1"}))
    Path(env["kcs"]["h2"] + ".as").write_text(Path(env["kcs"]["h2"]).read_text())
    r = env["client"].post("/api/reports/check", json={"clusters": ["h1", "h2"]})
    assert r.status_code == 200
    rows = {x["cluster"]: x for x in r.get_json()["clusters"]}
    assert rows["h1"]["reachable"] is True and rows["h1"]["warnings"] == []
    assert rows["h2"]["reachable"] is False and rows["h2"]["warnings"] == ["cluster_unreachable"]
    assert "MET-CPU-THROTTLE" in rows["h1"]["not_evaluable"]
    assert not wapp.ACTIONS and not (env["state"] / "reports").exists()


def test_kubeconfig_copies_are_held_by_the_action(env, monkeypatch):
    """OpenBao actif, les copies (tmpfs) résolues par la requête sont tenues
    par l'action jusqu'à sa fin (`hold_secrets` sur la commande)."""
    held = []
    real = wapp.ActionRun.hold_secrets
    monkeypatch.setattr(wapp.ActionRun, "hold_secrets", lambda self, *p: held.extend(p) or real(self, *p))
    env["user"]["ident"] = {"user": "sa:apps:reader"}
    run = wait(launch(env, ("h1", "h2")).get_json()["action_id"])
    assert env["kcs"]["h1"] + ".as" in held and env["kcs"]["h2"] + ".as" in held
    assert run.status == "done"


def test_render_crash_is_done_with_a_clear_summary(env, monkeypatch):
    """Revue 2.11.0 I-4 : rendu de la bibliothèque en échec, rapport de
    secours rangé, action « fait » avec un résumé qui le dit."""
    shim = env["tmp"] / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import harvester_reports as h\nh.render_html = lambda r: (_ for _ in ()).throw(TypeError('x'))\n")
    monkeypatch.setenv("PYTHONPATH", f"{shim}:{os.environ['PYTHONPATH']}")
    r = launch(env, ("h1",))
    run = wait(r.get_json()["action_id"])
    assert run.status == "done" and run.error_summary.startswith("audit_crashed"), run.error_summary
    meta = env["client"].get(f"/api/reports/{r.get_json()['report_id']}").get_json()
    assert meta["degraded"] == "audit_crashed"


def test_check_route_bounds_the_tool(env, monkeypatch):
    """M-7 : la route donne une échéance à l'outil, plus courte que son
    propre délai d'attente."""
    seen = {}
    real = wapp.subprocess.run

    def spy(cmd, **kw):
        seen["cmd"], seen["timeout"] = cmd, kw.get("timeout")
        return real(cmd, **kw)
    monkeypatch.setattr(wapp.subprocess, "run", spy)
    assert env["client"].post("/api/reports/check", json={"clusters": ["h1"]}).status_code == 200
    dl = [a for a in seen["cmd"] if a.startswith("--deadline=")]
    assert dl and float(dl[0].split("=")[1]) < seen["timeout"]


def test_cancel_waits_for_the_tool(env):
    """Revue 2.11.0 M-9 : l'annulation laisse l'action en cours (les gardes
    d'occupation la voient encore) jusqu'à la sortie de l'outil, qui range
    alors le statut ; `cancel_waits=False` la dirait annulée aussitôt."""
    sleepy = json.dumps({"server": json.loads(Path(env["kcs"]["h2"]).read_text())["server"], "fake": {"sleep": 10}})
    Path(env["kcs"]["h1"]).write_text(sleepy)
    got = launch(env, ("h1",)).get_json()
    end = time.time() + 20
    while time.time() < end and wapp.ACTIONS[got["action_id"]].proc is None:
        time.sleep(0.05)
    r = env["client"].delete(f"/api/action/{got['action_id']}")
    assert r.get_json()["cancel_requested"] is True
    run = wait(got["action_id"])
    assert run.status == "cancelled"
    # l'action est passée par « annulation demandée » avant que l'outil ne
    # sorte (la réponse elle-même peut déjà dire « cancelled » : l'outil sort vite)
    sts = [e.get("status") for e in run.events if e.get("type") == "status"]
    assert "cancel-requested" in sts and sts.index("cancel-requested") < sts.index("cancelled"), sts


def test_label_starting_with_a_dash(env):
    """Revue 2.11.0 M-4 : `--label=<texte>`, un libellé qui commence par un
    tiret n'est pas pris pour une option."""
    r = launch(env, ("h1",), label="-x monthly")
    run = wait(r.get_json()["action_id"])
    assert run.status == "done", run.error_summary
    assert env["client"].get(f"/api/reports/{r.get_json()['report_id']}").get_json()["label"] == "-x monthly"
    assert "--label=-x monthly" in run.cmd
