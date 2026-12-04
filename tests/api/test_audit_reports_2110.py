"""2.11.0 tâche 3 : adaptateur unique de harvester-reports (`audit_reports`).

La bibliothèque est remplacée par un faux module qui reproduit l'API 0.2.0
confirmée (tests/fixtures/fake_harvester_reports) ; le repli 0.1.0 par un
faux `harvester-reports.pyz` (script qui écrit les fichiers de la 0.1.0).

Mutations rapportées (rapport 2.11.0, tâche 3) : « échec de cluster omis du
rapport » (combine qui filtre les clusters en erreur) -> test_failed_cluster_kept
échoue ; « message d'exception recopié » (audit_crashed avec str(e)) ->
test_crash_keeps_type_only échoue ; « doublon laissé à la bibliothèque » ->
test_duplicate_refused_before_library échoue.
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
FAKE = ROOT / "tests" / "fixtures" / "fake_harvester_reports"
FIX = ROOT / "tests" / "fixtures" / "reports"
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import audit_reports as ar  # noqa: E402


@pytest.fixture()
def fake(monkeypatch):
    monkeypatch.syspath_prepend(str(FAKE))
    sys.modules.pop("harvester_reports", None)
    import harvester_reports
    yield harvester_reports
    sys.modules.pop("harvester_reports", None)


def kc(tmp_path, name, **scenario):
    p = tmp_path / f"{name}.kubeconfig"
    p.write_text(json.dumps({"fake": scenario}))
    return str(p)


def test_available_api(fake):
    assert ar.available() == (True, "0.2.0", "api")


def test_available_nothing(monkeypatch):
    monkeypatch.setattr(ar, "_lib", lambda: None)
    monkeypatch.setattr(ar, "_pyz", lambda: None)
    assert ar.available() == (False, None, None)


def test_all_codes_counted():
    # 2.11.2 : + guest_drivers_failed et exec_forbidden (harvester-reports 0.6.0) ;
    # 2.11.3 : + les quatre host_files_* (0.8.0)
    assert len(ar.ERROR_CODES) == 23 and len(set(ar.ERROR_CODES)) == 23


@pytest.mark.parametrize("label,scenario,state,codes", [
    ("healthy", {}, "ok", []),
    ("partial read error", {"errors": [{"code": "read_failed", "message": "Node: forbidden", "kind": "Node"}]},
     "partial", ["read_failed"]),
    ("VM list refused, nothing read", {"vms": 0, "errors": [{"code": "read_failed", "message": "VirtualMachine: "
                                                                                          "forbidden",
                                                              "kind": "VirtualMachine"}]}, "error", ["read_failed"]),
    ("timeout on VMs", {"vms": 0, "errors": [{"code": "read_timeout", "message": "timed out",
                                             "kind": "VirtualMachine"}]}, "error", ["read_timeout"]),
    ("unknown library code becomes read_failed", {"errors": [{"code": "weird", "message": "x"}]}, "partial",
     ["read_failed"]),
])
def test_audit_cluster(fake, tmp_path, label, scenario, state, codes):
    steps = []
    d = ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1", **scenario),
                         progress=lambda s, m: steps.append(s))
    assert d["name"] == "h1" and ar.cluster_state(d) == state, label
    assert [e["code"] for e in d["errors"]] == codes
    assert steps[0] == "read" and steps[-1] == "done"
    assert set(steps) <= set(ar.STEPS)


@pytest.mark.parametrize("raise_,code,msg", [
    ("RuntimeError", "audit_crashed", "RuntimeError"),
    ("HarvesterReportsError", "audit_crashed", "HarvesterReportsError"),
    ("SourceError", "audit_crashed", "SourceError"),
])
def test_crash_keeps_type_only(fake, tmp_path, raise_, code, msg):
    path = kc(tmp_path, "h1", **{"raise": raise_})
    d = ar.audit_cluster("h1", kubeconfig=path)
    assert d["errors"] == [{"code": code, "message": msg}]
    blob = json.dumps(d)
    assert "/secret/path" not in blob and "token-abc" not in blob and path not in blob


def test_source_error_with_stable_code_is_kept(fake, tmp_path, monkeypatch):
    def boom(**kw):
        raise fake.SourceError(f"VirtualMachine: forbidden ({kw['kubeconfig']})", code="read_failed")
    monkeypatch.setattr(fake, "audit", boom)
    path = kc(tmp_path, "h1")
    d = ar.audit_cluster("h1", kubeconfig=path)
    assert d["errors"][0]["code"] == "read_failed" and path not in json.dumps(d)
    assert "<kubeconfig>" in d["errors"][0]["message"]


def test_config_error_stops_everything(fake, tmp_path):
    cfg = tmp_path / "reports-config.yaml"
    cfg.write_text("thresholds: invalid\n")
    with pytest.raises(ar.ConfigInvalid) as e:
        ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1"), config=str(cfg))
    assert str(cfg) not in str(e.value)


def test_error_messages_scrub_known_paths(fake, tmp_path):
    path = tmp_path / "h1.kubeconfig"
    path.write_text(json.dumps({"fake": {"errors": [
        {"code": "read_failed", "message": f"cannot read with {path} now", "target": "ns/vm", "extra": "x"}]}}))
    d = ar.audit_cluster("h1", kubeconfig=str(path))
    assert d["errors"] == [{"code": "read_failed", "message": "cannot read with <kubeconfig> now", "target": "ns/vm"}]


def test_failed_cluster_shape():
    d = ar.failed_cluster("h2", "cluster_unreachable", "no answer")
    assert d == {"name": "h2", "source": "live", "harvester_version": None, "vms": [], "cluster": {},
                 "findings": [], "counts": {}, "errors": [{"code": "cluster_unreachable", "message": "no answer"}]}
    assert ar.cluster_state(d) == "error"


@pytest.mark.parametrize("label,clusters,states", [
    ("one cluster", [("h1", {})], ["ok"]),
    ("two clusters", [("h1", {}), ("h2", {"vms": 3})], ["ok", "ok"]),
    ("one failed, one healthy", [("h1", {}), ("h2", None)], ["ok", "error"]),
    ("all failed (report kept, never hidden)", [("h1", None), ("h2", None)], ["error", "error"]),
])
def test_failed_cluster_kept(fake, tmp_path, label, clusters, states):
    dicts = [ar.failed_cluster(n, "cluster_unreachable", "no answer") if sc is None
             else ar.audit_cluster(n, kubeconfig=kc(tmp_path, n, **sc)) for n, sc in clusters]
    res = ar.combine(dicts)
    assert res["schema_version"] == 1
    assert [c["name"] for c in res["clusters"]] == [n for n, _ in clusters]      # ordre gardé
    s = ar.summary(res)
    assert [c["state"] for c in s["clusters"]] == states, label
    files = ar.render(res)
    assert set(files) == {"report.html", "report.json", "vms.csv", "findings.csv", "drivers.csv", "hosts.csv"}
    for n, sc in clusters:
        assert f"Cluster {n}" in files["report.html"]
        if sc is None:
            assert "no answer" in files["report.html"]
    assert json.loads(files["report.json"])["clusters"][0]["name"] == clusters[0][0]
    assert files["vms.csv"].splitlines()[0].startswith("cluster,")


def test_duplicate_refused_before_library(fake, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(fake, "merge", lambda r: called.append(1))
    d = ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1"))
    with pytest.raises(ar.DuplicateCluster):
        ar.combine([d, dict(d)])
    assert called == []


def test_summary_counts(fake, tmp_path):
    d1 = ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1", vms=3, findings=[
        ["WIN-HYPERV", "critical", "default/vm-0", "x"], ["VM-EMULATED-NIC", "warning", "default/vm-1", "y"],
        ["VM-AGENT", "info", "default/vm-2", "z"], ["VM-AGENT", "info", "default/vm-1", "z"]]))
    d2 = ar.failed_cluster("h2", "cluster_unreachable", "no answer")
    s = ar.summary(ar.combine([d1, d2]))
    h1, h2 = s["clusters"]
    assert (h1["vms"], h1["critical"], h1["warning"], h1["info"]) == (3, 1, 1, 2)
    assert h1["not_evaluable"] == 1                  # MET-CPU-THROTTLE (métriques, point 359)
    assert h2["not_evaluable"] == 4 and h2["errors"][0]["code"] == "cluster_unreachable"
    assert s["total"] == {"vms": 3, "critical": 1, "warning": 1, "info": 2, "errors": 1,
                          "clusters_in_error": 1, "clusters_partial": 0}


def test_from_dict_reads_legacy_report(fake):
    legacy = json.loads((FIX / "legacy-0.1.0-report.json").read_text())
    res = fake.AuditResult.from_dict(legacy)
    assert res.clusters[0].name == "harv1" and len(res.clusters[0].vms) == 3
    c = ar.from_legacy(legacy)
    assert c["name"] == "harv1" and len(c["findings"]) == 13 and c["source"] == "bundle"


def test_future_schema_refused(fake):
    doc = json.loads((FIX / "alpha.to_dict.json").read_text())
    doc["schema_version"] = 2
    with pytest.raises(fake.ConfigError):
        fake.AuditResult.from_dict(doc)


def test_fixtures_are_real_to_dict_documents(fake):
    """Les fixtures viennent de la 0.2.0 en préparation (paquet de support
    de la bibliothèque) : le faux module les relit et les fusionne."""
    a, b = (fake.AuditResult.from_dict(json.loads((FIX / f"{n}.to_dict.json").read_text())) for n in ("alpha", "beta"))
    merged = ar.combine([a.to_dict()["clusters"][0], b.to_dict()["clusters"][0]])
    assert [c["name"] for c in merged["clusters"]] == ["alpha", "beta"]
    assert ar.summary(merged)["total"]["vms"] == 6


# 2.11.2 : table relue dans la 0.7.0 (0.8.0 en 2.11.3, règles d'hôtes) ; cas
# complets dans test_reports_rights_2112.py et test_reports_hosts_2113.py.
# Les règles des pilotes invités (collecte non demandée) et DRIVER-NOT-WHQL
# (CONSOLE_NEVER) sont toujours non évaluables ici.
@pytest.mark.parametrize("can,missing", [
    ({k: True for k in ar.KINDS}, set()),
    (dict({k: True for k in ar.KINDS}, Node=False), set(ar.KIND_RULES["Node"])),
    (dict({k: True for k in ar.KINDS}, NetworkAttachmentDefinition=False), {"NAD-CONTAINER-IF", "NET-MTU-CONSISTENCY"}),
    ({k: False for k in ar.KINDS}, set(ar.VM_RULES) | set(ar.CLUSTER_RULES) | set(ar.HOST_LIVE_RULES)),
    (dict({k: True for k in ar.KINDS}, VirtualMachineInstance=False), set(ar.KIND_RULES["VirtualMachineInstance"])),
    (dict({k: True for k in ar.KINDS}, KubeVirt=False),
     {"MIGRATION-BANDWIDTH", "WIN-VBS-NESTED", "CPU-MODEL-NOT-PORTABLE", "EVICTION-STRATEGY-NONE",
      "VM-MIGRATION-TARGETS", "HOST-CPU-MISMATCH"}),
    # MIGRATION-BANDWIDTH ne dépend plus de Setting (KubeVirt seul, relu dans la 0.7.0)
    (dict({k: True for k in ar.KINDS}, Setting=False), set(ar.KIND_RULES["Setting"])),
])
def test_not_evaluable(can, missing):
    assert set(ar.not_evaluable(can)) == missing | set(ar.CONSOLE_NEVER) | set(ar.DRIVER_RULES)
    assert "MIGRATION-BANDWIDTH" not in ar.KIND_RULES["Setting"]




# ---------------------------------------------------------------------------
# Repli 0.1.0 (point 357) : la ligne de commande, environnement minimal
# ---------------------------------------------------------------------------
FAKE_PYZ = r'''
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("harvester-reports 0.1.0"); sys.exit(0)
log = os.environ.get("FAKE_LOG")
a = dict(zip(args[1::2], args[2::2]))
out = a["--out"]
os.makedirs(out, exist_ok=True)
open(os.path.join(out, "env.json"), "w").write(json.dumps(dict(os.environ)))
legacy = json.load(open(%r))
legacy["meta"]["cluster"] = a["--cluster-name"]
legacy["cluster"]["errors"] = ["Node: forbidden"]
json.dump(legacy, open(os.path.join(out, "report.json"), "w"))
open(os.path.join(out, "report.html"), "w").write("<html><script>x()</script>legacy</html>")
open(os.path.join(out, "vms.csv"), "w").write("namespace,name\ndefault,vm-1\n")
open(os.path.join(out, "findings.csv"), "w").write("rule_id,severity,target,detail\nWIN-HYPERV,warning,default/vm-1,x\n")
'''


@pytest.fixture()
def pyz(tmp_path, monkeypatch):
    p = tmp_path / "harvester-reports.pyz"
    p.write_text(FAKE_PYZ % str(FIX / "legacy-0.1.0-report.json"))
    monkeypatch.setattr(ar, "_lib", lambda: None)
    monkeypatch.setenv(ar.PYZ_ENV, str(p))
    monkeypatch.setenv("KUBECONFIG", "/home/someone/.kube/config")
    return p


def test_cli_fallback(pyz, tmp_path):
    assert ar.available() == (True, "0.1.0", "cli")
    k = tmp_path / "k"
    k.write_text("x")
    d1 = ar.audit_cluster("h1", kubeconfig=str(k), work_dir=tmp_path)
    d2 = ar.audit_cluster("h2", kubeconfig=str(k), work_dir=tmp_path)
    assert d1["errors"] == [{"code": "read_failed", "message": "Node: forbidden"}]
    res = ar.combine([d1, d2, ar.failed_cluster("h3", "cluster_unreachable", "no answer")])
    files = ar.render(res)
    assert {"report-h1.html", "report-h2.html", "report-h3.html", "report.html"} <= set(files)
    assert files["vms.csv"].splitlines() == ["cluster,namespace,name", "h1,default,vm-1", "h2,default,vm-1"]
    assert files["findings.csv"].splitlines()[0] == "cluster,rule_id,severity,target,detail"
    doc = json.loads(files["report.json"])
    assert doc["schema_version"] == 1 and [c["name"] for c in doc["clusters"]] == ["h1", "h2", "h3"]
    assert "_cli" not in files["report.json"]


def test_cli_fallback_minimal_env(pyz, tmp_path, monkeypatch):
    seen = {}
    real = ar.subprocess.run

    def spy(cmd, **kw):
        if "audit" in cmd:
            seen.update(kw.get("env") or {})
        return real(cmd, **kw)
    monkeypatch.setattr(ar.subprocess, "run", spy)
    k = tmp_path / "k"
    k.write_text("x")
    ar.audit_cluster("h1", kubeconfig=str(k), work_dir=tmp_path)
    assert "KUBECONFIG" not in seen and set(seen) == {"PATH", "HOME", "KUBECACHEDIR", "LANG"}
    assert not list(tmp_path.glob("hops-audit-*"))          # répertoire privé effacé


# ---------------------------------------------------------------------------
# Revue 2.11.0 I-5 : roue et repli 0.1.0 lus à la racine de la console
# ---------------------------------------------------------------------------
def _wheel_of_fake(dest):
    import zipfile
    with zipfile.ZipFile(dest, "w") as z:
        for f in (FAKE / "harvester_reports").rglob("*.py"):
            z.write(f, str(f.relative_to(FAKE)))
    return dest


@pytest.fixture()
def installed(tmp_path):
    """Disposition de l'image et d'install.sh : bin/lib sous
    /usr/local/bin/lib, la console sous /opt/harvester-ops/web."""
    import shutil
    lib = tmp_path / "usr" / "local" / "bin" / "lib"
    lib.mkdir(parents=True)
    for m in ("audit_reports.py", "web_loader.py"):
        shutil.copy(ROOT / "bin" / "lib" / m, lib / m)
    vendor = tmp_path / "opt" / "harvester-ops" / "web" / "vendor"
    vendor.mkdir(parents=True)
    return lib, vendor


def _probe(tmp_path, lib, stderr=False, **env):
    import os
    import subprocess
    code = ("import json, sys; sys.path.insert(0, %r); import audit_reports as ar; "
            "print(json.dumps({'pyz': str(ar._pyz()), 'available': ar.available()}))" % str(lib))
    e = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "HARVESTER_OPS_OPT": str(tmp_path / "opt" / "harvester-ops")}
    e.update(env)
    p = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env=e, cwd=str(tmp_path),
                       timeout=60)
    assert p.returncode == 0, p.stderr
    return (json.loads(p.stdout), p.stderr) if stderr else json.loads(p.stdout)


REAL_WHEEL = ROOT / "web" / "vendor" / f"harvester_reports-{ar.HARVESTER_REPORTS_VERSION}-py3-none-any.whl"


def test_installed_layout_finds_the_wheel(installed, tmp_path):
    """La roue épinglée (vraie, sa somme est l'épingle) dans web/vendor."""
    import shutil
    if not REAL_WHEEL.is_file():
        pytest.skip("pinned harvester-reports wheel not in web/vendor (make vendor-reports)")
    lib, vendor = installed
    shutil.copy(REAL_WHEEL, vendor / REAL_WHEEL.name)
    got = _probe(tmp_path, lib)
    assert got["available"] == [True, ar.HARVESTER_REPORTS_VERSION, "api"]


def test_installed_layout_refuses_a_wheel_off_the_pin(installed, tmp_path):
    """Revue finale m1 : une roue au bon nom mais d'une autre somme n'est
    jamais importée ; le journal le dit."""
    lib, vendor = installed
    _wheel_of_fake(vendor / f"harvester_reports-{ar.HARVESTER_REPORTS_VERSION}-py3-none-any.whl")
    got, err = _probe(tmp_path, lib, stderr=True)
    assert got["available"] == [False, None, None]
    assert "sha256" in err and "pin" in err


def test_installed_layout_dev_override_is_loud(installed, tmp_path):
    """Revue finale m1 : surcharge de développement sans vérification,
    explicite et signalée."""
    lib, _vendor = installed
    whl = _wheel_of_fake(tmp_path / "harvester_reports-0.2.0-py3-none-any.whl")
    got, err = _probe(tmp_path, lib, stderr=True, **{ar.UNVERIFIED_WHEEL_ENV: str(whl)})
    assert got["available"] == [True, "0.2.0", "api"]
    assert "UNVERIFIED" in err and ar.UNVERIFIED_WHEEL_ENV in err


# ---------------------------------------------------------------------------
# Revue finale 2.11.0 m1 : roue vérifiée à l'exécution (nom, version, somme)
# ---------------------------------------------------------------------------
def test_runtime_pin_equals_the_build_pin():
    env = {}
    for line in (ROOT / "scripts" / "embedded-providers.env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    assert ar.HARVESTER_REPORTS_VERSION == env["HARVESTER_REPORTS_VERSION"]
    assert ar.HARVESTER_REPORTS_SHA256 == env["HARVESTER_REPORTS_SHA256"]


def _sha(p):
    import hashlib
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@pytest.fixture()
def vendor(tmp_path, monkeypatch):
    d = tmp_path / "vendor"
    d.mkdir()
    monkeypatch.setattr(ar, "_vendor_dirs", lambda: [d])
    for k in (ar.WHEEL_ENV, ar.UNVERIFIED_WHEEL_ENV, "HARVESTER_REPORTS_WHEEL"):
        monkeypatch.delenv(k, raising=False)
    return d


@pytest.mark.parametrize("label,files,pin_of,pin_version,want", [
    ("pinned wheel", ["0.2.0"], "0.2.0", "0.2.0", "0.2.0"),
    ("right name, other sum", ["0.2.0"], None, "0.2.0", None),
    ("pinned sum under another version name", ["0.3.0"], "0.3.0", "0.2.0", None),
    ("pin is the newer one (0.10.0 after 0.9.0)", ["0.9.0", "0.10.0"], "0.10.0", "0.10.0", "0.10.0"),
    ("pin is the older one", ["0.9.0", "0.10.0"], "0.9.0", "0.9.0", "0.9.0"),
    ("not a wheel name", ["0.2.0.dev1"], "0.2.0.dev1", "0.2.0", None),
])
def test_wheel_verified_against_the_pin(vendor, monkeypatch, label, files, pin_of, pin_version, want):
    paths = {v: _wheel_of_fake(vendor / f"harvester_reports-{v}-py3-none-any.whl") for v in files}
    for i, v in enumerate(files):                              # sommes distinctes
        with open(paths[v], "ab") as f:
            f.write(b"\0" * (i + 1))
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_VERSION", pin_version)
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_SHA256", _sha(paths[pin_of]) if pin_of else "f" * 64)
    got = ar._wheel()
    assert (got and got.name) == (want and f"harvester_reports-{want}-py3-none-any.whl"), label


def test_runtime_override_is_verified_too(vendor, tmp_path, monkeypatch):
    whl = _wheel_of_fake(tmp_path / "harvester_reports-0.2.0-py3-none-any.whl")
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_VERSION", "0.2.0")
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_SHA256", "f" * 64)
    monkeypatch.setenv(ar.WHEEL_ENV, str(whl))
    assert ar._wheel() is None
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_SHA256", _sha(whl))
    assert ar._wheel() == whl


def test_build_variable_is_not_read_at_run_time(vendor, tmp_path, monkeypatch):
    """HARVESTER_REPORTS_WHEEL désigne la source vérifiée du paquet : la
    console ne la lit plus (une roue posée par elle serait prise sans
    contrôle)."""
    assert ar.WHEEL_ENV != "HARVESTER_REPORTS_WHEEL" and ar.UNVERIFIED_WHEEL_ENV != "HARVESTER_REPORTS_WHEEL"
    whl = _wheel_of_fake(tmp_path / "harvester_reports-0.2.0-py3-none-any.whl")
    monkeypatch.setenv("HARVESTER_REPORTS_WHEEL", str(whl))
    monkeypatch.setattr(ar, "HARVESTER_REPORTS_SHA256", _sha(whl))
    assert ar._wheel() is None


def test_unverified_wheel_never_reaches_sys_path(vendor, monkeypatch):
    whl = _wheel_of_fake(vendor / f"harvester_reports-{ar.HARVESTER_REPORTS_VERSION}-py3-none-any.whl")
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "fake_harvester_reports" not in p
                                      and "harvester_reports-" not in p])
    try:
        import harvester_reports  # noqa: F401
        pytest.skip("harvester_reports installed in this interpreter")
    except ImportError:
        pass
    assert ar._lib() is None and str(whl) not in sys.path


