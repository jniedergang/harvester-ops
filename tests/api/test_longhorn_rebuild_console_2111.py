"""2.11.1 : la console termine un rétablissement Longhorn laissé en attente.

Quand `harvester-startup.sh` n'a pas pu rétablir la reconstruction des
répliques (Longhorn prêt trop tard après un démarrage à froid, vécu sur
harv1 le 01/12/2026), le marqueur de l'arrêt reste. La console :
- le dit (constat `longhorn.rebuild_finding` de /api/status, pastille
  `rebuild` du menu des hôtes) ; dit aussi un 0 posé sans marqueur ;
- propose l'action suivie `rebuild-restore` (admin, `harvester-startup.sh
  --restore-only`) ;
- la lance d'elle-même dès que Longhorn est prêt, si aucun arrêt ni
  démarrage ne tourne (`LonghornRebuildGuard`, interrupteur
  `longhorn.auto_restore_rebuild`), jamais pour un 0 sans marqueur.
"""

import fcntl
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "bin" / "lib"))
os.environ.setdefault("HARVESTER_OPS_DISABLE_RATELIMIT", "1")
import app as wapp  # noqa: E402
import longhorn_maint as lm  # noqa: E402


class _NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


@pytest.fixture
def env(monkeypatch, tmp_path):
    state = tmp_path / "state"
    monkeypatch.setattr(wapp, "_state_dir", lambda: state)
    monkeypatch.setattr(wapp, "LOG_DIR", tmp_path / "logs")
    cfg = {"clusters": [{"name": "c1"}, {"name": "c2"}]}
    monkeypatch.setattr(wapp, "load_config", lambda: cfg)
    monkeypatch.setattr(wapp, "load_config_ro", lambda: cfg)
    monkeypatch.setattr(wapp.threading, "Thread", _NoThread)
    with wapp.ACTIONS_LOCK:
        saved = dict(wapp.ACTIONS)
        wapp.ACTIONS.clear()
    yield {"state": state, "cfg": cfg}
    with wapp.ACTIONS_LOCK:
        wapp.ACTIONS.clear()
        wapp.ACTIONS.update(saved)


def _running(action, cluster, status="running", dry_run=False):
    run = wapp.ActionRun("busy0000001", action, cluster, ["true"], dry_run=dry_run)
    run.status = status
    wapp.ACTIONS[run.id] = run
    return run


# ---------------------------------------------------------------------------
# L'action suivie et sa parité avec la ligne de commande
# ---------------------------------------------------------------------------

def test_restore_action_runs_startup_restore_only(env):
    run = wapp.start_action("rebuild-restore", "c1", extra_args=["--longhorn-timeout", "300"])
    assert run.action == "rebuild-restore" and run.cluster == "c1"
    assert run.cmd[2].endswith("harvester-startup.sh")
    assert run.cmd[3:5] == ["--cluster", "c1"]
    assert "--restore-only" in run.cmd and run.cmd[-2:] == ["--longhorn-timeout", "300"]


@pytest.mark.parametrize("running, blocked", [
    ("shutdown", True), ("startup", True), ("rebuild-restore", True), ("deploy:c1", True),
    ("vm-start:c1", False),
])
def test_restore_is_refused_while_the_cluster_is_held(env, running, blocked):
    _running(running, "c1")
    if blocked:
        with pytest.raises(wapp.ActionBusy):
            wapp.start_action("rebuild-restore", "c1")
    else:
        assert wapp.start_action("rebuild-restore", "c1").action == "rebuild-restore"


def test_a_shutdown_is_refused_while_a_restore_runs(env):
    _running("rebuild-restore", "c1")
    with pytest.raises(wapp.ActionBusy):
        wapp.start_action("shutdown", "c1")
    assert wapp.start_action("shutdown", "c2").cluster == "c2"


def test_the_route_is_admin_only():
    path = "/api/clusters/c1/longhorn-rebuild/restore"
    assert wapp.required_role_for(path, "POST") == "admin"


