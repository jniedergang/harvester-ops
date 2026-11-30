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
    assert len(ar.ERROR_CODES) == 17 and len(set(ar.ERROR_CODES)) == 17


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
    assert set(files) == {"report.html", "report.json", "vms.csv", "findings.csv"}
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


@pytest.mark.parametrize("can,missing", [
    ({k: True for k in ar.KINDS}, set()),
    (dict({k: True for k in ar.KINDS}, Node=False), {"NODE-OVERCOMMIT"}),
    (dict({k: True for k in ar.KINDS}, NetworkAttachmentDefinition=False), {"NAD-CONTAINER-IF"}),
    ({k: False for k in ar.KINDS}, set(ar.VM_RULES) | {"MIGRATION-BANDWIDTH", "NAD-CONTAINER-IF"}),
])
def test_not_evaluable(can, missing):
    assert set(ar.not_evaluable(can)) == missing | set(ar.METRIC_RULES)


def test_real_library_if_importable():
    """La vraie bibliothèque 0.2.0 (roue embarquée) : sautée tant qu'elle
    n'est pas installée ; la tâche 7 exige qu'il passe."""
    sys.modules.pop("harvester_reports", None)
    try:
        import harvester_reports as lib
    except ImportError:
        pytest.skip("harvester-reports 0.2.0 is not installed (task 2 embeds the wheel)")
    if not hasattr(lib, "merge"):
        pytest.skip("installed harvester-reports does not speak the 0.2.0 API")
    doc = json.loads((FIX / "alpha.to_dict.json").read_text())
    res = ar.combine([doc["clusters"][0], ar.failed_cluster("gamma", "cluster_unreachable", "no answer")])
    files = ar.render(res)
    assert "no answer" in files["report.html"] and "<script" not in files["report.html"].lower()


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