def test_installed_layout_finds_the_pyz_fallback(installed, tmp_path):
    lib, vendor = installed
    (vendor / "harvester-reports.pyz").write_text("import sys\nprint('harvester-reports 0.1.0')\n")
    got = _probe(tmp_path, lib)
    assert got["pyz"] == str(vendor / "harvester-reports.pyz")
    assert got["available"] == [True, "0.1.0", "cli"]


def test_installed_layout_without_library(installed, tmp_path):
    lib, _vendor = installed
    assert _probe(tmp_path, lib)["available"] == [False, None, None]


def test_install_sh_copies_the_reports_library_to_the_console_root():
    sh = (ROOT / "install.sh").read_text()
    assert '"$SCRIPT_DIR"/web/vendor/harvester_reports-*.whl "$SCRIPT_DIR"/web/vendor/harvester-reports.pyz' in sh
    assert 'install -m 0644 "$rep" "$INSTALL_DIR/web/vendor/"' in sh


def test_console_codes_kept_and_kubeconfig_checked(fake, tmp_path):
    """Kubeconfig disparu : `kubeconfig_unavailable` pour ce cluster, jamais
    l'arrêt de tout le rapport (la 0.2.0 lève ConfigError pour un kubeconfig
    absent, comme pour des seuils invalides)."""
    d = ar.audit_cluster("h1", kubeconfig=str(tmp_path / "gone.kc"))
    assert d["errors"] == [{"code": "kubeconfig_unavailable", "message": "the kubeconfig copy is no longer there"}]
    assert str(tmp_path) not in json.dumps(d)