def test_the_route_launches_the_tracked_action(env):
    lm.write(env["state"], "c1", "3")
    wapp.app.config["TESTING"] = True
    c = wapp.app.test_client()
    r = c.post("/api/clusters/c1/longhorn-rebuild/restore", json={})
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["action"] == "rebuild-restore" and body["target"] == "3"
    run = wapp.ACTIONS[body["id"]]
    assert run.result == {"by": "person", "auto": False}
    assert run.cmd[-2:] == ["--longhorn-timeout", str(wapp.LH_RESTORE_MANUAL_TIMEOUT_S)]
    assert c.post("/api/clusters/c1/longhorn-rebuild/restore", json={}).status_code == 409
    assert c.post("/api/clusters/nope/longhorn-rebuild/restore", json={}).status_code == 404


# ---------------------------------------------------------------------------
# Le constat
# ---------------------------------------------------------------------------

def test_status_carries_the_finding(env):
    lm.write(env["state"], "c1", "3", now=1764618000)
    out = json.dumps({"longhorn": {"concurrent_rebuild_limit": "0"}, "summary": {}})
    f = json.loads(wapp._status_with_rebuild_finding("c1", out))["longhorn"]["rebuild_finding"]
    assert f["code"] == "maintenance-left" and f["since"] == "2025-12-01T19:40:00Z"
    assert f["target"] == "3" and f["auto"] is True and f["busy"] is False


def test_status_finding_for_a_zero_without_marker_is_not_automatic(env):
    out = json.dumps({"longhorn": {"concurrent_rebuild_limit": "0"}})
    f = json.loads(wapp._status_with_rebuild_finding("c1", out))["longhorn"]["rebuild_finding"]
    assert f["code"] == "disabled" and f["auto"] is False


def test_status_without_issue_says_nothing(env):
    out = json.dumps({"longhorn": {"concurrent_rebuild_limit": "5"}})
    assert json.loads(wapp._status_with_rebuild_finding("c1", out))["longhorn"]["rebuild_finding"] is None
    assert wapp._status_with_rebuild_finding("c1", "not json") == "not json"


def test_status_finding_says_busy_during_a_sequence(env):
    lm.write(env["state"], "c1", "3")
    _running("shutdown", "c1")
    out = json.dumps({"longhorn": {"concurrent_rebuild_limit": "0"}})
    assert json.loads(wapp._status_with_rebuild_finding("c1", out))["longhorn"]["rebuild_finding"]["busy"]


def test_status_route_adds_the_finding(env, monkeypatch):
    lm.write(env["state"], "c1", "3")
    monkeypatch.setattr(wapp, "_kubectl_for_cluster", lambda c: "/kc")
    monkeypatch.setattr(wapp, "_cluster_reachable", lambda kc, **k: True)
    monkeypatch.setattr(wapp.subprocess, "check_output",
                        lambda *a, **k: json.dumps({"longhorn": {"concurrent_rebuild_limit": "0"}}).encode())
    wapp.app.config["TESTING"] = True
    r = wapp.app.test_client().get("/api/status/c1")
    assert r.status_code == 200
    assert r.get_json()["longhorn"]["rebuild_finding"]["code"] == "maintenance-left"


def test_host_menu_notice_from_the_marker_alone(env, monkeypatch):
    lm.write(env["state"], "c1", "3", now=0)
    monkeypatch.setattr(wapp, "_peek_read", lambda *a, **k: None)
    assert wapp._host_rebuild_notice("c1") == {"code": "maintenance-left", "since": "1970-01-01T00:00:00Z"}
    assert wapp._host_rebuild_notice("c2") is None


def test_host_menu_notice_for_a_zero_seen_by_the_overview(env, monkeypatch):
    monkeypatch.setattr(wapp, "_peek_read",
                        lambda ep, kw=None, **k: {"longhorn": {"concurrent_rebuild_limit": "0"}}
                        if ep == "api_status" else None)
    assert wapp._host_rebuild_notice("c2") == {"code": "disabled", "since": None}


