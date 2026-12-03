"""2.11.0 (point 330 B) : garde automatique de `kube-system/ingress-expose`.

Harvester 1.9.x supprime le service de remplacement de la console à chaque
démarrage de son contrôleur quand `rke2-traefik` existe ; CAPHV v0.10.1
échoue alors en boucle. La console le repose elle-même (création seule,
gestionnaire harvester-ops, même manifeste que `repair-shim`), seulement si
la pile CAPHV est installée (décision 361 B, même sans cluster enfant) et
hors mise à jour de Harvester, en action
suivie ; et le retire quand le CAPHV installé est en v1.10.0 stable ou plus
(il lit le statut de rke2-traefik, notre service sans statut le casse).
Interrupteur à chaud : `capi: {auto_repair_shim: false}`.

Mutations rapportées (rapport 2.11.0, 330 B) : « réparation pendant une mise
à jour » (test du plan `upgrade-running` échoue) ; « réparation sans pile
CAPHV » (cas « no CAPHV provider ») ; la condition « clusters CAPHV présents »
est retirée par la décision 361 B (cas « provider installed, no CAPHV cluster
yet ») ; « préversion v1.10.0-rc1 comptée stable »
(cas rc) ; « interrupteur ignoré » (test_guard_kill_switch) ; « relance à
chaque tour après un échec » (test_guard_backoff).
Revue finale (I-A, m4, m5) : « une création en cours retient la garde »
(test_guard_runs_while_a_cluster_is_being_created) ; « tout verrou du cluster
retient la garde » et « note périmée prise pour un retrait » (notes du
verrou) ; « /proc/locks illisible = libre » et « journal à chaque tour »
(test_guard_unreadable_proc_locks) ; « la ligne de commande essaie le
verrou » (test_cli_shim_guard_peeks_the_deploy_lock).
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
    # décision 361 B : la pile CAPHV installée suffit, même sans cluster enfant
    ("removed, provider installed, no CAPHV cluster yet", "172.16.3.100", None, "v0.10.1", [], False,
     {"action": "repair", "reason": "removed-by-harvester", "vip": "172.16.3.100", "clusters": []}),
    ("removed, no CAPHV cluster, upgrade running", "172.16.3.100", None, "v0.10.1", [], True,
     {"action": None, "reason": "upgrade-running"}),
    ("no CAPHV provider and no cluster", "172.16.3.100", None, None, [], False,
     {"action": None, "reason": "no-caphv"}),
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
    # 2.11.2 (point 368) : une préversion plus récente que v0.10.1 lit aussi
    # le statut ; notre service la casse et part
    ("CAPHV v1.10.0-rc1 running: our shim removed", "172.16.3.100", OURS, "v1.10.0-rc1", ["apps/a"], False,
     {"action": "remove"}),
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


def test_guard_repairs_with_the_provider_and_no_child_cluster(tmp_path):
    """Décision 361 B : pile CAPHV posée, aucun cluster enfant encore ; le
    remplaçant est reposé pour que le premier cluster puisse se créer."""
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    seen, step = steps()
    plan = cs.shim_guard(kube, d["providers"], step)
    assert plan["action"] == "repair" and plan["clusters"] == []
    assert kube.created == [("Service", "kube-system", "ingress-expose", "harvester-ops")]
    assert seen[-1] == ("compatibility", "done", "ingress-expose recreated automatically after Harvester "
                                                 "removed it (VIP 172.16.3.100); no CAPHV cluster yet")


def test_guard_leaves_a_cluster_without_the_provider(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    seen, step = steps()
    assert cs.shim_guard(kube, d["providers"], step)["reason"] == "no-caphv"
    assert kube.created == []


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


@pytest.mark.parametrize("label,note,held,refused", [
    ("Turtles removal holds the lock", {"run": "u1", "plan": "", "action": "capi-uninstall"}, True, True),
    ("plan deployment holds the lock", {"run": "r1", "plan": "site"}, True, False),
    ("stale uninstall note, lock free", {"run": "u1", "plan": "", "action": "capi-uninstall"}, False, False),
])
def test_cli_shim_guard_peeks_the_deploy_lock(cli, tmp_path, monkeypatch, label, note, held, refused):
    """Revue finale m4 : le geste réel de la garde relit la note du verrou du
    cluster par pread, sans jamais essayer LOCK_EX|LOCK_NB (un essai, même
    rendu aussitôt, ferait échouer le vrai détenteur)."""
    import fcntl
    import json as _json
    import os
    monkeypatch.setenv("HARVESTER_OPS_STATE_DIR", str(tmp_path / "state"))
    d = tmp_path / "state" / "deploy.d"
    d.mkdir(parents=True)
    lock = d / "h1.lock"
    lock.write_text(_json.dumps(note) + "\n")
    fd = os.open(lock, os.O_RDWR)
    if held:
        fcntl.flock(fd, fcntl.LOCK_EX)
    real, calls = fcntl.flock, []
    monkeypatch.setattr(fcntl, "flock", lambda f, op: calls.append(op) or real(f, op))
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    seen = []
    monkeypatch.setattr(cli, "kube_from", lambda a: (kube, "/x", None))
    monkeypatch.setattr(cli, "components_from", lambda p: desc(tmp_path))
    monkeypatch.setattr(cli, "step", lambda sid, st, msg="": seen.append((sid, st, msg)))
    try:
        rc = cli.main(["shim-guard", "--kubeconfig", "/x", "--components", "/b", "--cluster", "h1"])
    finally:
        os.close(fd)
    assert calls == [], label
    if refused:
        assert rc == cli.EXIT_BLOCKED and kube.created == [] and "capi-uninstall-running" in seen[-1][2]
    else:
        assert rc == 0 and len(kube.created) == 1, (label, seen)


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
                        launch=launch, clusters=lambda: list(plans), clock=clock or (lambda: 0.0),
                        busy=lambda c: None)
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


# ---------------------------------------------------------------------------
# Revue 2.11.0 : pose idempotente (I-1), suppression conditionnée (M-1)
# ---------------------------------------------------------------------------
def _race_create(kube, svc):
    """Le service apparaît entre la lecture et l'écriture (la garde l'a posé
    pendant l'installation)."""
    real = kube.create

    def create(obj, dry_run=False, field_manager=None):
        kube.put("services", "kube-system", "ingress-expose", svc)
        return real(obj, dry_run=dry_run, field_manager=field_manager)
    kube.create = create