def test_config_error_without_config_is_a_cluster_crash(fake, tmp_path):
    """ConfigError sans fichier de seuils : ce n'est pas `config_invalid`
    (il arrêterait tous les clusters), le cluster part en `audit_crashed`."""
    d = ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1", **{"raise": "ConfigError"}))
    assert d["errors"] == [{"code": "audit_crashed", "message": "ConfigError"}]


@pytest.mark.parametrize("code,want", [("read_timeout", "read_timeout"), (None, "audit_crashed"),
                                       ("cluster_unreachable", "audit_crashed")])
def test_source_error_code_is_optional(fake, tmp_path, code, want):
    sc = {"raise": "SourceError"}
    if code:
        sc["raise_code"] = code
    d = ar.audit_cluster("h1", kubeconfig=kc(tmp_path, "h1", **sc))
    assert d["errors"][0]["code"] == want
    if want == "audit_crashed":                 # message d'une exception sans code : type seul
        assert d["errors"][0]["message"] == "SourceError" and "token-abc" not in json.dumps(d)


def test_fake_from_dict_is_strict_like_the_wheel(fake):
    with pytest.raises(fake.ConfigError, match="malformed"):
        fake.AuditResult.from_dict({"schema_version": 1, "rules": [{"id": "X"}], "clusters": []})
    with pytest.raises(fake.ConfigError, match="malformed"):
        fake.AuditResult.from_dict({"schema_version": 1, "rules": [], "clusters": [{"vms": []}]})
    assert fake.SourceError("x").code is None