def test_the_finding_is_shown_in_the_overview_and_the_host_menu():
    app_js = (ROOT / "web" / "static" / "js" / "app.js").read_text()
    assert "renderRebuildFinding(asked, data.longhorn?.rebuild_finding || null)" in app_js
    assert "/longhorn-rebuild/restore" in app_js
    assert 'id="lh-rebuild-finding"' in (ROOT / "web" / "templates" / "index.html").read_text()
    nav = (ROOT / "web" / "static" / "js" / "host-nav.js").read_text()
    assert "${rebuildBadge(h)}" in nav and "data-tip=" in nav[nav.index("function rebuildBadge"):]


# ---------------------------------------------------------------------------
# La garde automatique
# ---------------------------------------------------------------------------

class Run:
    def __init__(self, status="running", events=()):
        self.status, self.id, self.events = status, "r1", list(events)


SET_AT = "2026-12-01T19:40:12Z"
BEFORE, AFTER = "2026-12-01T19:30:00Z", "2026-12-01T20:05:00Z"
LEFT = {"set_maintenance": True, "previous_value": "3", "set_at": SET_AT, "origin": "shutdown"}


def ready(value="0", started=(AFTER,)):
    return {"ready": True, "value": value, "started": list(started)}


def make_guard(markers, probes, on=True, busy=None, clock=None):
    launched = []
    state = {"on": on}

    def launch(cluster):
        run = Run()
        launched.append((cluster, run))
        return run
    g = wapp.LonghornRebuildGuard(enabled=lambda: state["on"], probe=lambda c: probes.get(c),
                                  launch=launch, clusters=lambda: ["c1", "c2", "c3"],
                                  clock=clock or (lambda: 0.0), busy=busy or (lambda c: None),
                                  marker=lambda c: markers.get(c))
    return g, launched, state


def test_guard_restores_only_clusters_with_a_marker_and_a_ready_longhorn():
    markers = {"c1": LEFT, "c2": LEFT}                         # c3 : aucun marqueur
    probes = {"c1": ready(), "c2": {"ready": False, "value": None, "started": []}, "c3": ready()}
    g, launched, _ = make_guard(markers, probes)
    assert g.tick() == [("c1", "restore")]
    assert [c for c, _ in launched] == ["c1"]
    assert g.tick() == []                                      # action encore en cours


def test_guard_never_touches_a_zero_without_marker_or_a_wanted_zero():
    markers = {"c2": {"set_maintenance": False, "previous_value": None, "set_at": SET_AT}}
    probes = {c: ready() for c in ("c1", "c2", "c3")}
    g, launched, _ = make_guard(markers, probes)
    assert g.tick() == [] and launched == []


@pytest.mark.parametrize("started, acts", [
    ((AFTER,), True),
    ((AFTER, AFTER), True),
    ((BEFORE,), False),                  # arrêt fini, dernier nœud encore allumé
    ((AFTER, BEFORE), False),            # un nœud pas redémarré
    ((), False),                         # aucun conteneur prêt lisible
    ((SET_AT,), False),                  # même seconde : pas après
    (("garbage",), False),
])
def test_guard_acts_only_after_a_restart_since_the_marker(started, acts):
    """Revue I1 : jamais juste après un arrêt dont le dernier nœud s'éteint
    encore (Longhorn y répond toujours, réglage à 0) ; seulement quand chaque
    longhorn-manager prêt a démarré après le marqueur."""
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready(started=started)})
    assert (g.tick() == [("c1", "restore")]) is acts


@pytest.mark.parametrize("marker", [
    dict(LEFT, set_at=None),                                # marqueur abîmé : une personne décide
    {"set_maintenance": True, "previous_value": None, "set_at": None, "corrupt": True},
])
def test_guard_never_acts_without_a_readable_marker_time(marker):
    g, launched, _ = make_guard({"c1": marker}, {"c1": ready()})
    assert g.tick() == [] and launched == []