@pytest.mark.parametrize("label,svc,raises,posed", [
    ("our service, no other manager: accepted", OURS, None, False),
    ("our label, foreign manager: refused", FOREIGN, "ingress-expose-appeared", None),
    ("native ingress-expose: refused", NATIVE, "ingress-expose-appeared", None),
])
def test_pose_shim_is_idempotent_for_our_service(label, svc, raises, posed):
    kube = FakeKube(traefik_ip="172.16.3.100")
    _race_create(kube, svc)
    if raises:
        with pytest.raises(RuntimeError, match=raises):
            cs._pose_shim(kube, "172.16.3.100")
    else:
        assert cs._pose_shim(kube, "172.16.3.100") is posed, label
    assert kube.created == []


def test_pose_shim_reports_a_real_creation():
    kube = FakeKube(traefik_ip="172.16.3.100")
    assert cs._pose_shim(kube, "172.16.3.100") is True
    assert len(kube.created) == 1


def test_install_survives_the_guard_posing_first(tmp_path):
    """Installation et garde en même temps : l'installation trouve notre
    service déjà posé (étiquette, aucun autre gestionnaire) et continue au
    lieu d'échouer en `ingress-expose-appeared`."""
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    _race_create(kube, OURS)
    seen, step = steps()
    st = cs.install(kube, d, step, sleep=lambda s: None)
    assert st["ready"] and kube.created == []
    assert ("compatibility", "done", "ingress-expose already posed by the console (VIP 172.16.3.100)") in seen


def test_guard_reports_a_service_posed_meanwhile(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube)
    clusters(kube, "apps/a")
    _race_create(kube, OURS)
    seen, step = steps()
    cs.shim_guard(kube, d["providers"], step)
    assert seen[-1][:2] == ("compatibility", "done") and "already posed" in seen[-1][2]


