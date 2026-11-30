"""2.11.0 (point 330 B) : garde automatique de `kube-system/ingress-expose`.

Harvester 1.9.x supprime le service de remplacement de la console à chaque
démarrage de son contrôleur quand `rke2-traefik` existe ; CAPHV v0.10.1
échoue alors en boucle. La console le repose elle-même (création seule,
gestionnaire harvester-ops, même manifeste que `repair-shim`), seulement si
des clusters CAPHV existent et hors mise à jour de Harvester, en action
suivie ; et le retire quand le CAPHV installé est en v1.10.0 stable ou plus
(il lit le statut de rke2-traefik, notre service sans statut le casse).
Interrupteur à chaud : `capi: {auto_repair_shim: false}`.

Mutations rapportées (rapport 2.11.0, 330 B) : « réparation pendant une mise
à jour » (test du plan `upgrade-running` échoue) ; « réparation sans cluster
CAPHV » (cas `no-caphv-clusters`) ; « préversion v1.10.0-rc1 comptée stable »
(cas rc) ; « interrupteur ignoré » (test_guard_kill_switch) ; « relance à
chaque tour après un échec » (test_guard_backoff).
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))
import capi_stack as cs  # noqa: E402
import hv_upgrade  # noqa: E402
from test_capi_stack import FakeKube, desc, steps  # noqa: E402
from test_capi_stack_191_2101 import FOREIGN, NATIVE, OURS, clusters, installed  # noqa: E402


def upgrading(kube):
    kube.put(hv_upgrade.K_UPGRADE, hv_upgrade.NS, "hvst-upgrade-x", {"metadata": {"labels": {}}})


@pytest.mark.parametrize("version,want", [
    ("v1.10.0", True), ("v1.10.3", True), ("v2.0.0", True), ("1.10.0", True),
    ("v1.10.0-rc1", False), ("v1.9.9", False), ("v0.10.1", False), ("", False), (None, False), ("main", False),
])
def test_caphv_reads_traefik(version, want):
    assert cs.caphv_reads_traefik(version) is want


@pytest.mark.parametrize("label,traefik,svc,caphv,kids,upgrade,want", [
    ("removed by Harvester, CAPHV clusters", "172.16.3.100", None, "v0.10.1", ["apps/a"], False,
     {"action": "repair", "reason": "removed-by-harvester", "vip": "172.16.3.100", "clusters": ["apps/a"]}),
    ("removed, but an upgrade is running", "172.16.3.100", None, "v0.10.1", ["apps/a"], True,
     {"action": None, "reason": "upgrade-running"}),
    ("removed, no CAPHV cluster", "172.16.3.100", None, "v0.10.1", [], False,
     {"action": None, "reason": "no-caphv-clusters"}),
    ("removed, no VIP", None, None, "v0.10.1", ["apps/a"], False,
     {"action": None, "reason": "no-vip"}),
    ("console shim present", "172.16.3.100", OURS, "v0.10.1", ["apps/a"], False,
     {"action": None, "reason": "present"}),
    ("native ingress-expose (1.9.0 from 1.8)", None, NATIVE, "v0.10.1", ["apps/a"], False,
     {"action": None, "reason": "present"}),
    ("foreign manager on our service", "172.16.3.100", FOREIGN, "v0.10.1", ["apps/a"], False,
     {"action": None, "reason": "foreign"}),
    ("no CAPHV", "172.16.3.100", None, None, ["apps/a"], False,
     {"action": None, "reason": "no-caphv"}),
    ("CAPHV v1.10.0 with the console shim", "172.16.3.100", OURS, "v1.10.0", ["apps/a"], False,
     {"action": "remove", "reason": "caphv-reads-traefik", "caphv": "v1.10.0"}),
    ("CAPHV v1.10.0 removes even during an upgrade", "172.16.3.100", OURS, "v1.10.0", [], True,
     {"action": "remove"}),
    ("CAPHV v1.10.0, native ingress-expose kept", None, NATIVE, "v1.10.0", ["apps/a"], False,
     {"action": None, "reason": "not-needed"}),
    ("CAPHV v1.10.0, foreign service kept", "172.16.3.100", FOREIGN, "v1.10.0", ["apps/a"], False,
     {"action": None, "reason": "foreign"}),
    ("CAPHV v1.10.0, nothing there", "172.16.3.100", None, "v1.10.0", ["apps/a"], False,
     {"action": None, "reason": "not-needed"}),
    ("CAPHV v1.10.0-rc1 is not stable: shim kept", "172.16.3.100", OURS, "v1.10.0-rc1", ["apps/a"], False,
     {"action": None}),
])
def test_plan(tmp_path, label, traefik, svc, caphv, kids, upgrade, want):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip=traefik, ingress_expose=svc)
    if caphv:
        installed(kube, caphv)
    if kids:
        clusters(kube, *kids)
    if upgrade:
        upgrading(kube)
    got = cs.shim_guard_plan(kube, d["providers"])
    for k, v in want.items():
        assert got[k] == v, (label, k, got)
    assert kube.created == [] and kube.deleted == []          # lecture seule


def test_guard_repairs_create_only_with_the_repair_shim_manifest(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a", "web/b")
    seen, step = steps()
    plan = cs.shim_guard(kube, d["providers"], step)
    assert plan["action"] == "repair"
    assert kube.created == [("Service", "kube-system", "ingress-expose", "harvester-ops")]
    got = kube.get("services", "kube-system", "ingress-expose")
    want = cs.shim_manifest("172.16.3.100")
    assert got["metadata"]["labels"] == want["metadata"]["labels"] and got["spec"] == want["spec"]
    assert seen[-1] == ("compatibility", "done", "ingress-expose recreated automatically after Harvester "
                                                 "removed it (VIP 172.16.3.100); clusters served again: "
                                                 "apps/a, web/b")


def test_guard_dry_run_writes_nothing(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    seen, step = steps()
    cs.shim_guard(kube, d["providers"], step, dry_run=True)
    assert kube.created == [] and "would repair" in seen[-1][2]


def test_guard_refuses_an_upgrade_started_meanwhile(tmp_path, monkeypatch):
    """Plan lu sans mise à jour, mise à jour démarrée avant la pose : refus
    par `_pose_shim` (relecture), rien n'est créé."""
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    plan = cs.shim_guard_plan(kube, d["providers"])
    monkeypatch.setattr(cs, "shim_guard_plan", lambda k, w: plan)
    upgrading(kube)
    with pytest.raises(RuntimeError, match="upgrade-running"):
        cs.shim_guard(kube, d["providers"], steps()[1])
    assert kube.created == []