def test_guard_hands_a_stale_marker_to_the_locked_action():
    """Revue I2 : réglage déjà rétabli, marqueur resté. La garde ne l'efface
    plus elle-même (un arrêt lancé sur l'hôte, invisible d'ici, peut être
    entre son marqueur et son patch à 0) : l'action `rebuild-restore`, qui
    reprend le verrou du cluster, s'en charge."""
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready(value="4")})
    assert g.tick() == [("c1", "restore")] and [c for c, _ in launched] == ["c1"]
    assert not hasattr(g, "_clear")


def test_guard_waits_while_a_sequence_holds_the_cluster():
    busy = {"c1": "startup"}
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready()}, busy=lambda c: busy.get(c))
    assert g.tick() == [] and launched == []
    busy.clear()
    assert g.tick() == [("c1", "restore")]


def test_guard_rechecks_busy_just_before_launching():
    calls = {"n": 0}

    def busy(c):
        calls["n"] += 1
        return "shutdown" if calls["n"] >= 2 else None
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready()}, busy=busy)
    assert g.tick() == [] and launched == []


def test_guard_kill_switch():
    """Coupée : ni action, ni lecture des clusters."""
    g, launched, state = make_guard({"c1": LEFT}, {"c1": ready()}, on=False)
    probed = []
    real = g._probe
    g._probe = lambda c: probed.append(c) or real(c)
    assert g.tick() == [] and launched == [] and probed == []
    state["on"] = True
    assert g.tick() == [("c1", "restore")]


@pytest.mark.parametrize("cfg, enabled", [
    ({"longhorn": {"auto_restore_rebuild": False}}, False),
    ({"longhorn": {"auto_restore_rebuild": True}}, True),
    ({"longhorn": {}}, True), ({}, True),
    ({"longhorn": {"auto_restore_rebuild": "false"}}, True),    # pas un booléen : dit, garde active
])
def test_guard_kill_switch_reads_config(monkeypatch, cfg, enabled):
    monkeypatch.setattr(wapp, "load_config_ro", lambda: cfg)
    assert wapp._lh_auto_enabled() is enabled


def test_guard_backoff():
    now = {"t": 0.0}
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready()}, clock=lambda: now["t"])
    assert g.tick() == [("c1", "restore")]
    launched[-1][1].status = "error"
    assert g.tick() == [] and g.backoff["c1"]["failures"] == 1
    now["t"] = wapp.LH_GUARD_BACKOFF_S + 1
    assert g.tick() == [("c1", "restore")]
    launched[-1][1].status = "done"
    g.tick()
    assert "c1" not in g.backoff


def test_guard_backs_off_quietly_when_the_host_holds_the_lock(caplog):
    """Revue I2 : verrou tenu par une commande de l'hôte (invisible de la
    console empaquetée) : le script rend la main par une étape `lock`
    « skipped », l'action finit sans échec, la garde réessaie plus tard sans
    compter d'échec ni avertir."""
    now = {"t": 0.0}
    g, launched, _ = make_guard({"c1": LEFT}, {"c1": ready()}, clock=lambda: now["t"])
    assert g.tick() == [("c1", "restore")]
    run = launched[-1][1]
    run.status = "done"
    run.events = [{"type": "step", "step_id": "lock", "status": "skipped", "message": "cluster busy"}]
    with caplog.at_level("INFO", logger="harvester-ops.watch"):
        assert g.tick() == []
    assert g.backoff["c1"]["failures"] == 0 and g.backoff["c1"]["busy"] is True
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    now["t"] = wapp.LH_GUARD_BACKOFF_S - 1
    assert g.tick() == []
    now["t"] = wapp.LH_GUARD_BACKOFF_S + 1
    assert g.tick() == [("c1", "restore")]


