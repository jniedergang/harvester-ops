"""2.11.2 : harvester-reports 0.7.0 dans la console (points 362, 369, 371).

- table sorte -> règles relue dans la roue 0.7.0 (nouvelles lectures de la
  0.4.0, WIN-CLOCK-UTC, DRIVER-NOT-WHQL, droits guestosinfo et pods/exec) ;
- contrôle préalable par SelfSubjectAccessReview (jamais `kubectl auth
  can-i` : faux « non » sur guestosinfo en Kubernetes 1.36, `can-i create
  pods/exec` qui vérifie un pod nommé « exec ») ;
- collecte des pilotes invités : droit pods/exec demandé par namespace de
  VMs avant la lecture, `collect_guest_drivers=True` transmis, drivers.csv.

Outil lancé en vrai processus, faux harvester-reports et faux kubectl de
test_harvester_audit_cli_2110 (le faux kubectl répond « non » à tout `auth
can-i` : s'il était encore appelé, les cas « accordé » échoueraient).

Mutations rapportées (rapport 2.11.2) : SSAR sans `subresource` -> les cas
guestosinfo et exec de test_ssar_bodies échouent ; exec vérifié sur tout le
cluster au lieu de chaque namespace -> test_exec_rights[partial] échoue ;
`collect_guest_drivers` jamais transmis -> test_run_guest_drivers[granted]
échoue ; DRIVER-NOT-WHQL retiré de CONSOLE_NEVER -> test_not_evaluable[all
granted] échoue ; VlanConfig retiré de la table -> test_not_evaluable[vlan
refused] échoue.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))

import audit_reports as ar  # noqa: E402
from test_harvester_audit_cli_2110 import env, kcfile, kubectl_calls, listener, run  # noqa: E402,F401

ALL = dict({k: True for k in ar.KINDS}, **{ar.GUEST_INFO: True, ar.GUEST_EXEC: True})
BASE = set(ar.CONSOLE_NEVER)
DRV = set(ar.DRIVER_RULES)


# ---------------------------------------------------------------------------
# Table sorte -> règles (relue dans harvester-reports 0.7.0)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,can,guest,drivers,missing", [
    ("all granted", ALL, True, True, set()),
    ("drivers not asked", ALL, True, False, DRV),
    ("guest info off", ALL, False, True, {"WIN-CLOCK-UTC", "WIN-VBS-NESTED", "WIN-TPM-NOT-PERSISTENT"}),
    ("guestosinfo refused", dict(ALL, GuestOSInfo=False), True, True,
     {"WIN-CLOCK-UTC", "WIN-VBS-NESTED", "WIN-TPM-NOT-PERSISTENT"}),
    ("exec refused", dict(ALL, GuestExec=False), True, True, DRV),
    ("exec refused, not asked", dict(ALL, GuestExec=False), True, False, DRV),
    ("migrations refused", dict(ALL, VirtualMachineInstanceMigration=False), True, True,
     {"MIGRATION-FAILURE-HISTORY"}),
    ("pvc refused", dict(ALL, PersistentVolumeClaim=False), True, True,
     {"BACKUP-COVERAGE", "LONGHORN-REDUNDANCY", "NO-STORAGE-NETWORK", "DISK-FILESYSTEM-MODE"}),
    ("storageclass refused", dict(ALL, StorageClass=False), True, True,
     {"BACKUP-COVERAGE", "LONGHORN-REDUNDANCY", "NO-STORAGE-NETWORK", "DISK-FILESYSTEM-MODE"}),
    ("backups refused", dict(ALL, VirtualMachineBackup=False), True, True,
     {"BACKUP-COVERAGE", "SNAPSHOT-ACCUMULATION"}),
    ("longhorn volumes refused", dict(ALL, LonghornVolume=False), True, True, {"LONGHORN-REDUNDANCY"}),
    ("longhorn settings refused", dict(ALL, LonghornSetting=False), True, True, {"LONGHORN-REDUNDANCY"}),
    ("vlan refused", dict(ALL, VlanConfig=False), True, True, {"NET-MTU-CONSISTENCY"}),
    ("clusternetworks refused", dict(ALL, ClusterNetwork=False), True, True, set()),
    ("launcher pods refused", dict(ALL, LauncherPod=False), True, True, {"VM-MIGRATION-TARGETS"} | DRV),
    ("settings refused", dict(ALL, Setting=False), True, True,
     {"NODE-OVERCOMMIT", "WIN-RESERVED-MEMORY", "MIGRATION-NETWORK", "UPGRADE-MIGRATION-FAILURE-POLICY",
      "CLUSTER-RESILIENCE-SETTINGS", "BACKUP-COVERAGE", "NO-STORAGE-NETWORK"}),
    ("kubevirt refused", dict(ALL, KubeVirt=False), True, True,
     {"MIGRATION-BANDWIDTH", "WIN-VBS-NESTED", "CPU-MODEL-NOT-PORTABLE", "EVICTION-STRATEGY-NONE",
      "VM-MIGRATION-TARGETS"}),
    ("nodes refused", dict(ALL, Node=False), True, True,
     {"NODE-OVERCOMMIT", "VM-MIGRATION-TARGETS", "CPU-MODEL-NOT-PORTABLE", "CLUSTER-N1-HEADROOM", "NODE-HYGIENE"}),
    ("nads refused", dict(ALL, NetworkAttachmentDefinition=False), True, True,
     {"NAD-CONTAINER-IF", "NET-MTU-CONSISTENCY"}),
    ("vmi refused", dict(ALL, VirtualMachineInstance=False), True, True,
     {"AGENT-MISSING", "NODE-OVERCOMMIT", "WIN-VBS-NESTED", "WIN-SHUTDOWN-GRACE", "VM-NOT-MIGRATABLE",
      "VM-MIGRATION-TARGETS", "CLUSTER-N1-HEADROOM", "VMI-PAUSED-OR-ERROR", "MIGRATION-FAILURE-HISTORY",
      "UPGRADE-MIGRATION-FAILURE-POLICY", "VMI-OUTDATED-LAUNCHER", "WIN-MEMORY-HOTPLUG-NO-DRIVER", "WIN-CLOCK-UTC",
      "WIN-TPM-NOT-PERSISTENT"} | DRV),
    ("vms refused", dict(ALL, VirtualMachine=False), True, True, set(ar.VM_RULES)),
])
def test_not_evaluable(label, can, guest, drivers, missing):
    assert set(ar.not_evaluable(can, guest=guest, drivers=drivers)) == missing | BASE


def test_never_evaluable_from_the_console():
    """Métriques (pas de Prometheus) et DRIVER-NOT-WHQL (signature lue
    seulement dans un CSV de pilotes) : toujours non évaluables."""
    assert set(ar.CONSOLE_NEVER) == set(ar.METRIC_RULES) | {"DRIVER-NOT-WHQL"}
    assert set(ar.not_evaluable({}, drivers=True)) == set(ar.CONSOLE_NEVER)


def test_new_codes_and_step():
    assert {"guest_drivers_failed", "exec_forbidden"} <= set(ar.LIBRARY_CODES)
    assert "drivers" in ar.STEPS


# ---------------------------------------------------------------------------
# SelfSubjectAccessReview
# ---------------------------------------------------------------------------
def ssar_log(env):
    p = Path(env["FAKE_KUBECTL_LOG"] + ".ssar")
    return [json.loads(x)["spec"]["resourceAttributes"] for x in p.read_text().splitlines()] if p.exists() else []


def test_check_uses_ssar_never_can_i(env, tmp_path, listener):
    """Le faux kubectl répond « non » à `auth can-i` : tout est accordé ici
    parce que seules des SelfSubjectAccessReview sont envoyées."""
    rc, out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener), "--json")
    assert rc == 0, err
    row = json.loads(out)["clusters"][0]
    assert all(row["can_list"].values()) and row["warnings"] == []
    assert set(row["can_list"]) == set(ar.KINDS) | {ar.GUEST_INFO}
    assert set(row["not_evaluable"]) == BASE | DRV
    assert not any(c["argv"][2:4] == ["auth", "can-i"] for c in kubectl_calls(env))
    creates = [c["argv"] for c in kubectl_calls(env) if c["argv"][2:3] == ["create"]]
    assert creates and all(a[2:] == ["create", "--validate=false", "-f", "-", "-o", "json"] for a in creates)


@pytest.mark.parametrize("label,expect", [
    ("list of a core kind", {"group": "", "resource": "nodes", "verb": "list"}),
    ("list of a group kind", {"group": "kubevirt.io", "resource": "virtualmachineinstancemigrations",
                              "verb": "list"}),
    ("list of pods (launcher)", {"group": "", "resource": "pods", "verb": "list"}),
    ("list of longhorn settings", {"group": "longhorn.io", "resource": "settings", "verb": "list"}),
    ("guestosinfo", {"group": "subresources.kubevirt.io", "resource": "virtualmachineinstances",
                     "subresource": "guestosinfo", "verb": "get"}),
    ("exec create", {"group": "", "resource": "pods", "subresource": "exec", "namespace": "win", "verb": "create"}),
    ("exec get", {"group": "", "resource": "pods", "subresource": "exec", "namespace": "win", "verb": "get"}),
])
def test_ssar_bodies(env, tmp_path, listener, label, expect):
    kc = kcfile(tmp_path, "a", listener)
    with open(kc) as f:
        d = json.load(f)
    d["vm_namespaces"] = ["win"]
    Path(kc).write_text(json.dumps(d))
    rc, _out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", kc, "--json", "--guest-drivers")
    assert rc == 0, err
    assert expect in ssar_log(env)


def test_guestosinfo_refused_and_no_guest(env, tmp_path, listener):
    kc = kcfile(tmp_path, "a", listener, can_i={"virtualmachineinstances.subresources.kubevirt.io/guestosinfo": "no"})
    rc, out, _ = run(env, "check", "--cluster", "h1", "--kubeconfig", kc, "--json")
    row = json.loads(out)["clusters"][0]
    assert row["can_list"][ar.GUEST_INFO] is False and "partial_rights" in row["warnings"]
    assert "WIN-CLOCK-UTC" in row["not_evaluable"]
    rc, out, _ = run(env, "check", "--cluster", "h1", "--kubeconfig", kc, "--json", "--no-guest")
    row = json.loads(out)["clusters"][0]
    assert ar.GUEST_INFO not in row["can_list"] and row["warnings"] == []


MANY = [f"ns{i:02d}" for i in range(52)]       # deux de plus que EXEC_NAMESPACES_MAX (50)
WARNING = {"yes": None, "no": "exec_forbidden", "partial": "exec_partial", "unknown": "exec_unknown"}


@pytest.mark.parametrize("label,namespaces,can,state,missing,unchecked", [
    ("granted everywhere", ["a", "b"], {}, "yes", [], 0),
    ("partial", ["a", "b"], {"pods/exec@b": "no"}, "partial", ["b"], 0),
    ("only get missing", ["a"], {"pods/exec@a:get": "no"}, "no", ["a"], 0),
    ("only create missing", ["a"], {"pods/exec@a:create": "no"}, "no", ["a"], 0),
    ("refused", ["a", "b"], {"pods/exec": "no"}, "no", ["a", "b"], 0),
    ("no VM namespace", [], {}, "yes", [], 0),
    ("namespaces unreadable", None, {}, "unknown", [], 0),
    ("review fails", ["a"], {"pods/exec": "error"}, "no", ["a"], 0),
    # revue 2.11.2 M-7 : au-delà de 50 namespaces, jamais « accordé » ni
    # « refusé partout » sur la foi des 50 premiers
    ("52 namespaces, the first 50 granted", MANY, {}, "partial", [], 2),
    ("52 namespaces, the first 50 refused", MANY, {"pods/exec": "no"}, "partial", MANY[:50], 2),
    ("50 namespaces exactly, granted", MANY[:50], {}, "yes", [], 0),
])
def test_exec_rights(env, tmp_path, listener, label, namespaces, can, state, missing, unchecked):
    kc = kcfile(tmp_path, "a", listener, can_i=can)
    d = json.loads(Path(kc).read_text())
    d["vm_namespaces"] = namespaces
    Path(kc).write_text(json.dumps(d))
    rc, out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", kc, "--json", "--guest-drivers")
    assert rc == 0, err
    row = json.loads(out)["clusters"][0]
    assert row["exec"]["state"] == state and row["exec"]["missing"] == missing
    assert row["exec"]["unchecked"] == unchecked
    assert row["can_list"][ar.GUEST_EXEC] is (state == "yes")
    exec_warnings = [w for w in row["warnings"] if w.startswith("exec_")]
    assert exec_warnings == ([WARNING[state]] if WARNING[state] else []), (label, row["warnings"])
    assert (set(ar.DRIVER_RULES) <= set(row["not_evaluable"])) is (state != "yes")


# ---------------------------------------------------------------------------
# Lancement avec collecte des pilotes invités
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,can,collect,error", [
    ("granted", {}, True, None),
    ("partial", {"pods/exec@b": "no"}, True, None),
    ("refused everywhere", {"pods/exec": "no"}, False, "exec_forbidden"),
])
def test_run_guest_drivers(env, tmp_path, listener, label, can, collect, error):
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", listener, can_i=can, log=str(log))
    d = json.loads(Path(kc).read_text())
    d["vm_namespaces"] = ["a", "b"]
    Path(kc).write_text(json.dumps(d))
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kc, "--guest-drivers", "--out",
                       str(tmp_path / "out"))
    seen = json.loads(log.read_text().splitlines()[-1])
    assert seen["collect_guest_drivers"] is collect
    codes = [e["code"] for e in json.loads(out)["summary"]["clusters"][0]["errors"]]
    assert codes == ([error] if error else [])
    assert rc == (3 if error else 0), err
    rid = json.loads(out)["report_id"]
    meta = json.loads((Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports" / rid / "meta.json").read_text())
    assert meta["guest_drivers"] is True and "drivers.csv" in meta["files"]
    assert (tmp_path / "out" / "drivers.csv").read_text().startswith("cluster,namespace,vm,driver_name")
    if collect:
        assert "STEP_EVENT|audit:h1|running|drivers: guest drivers: 1/1" in err


def test_run_without_drivers_never_execs(env, tmp_path, listener):
    log = tmp_path / "lib.log"
    rc, _out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener, log=str(log)))
    assert rc == 0, err
    assert json.loads(log.read_text().splitlines()[-1])["collect_guest_drivers"] is False
    assert not [c for c in kubectl_calls(env) if "exec" in c["argv"]]
    assert not any((a.get("subresource") == "exec") for a in ssar_log(env))


def test_guest_drivers_refused_with_bundle(env, tmp_path):
    bundle = tmp_path / "b.json"
    bundle.write_text("{}")
    rc, _out, err = run(env, "run", "--bundle", str(bundle), "--cluster-name", "x", "--guest-drivers")
    assert rc == 2 and "--guest-drivers needs a live cluster" in err


# ---------------------------------------------------------------------------
# Contrat avec la VRAIE roue épinglée (0.7.0 ; sauté sans elle)
# ---------------------------------------------------------------------------
@pytest.fixture()
def real_lib(monkeypatch):
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "fake_harvester_reports" not in p])
    lib = ar._lib()
    if lib is None or "fake_harvester_reports" in (getattr(lib, "__file__", "") or ""):
        pytest.skip("pinned harvester-reports wheel not in web/vendor (make vendor-reports)")
    yield lib
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        sys.modules.pop(m, None)


@pytest.mark.real_library
def test_contract_070_tables(real_lib):
    from harvester_reports import errors
    from harvester_reports.api import rules_catalog
    from harvester_reports.sources import live
    assert real_lib.__version__ == ar.HARVESTER_REPORTS_VERSION == "0.7.0"
    ids = {r["id"] for r in rules_catalog()}
    assert len(ids) == 53
    assert ids == set(ar.VM_RULES) | set(ar.CLUSTER_RULES) | set(ar.METRIC_RULES)
    assert all(set(rules) <= ids for rules in ar.KIND_RULES.values())
    assert set(ar.KINDS) == set(live.RESOURCES) and ar.KINDS == live.RESOURCES
    # sortes facultatives (Longhorn absent) : gérées par la bibliothèque
    # seule, la console n'en garde pas de copie (revue 2.11.2 M-6)
    assert set(live.OPTIONAL) <= set(ar.KINDS)
    assert live.SELECTORS == {"LauncherPod": "kubevirt.io=virt-launcher"}
    assert set(errors.ERROR_CODES) == set(ar.LIBRARY_CODES)
    # toute règle d'une sorte refusée, ou une VM seule : tout non évaluable
    every = dict({k: False for k in ar.KINDS}, **{ar.GUEST_INFO: False, ar.GUEST_EXEC: False})
    assert set(ar.not_evaluable(every, drivers=True)) == ids


@pytest.mark.real_library
def test_contract_070_guest_drivers_and_csv(real_lib, tmp_path):
    import inspect
    params = inspect.signature(real_lib.audit).parameters
    assert "collect_guest_drivers" in params and params["collect_guest_drivers"].default is False
    with pytest.raises(real_lib.ConfigError):
        real_lib.audit(bundle=str(tmp_path), cluster_name="x", collect_guest_drivers=True)
    doc = json.loads((ROOT / "tests" / "fixtures" / "reports" / "alpha.to_dict.json").read_text())
    files = ar.render(ar.combine([doc["clusters"][0]]))
    assert files["drivers.csv"].splitlines()[0] == ("cluster,namespace,vm,driver_name,driver_version,driver_date,"
                                                    "vendor_id,device_id,source,signature")


@pytest.mark.real_library
def test_contract_070_drivers_step_relayed(real_lib, tmp_path, monkeypatch):
    """L'étape « drivers » de la 0.7.0 passe le filtre de l'adaptateur."""
    from harvester_reports.sources import live
    seen = []
    kc = tmp_path / "kc"
    kc.write_text("apiVersion: v1\n")

    def fake_load_live(kubeconfig, context, guest=True, timeout=60, collect_drivers=False, progress=None, **kw):
        assert collect_drivers is True
        progress(1, 2)
        return live.Snapshot(source="live", collected_at="2026-12-03T00:00:00Z")
    monkeypatch.setattr(live, "load_live", fake_load_live)
    d = ar.audit_cluster("x", kubeconfig=str(kc), guest_drivers=True, progress=lambda s, m: seen.append((s, m)))
    assert ("drivers", "guest drivers: 1/2") in seen
    assert d["name"] == "x"


def test_pin_is_070_never_050():
    """Point 362 : 0.7.0 (le mode live de la 0.5.0 plante sur un invité
    Windows qui donne un fuseau : jamais embarquée)."""
    env_file = (ROOT / "scripts" / "embedded-providers.env").read_text()
    assert "HARVESTER_REPORTS_VERSION=0.7.0" in env_file
    assert ("HARVESTER_REPORTS_SHA256=7ee2adb54deb8d4b3ec0ededff53305dcce0869748e1ea12979f13211e1581f8"
            in env_file)
    req = (ROOT / "web" / "requirements-embedded.txt").read_text()
    assert "harvester-reports==0.7.0 --hash=sha256:7ee2adb54deb8d4b3ec0ededff53305dcce0869748e1ea12979f13211e1581f8" in req
    assert ar.HARVESTER_REPORTS_VERSION == "0.7.0"
    assert "0.5.0" not in (ar.HARVESTER_REPORTS_VERSION, )


# ---------------------------------------------------------------------------
# Revue 2.11.2 M-8 : pilotes invités refusés en repli 0.1.0
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("drivers", [True, False], ids=["drivers asked", "drivers not asked"])
def test_guest_drivers_refused_in_the_010_fallback(env, tmp_path, listener, drivers):
    pyz = tmp_path / "harvester-reports.pyz"
    pyz.write_text("import sys\nprint('harvester-reports 0.1.0')\nsys.exit(0 if '--version' in sys.argv else 9)\n")
    fallback = dict(env, PYTHONPATH="", HARVESTER_REPORTS_PYZ=str(pyz),
                    HARVESTER_OPS_REPORTS_WHEEL=str(tmp_path / "no-such.whl"))
    kc = kcfile(tmp_path, "a", listener)
    rc, out, err = run(fallback, "run", "--cluster", "h1", "--kubeconfig", kc, "--out", str(tmp_path / "out"),
                       *(["--guest-drivers"] if drivers else []))
    refused = "guest drivers need harvester-reports 0.7.0: the 0.1.0 fallback in use cannot collect them"
    if drivers:
        assert rc == 1 and f"STEP_EVENT|audit|error|{refused}" in err, err
        assert not kubectl_calls(env), "refused before any read of the cluster"
    else:
        assert refused not in err