def test_guard_removes_the_console_shim_for_caphv_110(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(ingress_expose=OURS)
    installed(kube, "v1.10.0")
    seen, step = steps()
    cs.shim_guard(kube, d["providers"], step)
    assert kube.deleted == [("services", "kube-system", "ingress-expose")]
    assert "removed" in seen[-1][2]


@pytest.mark.parametrize("label,svc,raises,deleted", [
    ("ours", OURS, None, True),
    ("foreign manager appeared", FOREIGN, "ingress-expose-foreign", False),
    ("native", NATIVE, None, False),
    ("absent", None, None, False),
])
def test_remove_shim_rereads(label, svc, raises, deleted):
    kube = FakeKube(ingress_expose=svc)
    if raises:
        with pytest.raises(RuntimeError, match=raises):
            cs.remove_shim(kube, steps()[1])
    else:
        assert cs.remove_shim(kube, steps()[1]) is deleted
    assert bool(kube.deleted) is deleted


# ---------------------------------------------------------------------------
# Outil
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def cli():
    import importlib.util
    s = importlib.util.spec_from_file_location("harvester_capi_2110", ROOT / "bin" / "harvester-capi.py")
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)
    return mod


def _wire(cli, monkeypatch, kube, d, seen):
    monkeypatch.setattr(cli, "kube_from", lambda a: (kube, "/x", None))
    monkeypatch.setattr(cli, "components_from", lambda p: d)
    monkeypatch.setattr(cli, "uninstall_refusal", lambda h: None)
    monkeypatch.setattr(cli, "step", lambda sid, st, msg="": seen.append((sid, st, msg)))