# ---------------------------------------------------------------------------
# Revue 2.11.0 I-4 : contrat avec la VRAIE roue 0.2.0 (sauté sans elle)
# ---------------------------------------------------------------------------
@pytest.fixture()
def real_lib(monkeypatch):
    """La vraie bibliothèque : installée, ou roue épinglée (vérifiée) de
    web/vendor ou de HARVESTER_OPS_REPORTS_WHEEL. Le faux module n'est
    jamais pris."""
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "fake_harvester_reports" not in p])
    lib = ar._lib()
    if lib is None:
        pytest.skip("real harvester-reports 0.2.0 not installed and no pinned wheel in web/vendor or "
                    "HARVESTER_OPS_REPORTS_WHEEL (make vendor-reports); contract not checked")
    if "fake_harvester_reports" in (getattr(lib, "__file__", "") or ""):
        pytest.skip("only the fake library is importable")
    yield lib
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        sys.modules.pop(m, None)


@pytest.mark.real_library
def test_contract_console_codes_accepted_by_from_dict_and_render(real_lib):
    doc = json.loads((FIX / "alpha.to_dict.json").read_text())
    clusters = [ar.failed_cluster("gamma", "cluster_unreachable", "no answer in 2 s"),
                doc["clusters"][0],
                ar.failed_cluster("delta", "kubeconfig_unavailable", "kubeconfig unavailable")]
    res = ar.combine(clusters)
    assert [c["name"] for c in res["clusters"]] == ["gamma", "alpha", "delta"]      # ordre gardé
    codes = {c["name"]: [e["code"] for e in c["errors"]] for c in res["clusters"]}
    assert codes["gamma"] == ["cluster_unreachable"] and codes["delta"] == ["kubeconfig_unavailable"]
    files = ar.render(res)
    html_text = files["report.html"]
    assert "no answer in 2 s" in html_text and "kubeconfig unavailable" in html_text
    # la 0.2.0 publiée porte un script en ligne (filtre des VMs) : bloqué par la
    # CSP du cadre isolé (REPORT_CSP, aucun script-src) ; aucune ressource externe
    low = html_text.lower()
    assert "<script src" not in low and "<link" not in low and "@import" not in low
    assert not re.search(r"""\ssrc\s*=\s*["']?(?!data:)""", low)
    assert files["vms.csv"].splitlines()[0].startswith("cluster")
    assert json.loads(files["report.json"])["schema_version"] == 1