def test_remove_shim_deletes_the_object_it_read(monkeypatch):
    """M-1 : suppression conditionnée par l'uid lu ; un service remplacé
    entre la lecture et la suppression n'est pas supprimé."""
    kube = FakeKube(ingress_expose=OURS)
    uid = kube.get("services", "kube-system", "ingress-expose")["metadata"]["uid"]
    assert cs.remove_shim(kube, steps()[1]) is True
    assert kube.deleted_uids == [uid]

    kube = FakeKube(ingress_expose=OURS)
    real_get = kube.get

    def get(kind, ns, name, managed_fields=False):
        o = real_get(kind, ns, name, managed_fields)
        if name == "ingress-expose":
            kube.put("services", "kube-system", "ingress-expose", OURS)      # remplacé : nouvel uid
        return o
    kube.get = get
    seen, step = steps()
    assert cs.remove_shim(kube, step) is False
    assert kube.deleted == [] and "changed meanwhile" in seen[-1][2]


def test_kube_delete_with_uid_sends_preconditions(monkeypatch, tmp_path):
    import json as _json
    import kube as kmod
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        f = cmd[cmd.index("-f") + 1]
        seen["body"] = _json.loads(Path(f).read_text())
        seen["mode"] = oct(Path(f).stat().st_mode & 0o777)

        class P:
            returncode, stdout, stderr = 0, "", ""
        return P()
    monkeypatch.setattr(kmod.subprocess, "run", run)
    k = kmod.Kube(str(tmp_path / "kc"))
    k.delete("services", "kube-system", "ingress-expose", uid="u-1")
    assert seen["cmd"][3:6] == ["delete", "--raw", "/api/v1/namespaces/kube-system/services/ingress-expose"]
    assert seen["body"]["preconditions"] == {"uid": "u-1"} and seen["mode"] == "0o600"
    with pytest.raises(ValueError):
        k.delete("capiproviders.turtles-capi.cattle.io", "x", "y", uid="u")


# ---------------------------------------------------------------------------
# Revue 2.11.0 I-1 / M-3 : la garde laisse un cluster occupé
# ---------------------------------------------------------------------------
class Act:
    def __init__(self, action, cluster, status="running", dry_run=False):
        self.action, self.cluster, self.status, self.dry_run = action, cluster, status, dry_run
        self.id = "a1"


