"""2.11.3 : harvester-reports 0.8.0 dans la console (points 372, 373).

- épingle 0.8.0 aux quatre endroits (fichier d'épingles, requirements,
  constantes de l'adaptateur) ;
- table sorte -> règles relue dans la roue 0.8.0 : 23 règles d'hôtes, deux
  lectures nouvelles (nodes.longhorn.io, vlanstatuses.network.harvesterhci.io)
  demandées par SelfSubjectAccessReview, l'écart noyau/OS passé de
  NODE-HYGIENE à HOST-VERSION-SKEW ; les règles d'hôtes qui lisent les
  fichiers d'un paquet de support ou les métriques node-exporter ne sont
  jamais évaluables depuis la console (audit en direct seul, sans Prometheus) ;
- codes d'erreur host_files_* gardés (pas ramenés à read_failed) et
  traduits ; hosts.csv rangé et téléchargeable ;
- ligne de commande (point 373 B) : `--bundle` avec un `--cluster` en
  direct = état du cluster par l'API + fichiers d'hôtes du paquet ; la
  console, elle, n'audite qu'en direct.

Outil lancé en vrai processus avec le faux harvester-reports et le faux
kubectl de test_harvester_audit_cli_2110.

Mutations rapportées (rapport 2.11.3) : VlanStatus retiré de KINDS ->
test_ssar_asks_the_new_kinds[vlanstatuses] et test_contract_080_tables
échouent ; LONGHORN-DISK-PRESSURE retiré de KIND_RULES["LonghornNode"] ->
test_not_evaluable_hosts[longhorn nodes refused] échoue ; HOST-NTP retiré de
HOST_OFFLINE_RULES -> test_not_evaluable_hosts[all granted] et
test_contract_080_tables échouent ; `bundle` non transmis en mode combiné
-> test_combined_run[console kubeconfig] et [own kubeconfig] échouent ;
contrôle « un seul --cluster » retiré -> test_combined_usage[two clusters]
échoue ; hosts.csv absent de render() -> test_contract_080_hosts_csv et
test_contract_080_older_reports_still_render échouent ; codes host_files_*
retirés de LIBRARY_CODES -> test_host_files_codes_kept et
test_audit_cluster_passes_both échouent ; existence du paquet non vérifiée
-> test_combined_missing_bundle_refused_before_reading échoue ; mode
combiné non refusé en repli 0.1.0 -> test_combined_refused_in_the_010_fallback
échoue ; source `live+bundle` non posée dans meta -> test_combined_run
échoue ; adaptateur qui ne transmet que le kubeconfig ->
test_audit_cluster_passes_both échoue ; HOST_LOAD_RULES retirées de la
sorte VMI -> test_not_evaluable_hosts[vmi refused] échoue.
Revue 2.11.3 : HOST-CPU-OVERCOMMIT retiré de Setting ->
test_not_evaluable_hosts[settings refused] échoue ; LONGHORN-DISK-PRESSURE
retiré de LonghornSetting -> [longhorn settings refused] échoue ; contrôle de
lisibilité du paquet retiré -> test_combined_missing_bundle_refused_before_reading
[unreadable] échoue ; paquet masqué `<kubeconfig>` ->
test_bundle_path_masked_as_bundle échoue.
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))

import audit_reports as ar  # noqa: E402
from test_harvester_audit_cli_2110 import env, kcfile, kubectl_calls, listener, run  # noqa: E402,F401

PIN_VERSION = "0.8.0"
PIN_SHA = "3350352c33be1c2cadf1dd00920c80eb2b376d08a4fe08a2e4d7b4fc0ae88f13"
FIX = ROOT / "tests" / "fixtures" / "reports"
ALL = dict({k: True for k in ar.KINDS}, **{ar.GUEST_INFO: True, ar.GUEST_EXEC: True})
BASE = set(ar.CONSOLE_NEVER)
LIVE_HOST = {"HOST-CPU-OVERCOMMIT", "HOST-MEM-OVERCOMMIT", "HOST-RESERVED-LOW", "LONGHORN-DISK-PRESSURE",
             "HOST-CPU-MISMATCH", "HOST-VERSION-SKEW"}
OFFLINE_HOST = {"HOST-NUMA-FIT", "HOST-ISCSI-INITIATOR-DUP", "HOST-ISCSI-PATHS", "HOST-MULTIPATH-PROFILE",
                "HOST-VENDOR-RULES-MISSING", "HOST-DISK-ERRORS", "HOST-DISK-SCHEDULER", "HOST-CLOCKSOURCE",
                "HOST-THP-HUGEPAGES", "HOST-KERNEL-ERRORS", "HOST-POWER-PROFILE", "HOST-SWAP", "HOST-NTP",
                "HOST-MTU", "HOST-LINK", "HOST-BOND-DEGRADED", "HOST-NIC-ERRORS"}


# ---------------------------------------------------------------------------
# Épingle (point 372)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("where,needle", [
    ("scripts/embedded-providers.env", f"HARVESTER_REPORTS_VERSION={PIN_VERSION}\n"),
    ("scripts/embedded-providers.env", f"HARVESTER_REPORTS_SHA256={PIN_SHA}\n"),
    ("web/requirements-embedded.txt", f"harvester-reports=={PIN_VERSION} --hash=sha256:{PIN_SHA}\n"),
    ("bin/lib/audit_reports.py", f'HARVESTER_REPORTS_VERSION = "{PIN_VERSION}"\n'),
    ("bin/lib/audit_reports.py", f'HARVESTER_REPORTS_SHA256 = "{PIN_SHA}"\n'),
])
def test_pin_is_080(where, needle):
    assert needle in (ROOT / where).read_text()


# ---------------------------------------------------------------------------
# Table sorte -> règles (relue dans harvester-reports 0.8.0)
# ---------------------------------------------------------------------------
def test_host_rules_split():
    """23 règles d'hôtes : 6 lisibles par l'API, 17 qui exigent les fichiers
    d'un paquet de support ou node-exporter (jamais d'ici)."""
    assert set(ar.HOST_LIVE_RULES) == LIVE_HOST
    assert set(ar.HOST_OFFLINE_RULES) == OFFLINE_HOST
    assert len(set(ar.HOST_LIVE_RULES) | set(ar.HOST_OFFLINE_RULES)) == 23
    assert OFFLINE_HOST <= set(ar.CONSOLE_NEVER) and not (LIVE_HOST & set(ar.CONSOLE_NEVER))


@pytest.mark.parametrize("label,can,missing", [
    ("all granted", ALL, set()),
    ("longhorn nodes refused", dict(ALL, LonghornNode=False), {"LONGHORN-DISK-PRESSURE"}),
    ("vlan status refused", dict(ALL, VlanStatus=False), set()),
    ("nodes refused", dict(ALL, Node=False),
     {"NODE-OVERCOMMIT", "VM-MIGRATION-TARGETS", "CPU-MODEL-NOT-PORTABLE", "CLUSTER-N1-HEADROOM", "NODE-HYGIENE"}
     | LIVE_HOST),
    ("vmi refused", dict(ALL, VirtualMachineInstance=False),
     {"AGENT-MISSING", "NODE-OVERCOMMIT", "WIN-VBS-NESTED", "WIN-SHUTDOWN-GRACE", "VM-NOT-MIGRATABLE",
      "VM-MIGRATION-TARGETS", "CLUSTER-N1-HEADROOM", "VMI-PAUSED-OR-ERROR", "MIGRATION-FAILURE-HISTORY",
      "UPGRADE-MIGRATION-FAILURE-POLICY", "VMI-OUTDATED-LAUNCHER", "WIN-MEMORY-HOTPLUG-NO-DRIVER", "WIN-CLOCK-UTC",
      "WIN-TPM-NOT-PERSISTENT", "DRIVER-MIX", "DRIVER-OUTDATED", "HOST-CPU-OVERCOMMIT", "HOST-MEM-OVERCOMMIT"}),
    ("vms refused", dict(ALL, VirtualMachine=False),
     set(ar.VM_RULES) | {"HOST-CPU-OVERCOMMIT", "HOST-MEM-OVERCOMMIT", "HOST-CPU-MISMATCH"}),
    ("kubevirt refused", dict(ALL, KubeVirt=False),
     {"MIGRATION-BANDWIDTH", "WIN-VBS-NESTED", "CPU-MODEL-NOT-PORTABLE", "EVICTION-STRATEGY-NONE",
      "VM-MIGRATION-TARGETS", "HOST-CPU-MISMATCH"}),
    ("vlan config refused", dict(ALL, VlanConfig=False), {"NET-MTU-CONSISTENCY"}),
    # revue 2.11.3 m-2 : le seuil vient du réglage quand il est lisible, sinon
    # de la valeur par défaut ; un repli silencieux compte comme non évaluable
    ("settings refused", dict(ALL, Setting=False),
     {"NODE-OVERCOMMIT", "WIN-RESERVED-MEMORY", "MIGRATION-NETWORK", "UPGRADE-MIGRATION-FAILURE-POLICY",
      "CLUSTER-RESILIENCE-SETTINGS", "BACKUP-COVERAGE", "NO-STORAGE-NETWORK", "HOST-CPU-OVERCOMMIT"}),
    ("longhorn settings refused", dict(ALL, LonghornSetting=False), {"LONGHORN-REDUNDANCY", "LONGHORN-DISK-PRESSURE"}),
])
def test_not_evaluable_hosts(label, can, missing):
    assert set(ar.not_evaluable(can, guest=True, drivers=True)) == missing | BASE


def test_node_hygiene_no_longer_carries_versions():
    """0.8.0 : l'écart noyau/OS est HOST-VERSION-SKEW (une constatation par
    hôte) ; NODE-HYGIENE garde cordon, maintenance et gestionnaire de CPU."""
    assert "HOST-VERSION-SKEW" in ar.KIND_RULES["Node"] and "NODE-HYGIENE" in ar.KIND_RULES["Node"]
    assert "HOST-VERSION-SKEW" not in ar.VM_RULES


@pytest.mark.parametrize("label,expect", [
    ("longhorn nodes", {"group": "longhorn.io", "resource": "nodes", "verb": "list"}),
    ("vlanstatuses", {"group": "network.harvesterhci.io", "resource": "vlanstatuses", "verb": "list"}),
])
def test_ssar_asks_the_new_kinds(env, tmp_path, listener, label, expect):
    rc, out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener), "--json")
    assert rc == 0, err
    log = Path(env["FAKE_KUBECTL_LOG"] + ".ssar")
    asked = [json.loads(x)["spec"]["resourceAttributes"] for x in log.read_text().splitlines()]
    assert expect in asked
    row = json.loads(out)["clusters"][0]
    assert {"LonghornNode", "VlanStatus"} <= set(row["can_list"])


def test_check_refused_longhorn_nodes_reports_partial_rights(env, tmp_path, listener):
    kc = kcfile(tmp_path, "a", listener, can_i={"nodes.longhorn.io": "no"})
    rc, out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", kc, "--json")
    assert rc == 0, err
    row = json.loads(out)["clusters"][0]
    assert row["can_list"]["LonghornNode"] is False and "partial_rights" in row["warnings"]
    assert "LONGHORN-DISK-PRESSURE" in row["not_evaluable"]


# ---------------------------------------------------------------------------
# Codes d'erreur des fichiers d'hôtes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("code", ["host_files_unreadable", "host_files_unsafe", "host_files_too_large",
                                  "host_files_no_match"])
def test_host_files_codes_kept(code):
    assert code in ar.LIBRARY_CODES
    assert ar._clean_error({"code": code, "message": "m", "kind": "HostFiles"})["code"] == code


def test_hosts_csv_is_a_stored_file():
    import reports_store as rs
    assert "hosts.csv" in rs.FILES
    js = (ROOT / "web" / "static" / "js" / "reports.js").read_text()
    assert re.search(r"const OPTIONAL_FILES = \[[^\]]*'hosts\.csv'", js)
    i18n = (ROOT / "web" / "static" / "js" / "i18n.js").read_text()
    assert i18n.count('"reports.dl.hosts"') == 5 and i18n.count('"reports.t.dl.hosts"') == 5
    app = (ROOT / "web" / "app.py").read_text()
    assert '"hosts.csv": "text/csv; charset=utf-8"' in app


# ---------------------------------------------------------------------------
# Ligne de commande : --bundle avec un cluster en direct (point 373 B)
# ---------------------------------------------------------------------------
@pytest.fixture()
def bundle(tmp_path):
    b = tmp_path / "supportbundle"
    b.mkdir()
    return b


@pytest.mark.parametrize("label,own_kc", [("own kubeconfig", True), ("console kubeconfig", False)])
def test_combined_run(env, tmp_path, listener, bundle, label, own_kc):
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", listener, log=str(log))
    if not own_kc:
        Path(env["HARVESTER_OPS_CONFIG"]).write_text(f"clusters:\n  - name: h1\n    kubeconfig: {kc}\n")
    args = ["run", "--cluster", "h1", *(["--kubeconfig", kc] if own_kc else []), "--bundle", str(bundle)]
    rc, out, err = run(env, *args)
    assert rc == 0, err
    seen = json.loads(log.read_text().splitlines()[-1])
    assert seen["kubeconfig"] == kc and seen["bundle"] == str(bundle) and seen["cluster_name"] == "h1"
    s = json.loads(out)["summary"]
    assert s["clusters"][0]["source"] == "live" and s["clusters"][0]["name"] == "h1"
    meta = json.loads((Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports" / json.loads(out)["report_id"]
                       / "meta.json").read_text())
    assert meta["source"] == "live+bundle" and meta["clusters"] == ["h1"]
    assert str(bundle) not in json.dumps(meta)


def test_combined_run_with_guest_drivers(env, tmp_path, listener, bundle):
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", listener, log=str(log))
    rc, _out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kc, "--bundle", str(bundle),
                        "--guest-drivers")
    assert rc == 0, err
    seen = json.loads(log.read_text().splitlines()[-1])
    assert seen["collect_guest_drivers"] is True and seen["bundle"] == str(bundle)


def test_combined_run_unreachable_cluster_never_reads_the_bundle(env, tmp_path, bundle):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", f"https://127.0.0.1:{port}", log=str(log))
    rc, out, _err = run(env, "run", "--cluster", "h1", "--kubeconfig", kc, "--bundle", str(bundle))
    assert rc == 1
    assert json.loads(out)["summary"]["clusters"][0]["errors"][0]["code"] == "cluster_unreachable"
    assert not log.exists()


@pytest.mark.parametrize("label,extra,needle", [
    ("two clusters", ["--cluster", "h1", "--cluster", "h2"], "--bundle with a live cluster takes one --cluster"),
    ("cluster name too", ["--cluster", "h1", "--cluster-name", "x"],
     "--cluster-name is for a bundle alone: with --cluster the cluster keeps its name"),
    ("failed", ["--cluster", "h1", "--failed", "h1=kubeconfig_unavailable"], "--failed cannot be used with --bundle"),
    ("bundle alone without name", [], "--bundle needs --cluster-name, or one --cluster to add the host files"),
    ("bundle alone with drivers", ["--cluster-name", "x", "--guest-drivers"], "--guest-drivers needs a live cluster"),
])
def test_combined_usage(env, tmp_path, bundle, label, extra, needle):
    rc, out, err = run(env, "run", "--bundle", str(bundle), *extra)
    assert rc == 2 and needle in err, (rc, err)
    assert out == "" and not kubectl_calls(env)


@pytest.mark.parametrize("label", ["missing", "unreadable"])
def test_combined_missing_bundle_refused_before_reading(env, tmp_path, listener, label):
    """Revue 2.11.3 (important) : lancé en root, l'outil passe sur le compte
    de la console ; un paquet qu'il ne peut pas lire est refusé comme un
    paquet absent, avant toute lecture et sans répéter le chemin."""
    import os
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", listener, log=str(log))
    target = tmp_path / "no-such-bundle.zip"
    if label == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root reads everything")
        target.write_bytes(b"PK")
        target.chmod(0)
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kc, "--bundle", str(target))
    assert rc == 2 and "--bundle: not found or not readable by the console account" in err, err
    assert str(target) not in err and not log.exists() and not kubectl_calls(env)


def test_run_without_kubectl_says_kubectl_missing(env, tmp_path, listener, bundle):
    """Vu en réel sur le poste client (2.11.3) : sans kubectl dans le PATH
    (`sudo -u` de SUSE n'a pas /usr/local/bin), le cluster était déclaré
    injoignable ; il est maintenant `kubectl_missing`, sans rien lire."""
    log = tmp_path / "lib.log"
    kc = kcfile(tmp_path, "a", listener, log=str(log))
    empty = tmp_path / "nobin"
    empty.mkdir()
    rc, out, _err = run(dict(env, PATH=str(empty)), "run", "--cluster", "h1", "--kubeconfig", kc,
                        "--bundle", str(bundle))
    assert rc == 1
    e = json.loads(out)["summary"]["clusters"][0]["errors"][0]
    assert e["code"] == "kubectl_missing" and "kubectl" in e["message"] and not log.exists()
    assert json.loads(out)["summary"]["clusters"][0]["state"] == "error"


def test_usage_lists_hosts_csv():
    """Revue 2.11.3 m-4 : l'aide de `export` cite hosts.csv, comme les choix."""
    doc = (ROOT / "bin" / "harvester-audit.py").read_text().split('"""')[1]
    line = next(x for x in doc.splitlines() if "harvester-audit export" in x)
    assert "hosts.csv" in line and "drivers.csv" in line


def test_bundle_path_masked_as_bundle(tmp_path, monkeypatch):
    """Revue 2.11.3 m-8 : le chemin du paquet est masqué `<bundle>`, celui du
    kubeconfig `<kubeconfig>`."""
    bundle = tmp_path / "sb.zip"
    bundle.write_bytes(b"PK")
    kc = tmp_path / "kc"
    kc.write_text("x")

    class Res:
        def to_dict(self):
            return {"clusters": [{"name": "x", "source": "live", "vms": [], "errors": [
                {"code": "host_files_unreadable", "message": f"cannot open {bundle} with {kc}",
                 "target": str(bundle)}]}]}

    class Lib:
        ConfigError = type("ConfigError", (Exception,), {})
        HarvesterReportsError = type("HarvesterReportsError", (Exception,), {})

        @staticmethod
        def audit(**kw):
            return Res()
    monkeypatch.setattr(ar, "_lib", lambda: Lib)
    d = ar.audit_cluster("x", kubeconfig=str(kc), bundle=str(bundle))
    assert d["errors"][0]["message"] == "cannot open <bundle> with <kubeconfig>"
    assert d["errors"][0]["target"] == "<bundle>"


def test_combined_refused_in_the_010_fallback(env, tmp_path, listener, bundle):
    pyz = tmp_path / "harvester-reports.pyz"
    pyz.write_text("import sys\nprint('harvester-reports 0.1.0')\nsys.exit(0 if '--version' in sys.argv else 9)\n")
    fallback = dict(env, PYTHONPATH="", HARVESTER_REPORTS_PYZ=str(pyz),
                    HARVESTER_OPS_REPORTS_WHEEL=str(tmp_path / "no-such.whl"))
    kc = kcfile(tmp_path, "a", listener)
    rc, _out, err = run(fallback, "run", "--cluster", "h1", "--kubeconfig", kc, "--bundle", str(bundle),
                        "--out", str(tmp_path / "out"))
    refused = (f"host files of a support bundle need harvester-reports {PIN_VERSION}: the 0.1.0 fallback in use "
               f"reads a bundle alone; run the audit without --bundle")
    assert rc == 1 and f"STEP_EVENT|audit|error|{refused}" in err, err


def test_audit_cluster_passes_both(tmp_path, monkeypatch):
    """L'adaptateur transmet kubeconfig ET bundle ; la source reste `live`."""
    seen = {}

    class Res:
        def to_dict(self):
            return {"clusters": [{"name": "x", "source": "live", "vms": [], "errors": [
                {"code": "host_files_no_match", "message": "m", "kind": "HostFiles"}]}]}

    class Lib:
        ConfigError = type("ConfigError", (Exception,), {})
        HarvesterReportsError = type("HarvesterReportsError", (Exception,), {})

        @staticmethod
        def audit(**kw):
            seen.update(kw)
            return Res()
    monkeypatch.setattr(ar, "_lib", lambda: Lib)
    kc = tmp_path / "kc"
    kc.write_text("x")
    d = ar.audit_cluster("x", kubeconfig=str(kc), bundle=str(tmp_path))
    assert seen["kubeconfig"] == str(kc) and seen["bundle"] == str(tmp_path)
    assert d["errors"][0]["code"] == "host_files_no_match"


# ---------------------------------------------------------------------------
# La console n'audite qu'en direct (point 373 B)
# ---------------------------------------------------------------------------
def test_console_never_passes_a_bundle():
    """Section Rapports de app.py (de l'import du magasin à la section
    suivante) : aucune commande d'audit n'y porte `--bundle`."""
    app = (ROOT / "web" / "app.py").read_text()
    start = app.index("import reports_store as _rstore")
    block = app[start:app.index("\n# ------", start)]
    assert "def _audit_cmd" in block and "harvester-audit" in block
    assert "bundle" not in block.lower()


# ---------------------------------------------------------------------------
# Contrat avec la VRAIE roue épinglée (0.8.0 ; sauté sans elle)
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
def test_contract_080_tables(real_lib):
    from harvester_reports import errors
    from harvester_reports.api import rules_catalog
    from harvester_reports.rules.host_rules import HOST_RULES
    from harvester_reports.sources import live
    assert real_lib.__version__ == ar.HARVESTER_REPORTS_VERSION == PIN_VERSION
    cat = rules_catalog()
    ids = {r["id"] for r in cat}
    assert len(ids) == 76
    assert {r.id for r in HOST_RULES} == set(ar.HOST_LIVE_RULES) | set(ar.HOST_OFFLINE_RULES)
    assert ids == (set(ar.VM_RULES) | set(ar.CLUSTER_RULES) | set(ar.METRIC_RULES) | set(ar.HOST_LIVE_RULES)
                   | set(ar.HOST_OFFLINE_RULES))
    assert all(set(rules) <= ids for rules in ar.KIND_RULES.values())
    assert ar.KINDS == live.RESOURCES and set(live.OPTIONAL) <= set(ar.KINDS)
    assert live.SELECTORS == {"LauncherPod": "kubevirt.io=virt-launcher"}
    assert set(errors.ERROR_CODES) == set(ar.LIBRARY_CODES)
    every = dict({k: False for k in ar.KINDS}, **{ar.GUEST_INFO: False, ar.GUEST_EXEC: False})
    assert set(ar.not_evaluable(every, drivers=True)) == ids


@pytest.mark.real_library
def test_contract_080_offline_host_rules_are_na_live_only(real_lib):
    """Lus en direct sans paquet ni Prometheus (fixture alpha relue), les 17
    règles d'hôtes hors ligne sont non évaluables : la console a raison de
    les compter d'avance."""
    from harvester_reports.config import merge_config
    from harvester_reports.model import HostRecord
    from harvester_reports.rules.base import run_rules
    from harvester_reports.hosts import source_status
    doc = json.loads((FIX / "hostlab.to_dict.json").read_text())
    res = real_lib.AuditResult.from_dict(doc)
    c = res.clusters[0]
    for h in c.cluster.hosts:      # ce qu'un audit en direct seul connaît d'un hôte
        fresh = HostRecord(name=h.name)
        for k, (src, _at) in (h.data_sources or {}).items():
            if src == "api":
                setattr(fresh, k, getattr(h, k))
                fresh.data_sources[k] = ["api", ""]
        fresh.sources = {"api": source_status("ok", "node object"),
                         "bundle": source_status("missing", "no support bundle given"),
                         "prometheus": source_status("missing", "Prometheus not configured")}
        c.cluster.hosts[c.cluster.hosts.index(h)] = fresh
    _f, counts = run_rules(c.vms, c.cluster, merge_config({}))
    for rid in ar.HOST_OFFLINE_RULES:
        assert counts[rid]["pass"] == 0 and counts[rid]["finding"] == 0, (rid, counts[rid])
    assert any(counts[r]["pass"] or counts[r]["finding"] for r in ar.HOST_LIVE_RULES)


@pytest.mark.real_library
def test_contract_080_combined_audit_signature(real_lib):
    import inspect
    params = inspect.signature(real_lib.audit).parameters
    assert "kubeconfig" in params and "bundle" in params and params["collect_guest_drivers"].default is False


@pytest.mark.real_library
@pytest.mark.parametrize("fixture", ["alpha", "beta", "v020"])
def test_contract_080_older_reports_still_render(real_lib, fixture):
    """Rapports rangés avant la 0.8.0 (sans section hosts) : relus et rendus."""
    doc = json.loads((FIX / f"{fixture}.to_dict.json").read_text())
    files = ar.render(ar.combine([doc["clusters"][0]]))
    assert "<section class='panel' id='p-hosts'" in files["report.html"]
    assert "No host data in this report" in files["report.html"]
    assert files["hosts.csv"].splitlines()[0].startswith("cluster,name,")


@pytest.mark.real_library
def test_contract_080_hosts_csv(real_lib):
    doc = json.loads((FIX / "hostlab.to_dict.json").read_text())
    files = ar.render(ar.combine([doc["clusters"][0]]))
    rows = files["hosts.csv"].splitlines()
    assert len(rows) == 5 and all(r.startswith("hostlab,node-") for r in rows[1:])
    assert ar.summary(ar.combine([doc["clusters"][0]]))["clusters"][0]["name"] == "hostlab"


@pytest.mark.real_library
def test_contract_080_csv_cells_never_formulas(real_lib):
    """Revue 2.11.3 m-5 : un hôte nommé `=x` sort `'=x` dans hosts.csv, un
    pilote nommé `=x` sort `'=x` dans drivers.csv (pas de formule ouverte par
    un tableur)."""
    import csv
    import io
    doc = json.loads((FIX / "hostlab.to_dict.json").read_text())
    c = doc["clusters"][0]
    c["cluster"]["hosts"][0]["name"] = "=x"
    c["vms"][0]["drivers"] = [{"name": "=x", "version": "1.0", "date": ""}]
    files = ar.render(ar.combine([c]))
    hosts = list(csv.reader(io.StringIO(files["hosts.csv"])))
    assert hosts[1][1] == "'=x" and not any(r[1] == "=x" for r in hosts)
    drivers = list(csv.reader(io.StringIO(files["drivers.csv"])))
    names = [r[3] for r in drivers[1:]]
    assert "'=x" in names and "=x" not in names