def test_guard_launch_is_an_automatic_tracked_action(env):
    run = wapp._lh_start_restore("c1", wapp.LH_RESTORE_AUTO_TIMEOUT_S, auto=True)
    assert run.action == "rebuild-restore" and run.result == {"by": "console", "auto": True}
    assert run.cluster_user is None
    assert run.cmd[-3:] == ["--longhorn-timeout", str(wapp.LH_RESTORE_AUTO_TIMEOUT_S), "--if-free"]
    manual = wapp._lh_start_restore("c2", wapp.LH_RESTORE_MANUAL_TIMEOUT_S)
    assert "--if-free" not in manual.cmd


def test_guard_launch_outside_a_request(env):
    """Le fil de la garde n'a pas de requête : start_action sous
    app.app_context() doit passer, sans identité de personne."""
    lm.write(env["state"], "c1", "3", now=lm.parse_time(SET_AT))
    g = wapp.LonghornRebuildGuard(enabled=lambda: True, probe=lambda c: ready(),
                                  clusters=lambda: ["c1"], busy=lambda c: None)
    assert g.tick() == [("c1", "restore")]
    run = g.runs["c1"]
    assert run.action == "rebuild-restore" and run.result["auto"] is True


def test_guard_probe_reads_the_start_of_ready_managers():
    out = "True 2026-12-01T20:05:00Z\nFalse 2026-12-01T20:06:00Z\nTrue\n\nTrue 2026-12-01T20:07:00Z\n"
    assert wapp.LonghornRebuildGuard._started(out) == ["2026-12-01T20:05:00Z", "2026-12-01T20:07:00Z"]


def test_lock_check_warning_is_not_labelled_as_one_guard():
    src = (ROOT / "web" / "app.py").read_text()
    body = src[src.index("def _flock_held("):src.index("def _lock_note(")]
    assert "capi shim guard" not in body and "cluster lock check" in body


@pytest.mark.parametrize("action, cluster, status, dry, busy", [
    ("shutdown", "c1", "running", False, True),
    ("startup", "c1", "starting", False, True),
    ("rebuild-restore", "c1", "running", False, True),
    ("shutdown", "c2", "running", False, False),
    ("startup", "c1", "done", False, False),
    ("shutdown", "c1", "running", True, False),
    ("vm-start:c1", "c1", "running", False, False),
])
def test_busy_by_action(env, action, cluster, status, dry, busy):
    _running(action, cluster, status, dry)
    assert bool(wapp._lh_busy("c1")) is busy


def test_busy_by_cli_lock(env):
    """Arrêt ou démarrage lancé en ligne de commande : verrou de common.sh
    tenu, relu dans /proc/locks sans le prendre."""
    wapp.LOG_DIR.mkdir(parents=True)
    lock = wapp.LOG_DIR / ".lock-c1"
    lock.write_text("startup pid 1\n")
    fd = os.open(lock, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert wapp._lh_busy("c1") == "shutdown-or-startup"
    finally:
        os.close(fd)
    assert wapp._lh_busy("c1") is None


# ---------------------------------------------------------------------------
# La correction de volume reprend la valeur gardée
# ---------------------------------------------------------------------------

def test_volume_fix_uses_the_recorded_value(env):
    lm.write(env["state"], "c1", "3")
    entry = {"longhorn": "pvc-1", "health": "degraded", "findings": [
        {"cause": "rebuild-disabled", "fix": {"kind": "enable-rebuild", "params": {"value": "5"}}}]}
    plan, why = wapp._volume_fix_plan(entry, "enable-rebuild", "c1")
    assert why is None and plan["params"]["value"] == "3"
    assert json.loads(plan["args"][-1]) == {"value": "3"}
    plan, _ = wapp._volume_fix_plan(entry, "enable-rebuild", "c2")
    assert plan["params"]["value"] == "5"
    _running("rebuild-restore", "c1")
    assert wapp._volume_fix_plan(entry, "enable-rebuild", "c1")[0] is None