def test_cli_plan_is_read_only_json(cli, tmp_path, monkeypatch, capsys):
    import json
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    _wire(cli, monkeypatch, kube, d, [])
    assert cli.main(["shim-guard", "--kubeconfig", "/x", "--components", "/b", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "repair"
    assert kube.created == []


@pytest.mark.parametrize("label,traefik,svc,caphv,rc,created,deleted", [
    ("repair", "172.16.3.100", None, "v0.10.1", 0, 1, 0),
    ("remove", "172.16.3.100", OURS, "v1.10.0", 0, 0, 1),
    ("nothing", "172.16.3.100", OURS, "v0.10.1", 0, 0, 0),
])
def test_cli_applies(cli, tmp_path, monkeypatch, label, traefik, svc, caphv, rc, created, deleted):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip=traefik, ingress_expose=svc)
    installed(kube, caphv)
    clusters(kube, "apps/a")
    seen = []
    _wire(cli, monkeypatch, kube, d, seen)
    assert cli.main(["shim-guard", "--kubeconfig", "/x", "--components", "/b"]) == rc
    assert (len(kube.created), len(kube.deleted)) == (created, deleted), label
    assert seen[-1][:2] == ("compatibility", "done")


def test_cli_error_step_on_refusal(cli, tmp_path, monkeypatch):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    seen = []
    _wire(cli, monkeypatch, kube, d, seen)
    plan = cs.shim_guard_plan(kube, d["providers"])
    monkeypatch.setattr(cs, "shim_guard_plan", lambda k, w: plan)
    upgrading(kube)
    assert cli.main(["shim-guard", "--kubeconfig", "/x", "--components", "/b"]) == 1
    assert seen[-1][:2] == ("compatibility", "error") and "upgrade-running" in seen[-1][2]


# ---------------------------------------------------------------------------
# Console : le fil de la garde
# ---------------------------------------------------------------------------
@pytest.fixture()
def wapp(monkeypatch, tmp_path):
    sys.path.insert(0, str(ROOT / "web"))
    import app as w
    monkeypatch.setattr(w, "_capi_components_dir", lambda: tmp_path)
    monkeypatch.setattr(w, "_capi_script", lambda: tmp_path / "harvester-capi.py")
    return w


class Run:
    def __init__(self, status="running"):
        self.status, self.id = status, "r1"


def make_guard(w, plans, on=True, clock=None):
    launched = []
    state = {"on": on}

    def launch(cluster, comp, plan):
        run = Run()
        launched.append((cluster, plan["action"], run))
        return run
    g = w.CapiShimGuard(enabled=lambda: state["on"], probe=lambda c, comp: plans.get(c),
                        launch=launch, clusters=lambda: list(plans), clock=clock or (lambda: 0.0))
    return g, launched, state


def test_guard_launches_one_tracked_gesture_per_cluster(wapp):
    plans = {"h1": {"action": "repair", "reason": "removed-by-harvester"},
             "h2": {"action": None, "reason": "present"},
             "h3": {"action": "remove", "reason": "caphv-reads-traefik"},
             "h4": None}
    g, launched, _ = make_guard(wapp, plans)
    assert g.tick() == [("h1", "repair"), ("h3", "remove")]
    assert g.tick() == []                     # actions encore en cours : rien de plus


def test_guard_kill_switch(wapp):
    g, launched, state = make_guard(wapp, {"h1": {"action": "repair"}}, on=False)
    assert g.tick() == [] and launched == []
    state["on"] = True
    assert g.tick() == [("h1", "repair")]


def test_guard_kill_switch_reads_config(wapp, monkeypatch):
    monkeypatch.setattr(wapp, "load_config_ro", lambda: {"capi": {"auto_repair_shim": False}})
    assert wapp._capi_shim_guard_enabled() is False
    monkeypatch.setattr(wapp, "load_config_ro", lambda: {"capi": {}})
    assert wapp._capi_shim_guard_enabled() is True
    monkeypatch.setattr(wapp, "load_config_ro", lambda: {})
    assert wapp._capi_shim_guard_enabled() is True


def test_guard_backoff(wapp):
    now = {"t": 0.0}
    g, launched, _ = make_guard(wapp, {"h1": {"action": "repair"}}, clock=lambda: now["t"])
    assert g.tick() == [("h1", "repair")]
    launched[-1][2].status = "error"
    assert g.tick() == []                     # échec : attente
    assert g.backoff["h1"]["failures"] == 1
    now["t"] = wapp.CAPI_SHIM_GUARD_BACKOFF_S + 1
    assert g.tick() == [("h1", "repair")]
    launched[-1][2].status = "error"
    g.tick()
    assert g.backoff["h1"]["failures"] == 2
    now["t"] += 2 * wapp.CAPI_SHIM_GUARD_BACKOFF_S + 1
    assert g.tick() == [("h1", "repair")]
    launched[-1][2].status = "done"
    g.tick()
    assert "h1" not in g.backoff


def test_guard_without_bundle_does_nothing(wapp, monkeypatch):
    monkeypatch.setattr(wapp, "_capi_components_dir", lambda: None)
    g, launched, _ = make_guard(wapp, {"h1": {"action": "repair"}})
    assert g.tick() == [] and launched == []


def test_guard_launch_is_a_tracked_action_with_clear_label(wapp, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(wapp, "_cluster_kubeconfig_path", lambda c, **kw: "/state/kc-" + c)

    def fake_launch(cluster, kc, sub, args, **kw):
        calls.append((cluster, kc, sub, args, kw))
        r = Run()
        r.result = {}
        return r, None
    monkeypatch.setattr(wapp, "_capi_launch", fake_launch)
    run = wapp.CapiShimGuard._launch_guard("h1", tmp_path, {"action": "repair", "reason": "removed-by-harvester"})
    assert calls[0][2:4] == ("shim-guard", ["--components", str(tmp_path)])
    assert calls[0][4]["label"] == "capi-shim-auto-repair:h1" and calls[0][4]["cluster_user"] is None
    assert run.result == {"by": "console", "auto": True, "plan": "repair", "reason": "removed-by-harvester"}
    calls.clear()
    wapp.CapiShimGuard._launch_guard("h1", tmp_path, {"action": "remove"})
    assert calls[0][4]["label"] == "capi-shim-auto-remove:h1"


def test_history_labels_in_five_languages():
    js = (ROOT / "web" / "static" / "js" / "capi.js").read_text()
    assert "case 'capi-shim-auto-repair': return tr('capi.hist.kind.shimAutoRepair');" in js
    assert "case 'capi-shim-auto-remove': return tr('capi.hist.kind.shimAutoRemove');" in js
    i18n = (ROOT / "web" / "static" / "js" / "i18n.js").read_text()
    assert i18n.count('"capi.hist.kind.shimAutoRepair"') == 5
    assert i18n.count('"capi.hist.kind.shimAutoRemove"') == 5