@pytest.mark.real_library
def test_contract_exceptions_and_missing_kubeconfig(real_lib, tmp_path):
    import inspect
    assert issubclass(real_lib.SourceError, real_lib.HarvesterReportsError)
    assert issubclass(real_lib.ConfigError, ValueError)
    assert getattr(real_lib.HarvesterReportsError("x"), "code", None) is None
    params = inspect.signature(real_lib.audit).parameters
    assert {"kubeconfig", "bundle", "cluster_name", "config", "guest", "progress", "timeout"} <= set(params)
    with pytest.raises(real_lib.ConfigError):
        real_lib.audit(kubeconfig=str(tmp_path / "gone"), cluster_name="x")
    d = ar.audit_cluster("x", kubeconfig=str(tmp_path / "gone"))
    assert d["errors"][0]["code"] == "kubeconfig_unavailable"


@pytest.mark.real_library
def test_contract_every_rule_has_its_kinds(real_lib):
    """2.11.1 : chaque règle de la roue épinglée dépend au moins de la liste
    des VMs (ou des métriques) : une règle ajoutée par une nouvelle version
    sans place dans KIND_RULES serait dite évaluable alors qu'aucune VM n'a
    pu être lue. 2.11.3 : les règles d'hôtes de la 0.8.0 sont rangées comme
    les règles de cluster (HOST_LIVE_RULES, dont la liste des nœuds) ou
    jamais évaluables d'ici (HOST_OFFLINE_RULES)."""
    from harvester_reports.api import rules_catalog
    ids = {r["id"] for r in rules_catalog()}
    assert len(ids) == 76                      # 2.11.3 : harvester-reports 0.8.0
    covered = (set(ar.KIND_RULES["VirtualMachine"]) | set(ar.CLUSTER_RULES) | set(ar.METRIC_RULES)
               | set(ar.HOST_LIVE_RULES) | set(ar.HOST_OFFLINE_RULES))
    assert ids == covered
    assert set(ar.not_evaluable({k: False for k in ar.KINDS})) == ids
    assert set(ar.KINDS) == set(__import__("harvester_reports.sources.live", fromlist=["RESOURCES"]).RESOURCES)