@pytest.fixture()
def actions(wapp, monkeypatch, tmp_path):
    monkeypatch.setattr(wapp, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(wapp, "_deploy_state", lambda: str(tmp_path / "state"))
    with wapp.ACTIONS_LOCK:
        before = dict(wapp.ACTIONS)
        wapp.ACTIONS.clear()
    yield wapp.ACTIONS
    with wapp.ACTIONS_LOCK:
        wapp.ACTIONS.clear()
        wapp.ACTIONS.update(before)


@pytest.mark.parametrize("label,action,cluster,status,dry,busy", [
    # revue finale I-A : CAPHV v0.10.1 lit ingress-expose pendant la création
    # (reconcileCloudProviderConfig, première machine de plan de contrôle) ;
    # création, suppression et déroulé ne retiennent donc plus la garde
    ("CAPI cluster creation", "capi-cluster-create:h1", "h1", "running", False, False),
    ("CAPI create (plan chain)", "capi-create:h1", "h1", "running", False, False),
    ("CAPI cluster deletion", "capi-cluster-delete:h1", "h1", "running", False, False),
    ("CAPI delete (plan chain)", "capi-delete:h1", "h1", "running", False, False),
    ("plan deployment", "deploy:h1", "h1", "running", False, False),
    ("CAPI install starting", "capi-install:h1", "h1", "starting", False, True),
    ("CAPI cleanup", "capi-cleanup-legacy:h1", "h1", "running", False, True),
    ("manual repair-shim", "capi-repair-shim:h1", "h1", "running", False, True),
    ("Turtles removal", "capi-uninstall:h1", "h1", "running", False, True),
    ("console shutdown", "shutdown", "h1", "running", False, True),
    ("console startup", "startup", "h1", "running", False, True),
    ("shutdown of another cluster", "shutdown", "h2", "running", False, False),
    ("gesture on another cluster", "capi-install:h2", "h2", "running", False, False),
    ("finished gesture", "capi-install:h1", "h1", "done", False, False),
    ("dry run", "capi-install:h1", "h1", "running", True, False),
    ("unrelated action", "vm-start:h1", "h1", "running", False, False),
])
def test_guard_busy_by_action(actions, wapp, label, action, cluster, status, dry, busy):
    actions["a1"] = Act(action, cluster, status, dry)
    assert bool(wapp._capi_shim_guard_busy("h1")) is busy, label


def _hold_deploy_lock(wapp, note):
    """Verrou du cluster tenu comme par la ligne de commande (autre
    ouverture du fichier, flock), `note` écrite dedans."""
    import fcntl
    import json as _json
    import os
    lock = wapp._deploy_lock_path("h1")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.ftruncate(fd, 0)
    os.pwrite(fd, (_json.dumps(note) + "\n").encode(), 0)
    return fd


@pytest.mark.parametrize("label,note,busy", [
    ("Turtles removal from the command line", {"run": "u1", "plan": "", "action": "capi-uninstall"}, True),
    ("plan deployment (creates a cluster)", {"run": "run-1", "plan": "plan-a"}, False),
    ("machine renewal", {"run": "r2", "plan": "", "action": "capi-renew"}, False),
    ("unreadable note", "not json", False),
])
def test_guard_busy_by_deploy_lock_note(actions, wapp, monkeypatch, label, note, busy):
    """Revue finale I-A : verrou du cluster tenu par un autre processus, note
    relue par pread sans prendre le verrou (m4) ; seul un retrait de la pile
    retient la garde."""
    import fcntl
    import os
    fd = _hold_deploy_lock(wapp, note)
    real, calls = fcntl.flock, []
    monkeypatch.setattr(fcntl, "flock", lambda f, op: calls.append(op) or real(f, op))
    try:
        got = wapp._capi_shim_guard_busy("h1")
        assert bool(got) is busy, (label, got)
        assert calls == []                                     # jamais LOCK_EX|LOCK_NB
        assert wapp._deploy_lock_path("h1").read_text().strip() != ""     # note du détenteur intacte
    finally:
        os.close(fd)


def test_guard_ignores_a_stale_uninstall_note(actions, wapp):
    """Note restée dans le fichier d'un retrait fini (verrou rendu) : rien."""
    import os
    fd = _hold_deploy_lock(wapp, {"run": "u1", "plan": "", "action": "capi-uninstall"})
    os.close(fd)
    assert wapp._capi_shim_guard_busy("h1") is None


def test_guard_runs_while_a_cluster_is_being_created(actions, wapp):
    """Revue finale I-A, mutation « une création en cours retient la garde » :
    création CAPI et déroulé en cours (action et verrou du cluster) ; la garde
    réelle repose quand même le service."""
    import os
    actions["a1"] = Act("capi-cluster-create:h1", "h1")
    actions["a2"] = Act("deploy:h1", "h1")
    fd = _hold_deploy_lock(wapp, {"run": "a2", "plan": "site"})
    try:
        g, launched, _ = make_guard(wapp, {"h1": {"action": "repair", "reason": "removed-by-harvester"}})
        g._busy = wapp._capi_shim_guard_busy
        assert g.tick() == [("h1", "repair")]
    finally:
        os.close(fd)


@pytest.mark.parametrize("label,lock,note,busy", [
    ("uninstall note", "deploy", {"run": "u1", "plan": "", "action": "capi-uninstall"}, True),
    ("plan note", "deploy", {"run": "run-1", "plan": "plan-a"}, False),
    ("common.sh lock file", "common", None, True),
    ("no lock file", None, None, False),
])
def test_guard_unreadable_proc_locks(actions, wapp, monkeypatch, caplog, label, lock, note, busy):
    """Revue finale m5 : /proc/locks illisible = verrou supposé tenu, pour les
    deux verrous, signalé une fois au journal."""
    import logging
    import os
    monkeypatch.setattr(wapp, "_PROC_LOCKS", "/nonexistent/proc-locks")
    monkeypatch.setattr(wapp, "_PROC_LOCKS_WARNED", [])
    if lock == "deploy":
        os.close(_hold_deploy_lock(wapp, note))                # note restée, verrou rendu
    elif lock == "common":
        wapp.LOG_DIR.mkdir(parents=True)
        (wapp.LOG_DIR / ".lock-h1").write_text("shutdown pid 1\n")
    with caplog.at_level(logging.WARNING):
        assert bool(wapp._capi_shim_guard_busy("h1")) is busy, label
        wapp._capi_shim_guard_busy("h1")
    hits = [r for r in caplog.records if "/proc/locks" in r.getMessage()]
    assert len(hits) == (1 if lock else 0), label


def test_guard_busy_by_cli_shutdown(actions, wapp):
    """Arrêt lancé en ligne de commande : verrou `.lock-<cluster>` de
    common.sh tenu (flock), relu sans le prendre."""
    import fcntl
    import os
    wapp.LOG_DIR.mkdir(parents=True)
    lock = wapp.LOG_DIR / ".lock-h1"
    lock.write_text("shutdown pid 1 since 2026-11-30 10:00:00\n")
    fd = os.open(lock, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert "shutdown" in wapp._capi_shim_guard_busy("h1")
    finally:
        os.close(fd)
    assert wapp._capi_shim_guard_busy("h1") is None          # fichier resté, verrou rendu


def test_guard_skips_a_busy_cluster(wapp):
    probed = []
    busy = {"h1": "capi-install:h1"}
    g, launched, _ = make_guard(wapp, {"h1": {"action": "repair"}, "h2": {"action": "repair"}})
    real = g._probe
    g._probe = lambda c, comp: probed.append(c) or real(c, comp)
    g._busy = lambda c: busy.get(c)
    assert g.tick() == [("h2", "repair")] and probed == ["h2"]


def test_guard_rechecks_busy_just_before_launching(wapp):
    """Un geste démarré pendant la lecture du plan : rien n'est lancé."""
    state = {"n": 0}

    def busy(c):
        state["n"] += 1
        return "deploy:h1" if state["n"] > 1 else None
    g, launched, _ = make_guard(wapp, {"h1": {"action": "repair"}})
    g._busy = busy
    assert g.tick() == [] and launched == []


def test_guard_caches_clusters_without_caphv(wapp):
    now = {"t": 0.0}
    probed = []
    plans = {"h1": {"action": None, "reason": "no-caphv"}}
    g, launched, _ = make_guard(wapp, plans, clock=lambda: now["t"])
    real = g._probe
    g._probe = lambda c, comp: probed.append(c) or real(c, comp)
    g.tick()
    g.tick()
    assert probed == ["h1"]
    now["t"] = wapp.CAPI_SHIM_GUARD_NO_CAPHV_S + 1
    g.tick()
    assert probed == ["h1", "h1"]


@pytest.mark.parametrize("plan", [
    {"action": None, "reason": "present"},
    {"action": None, "reason": "upgrade-running"},
    {"action": None, "reason": "no-vip"},
])
def test_guard_rereads_clusters_with_the_provider_every_pass(wapp, plan):
    """Seul un cluster sans fournisseur CAPHV est relu toutes les 15 min
    (décision 361 B : la pile installée suffit à rendre la garde utile)."""
    probed = []
    g, launched, _ = make_guard(wapp, {"h1": plan})
    real = g._probe
    g._probe = lambda c, comp: probed.append(c) or real(c, comp)
    g.tick()
    g.tick()
    assert probed == ["h1", "h1"]


def test_guard_cache_dropped_when_a_capi_gesture_runs(wapp):
    probed = []
    busy = {}
    g, launched, _ = make_guard(wapp, {"h1": {"action": None, "reason": "no-caphv"}})
    real = g._probe
    g._probe = lambda c, comp: probed.append(c) or real(c, comp)
    g._busy = lambda c: busy.get(c)
    g.tick()
    busy["h1"] = "capi-install:h1"              # installation de la pile : relire ensuite
    g.tick()
    busy.clear()
    g.tick()
    assert probed == ["h1", "h1"]


@pytest.mark.parametrize("value,enabled,warned", [
    (False, False, False), (True, True, False), (None, True, False),
    ("false", True, True), (0, True, True), ("no", True, True),
])
def test_guard_kill_switch_non_bool_warns(wapp, monkeypatch, caplog, value, enabled, warned):
    import logging
    wapp._CAPI_SHIM_GUARD_WARNED.clear()
    cfg = {"capi": {"auto_repair_shim": value}} if value is not None else {"capi": {}}
    monkeypatch.setattr(wapp, "load_config_ro", lambda: cfg)
    with caplog.at_level(logging.WARNING):
        assert wapp._capi_shim_guard_enabled() is enabled
        wapp._capi_shim_guard_enabled()
    hits = [r for r in caplog.records if "auto_repair_shim" in r.getMessage()]
    assert len(hits) == (1 if warned else 0)                  # une fois, pas à chaque tour