@pytest.mark.real_library
def test_contract_reports_of_the_previous_version_still_load(real_lib):
    """Un rapport rangé par la 2.11.0 se relit et se rend avec la roue
    épinglée. `v020.to_dict.json` : sortie réelle de harvester-reports 0.2.0
    (roue publiée, somme a6e979b1...), audit d'un paquet de support minimal
    (2 VMs), générée le 01/12/2026 ; alpha et beta : fixtures de la 2.11.0."""
    old = json.loads((FIX / "v020.to_dict.json").read_text())
    assert old["tool_version"] == "0.2.0" and old["schema_version"] == 1 and len(old["rules"]) == 18
    again = real_lib.AuditResult.from_dict(old).to_dict()
    assert [c["name"] for c in again["clusters"]] == ["legacy020"]
    assert len(again["clusters"][0]["findings"]) == len(old["clusters"][0]["findings"])
    docs = [old] + [json.loads((FIX / f"{n}.to_dict.json").read_text()) for n in ("alpha", "beta")]
    res = ar.combine([d["clusters"][0] for d in docs])
    files = ar.render(res)
    for name in ("legacy020", "alpha", "beta"):
        assert name in files["report.html"]
    assert files["findings.csv"].splitlines()[0].startswith("cluster")
    s = ar.summary(old)
    assert s["tool_version"] == "0.2.0" and s["total"]["vms"] == 2


@pytest.mark.real_library
def test_contract_merge_refuses_duplicates(real_lib):
    a = real_lib.AuditResult.from_dict(json.loads((FIX / "alpha.to_dict.json").read_text()))
    with pytest.raises(real_lib.ConfigError):
        real_lib.merge([a, a])
