"""2.11.0 tâche 4 : outil `bin/harvester-audit.py`.

Lancé en vrai processus, avec le faux harvester-reports (API 0.2.0) en tête
de PYTHONPATH et un faux `kubectl` en tête de PATH qui note son argv et lit
son scénario dans le kubeconfig (serveur d'API, réponses de `auth can-i`).

Mutations rapportées (rapport 2.11.0, tâche 4) : « repli sur KUBECONFIG »
(kubeconfig de l'environnement pris quand la configuration n'en donne pas) ->
test_kubeconfig_env_ignored échoue ; « code 0 avec un cluster en échec » ->
le cas `one unreachable` de test_exit_codes échoue.
"""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
TOOL = ROOT / "bin" / "harvester-audit.py"
FAKE = ROOT / "tests" / "fixtures" / "fake_harvester_reports"

FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
LOG = "@LOG@"
argv = sys.argv[1:]
with open(LOG, "a") as f:
    f.write(json.dumps({"argv": argv, "KUBECONFIG": os.environ.get("KUBECONFIG"), "HOME": os.environ.get("HOME"),
                        "home_mode": oct(os.stat(os.environ["HOME"]).st_mode & 0o777)
                        if os.path.isdir(os.environ.get("HOME") or "") else None}) + "\n")
if "--kubeconfig" not in argv:
    sys.exit(9)
kc = json.load(open(argv[argv.index("--kubeconfig") + 1]))
if argv[2:4] == ["config", "view"]:
    print(kc.get("server", "")); sys.exit(0)
if argv[2:4] == ["auth", "can-i"]:
    # 2.11.2 : plus jamais appelé (faux négatifs de la découverte) ; s'il
    # l'était, il dirait « non » partout et les tests le verraient
    print("no"); sys.exit(0)
if argv[2:4] == ["create", "--validate=false"]:
    # 2.11.2 : SelfSubjectAccessReview lue sur stdin ; réponse selon
    # can_i[<ressource>[.<groupe>][/<sous-ressource>][@<namespace>]]
    if kc.get("slow"):
        import time; time.sleep(float(kc["slow"]))
    body = json.loads(sys.stdin.read())
    with open(LOG + ".ssar", "a") as f:
        f.write(json.dumps(body) + "\n")
    a = body["spec"]["resourceAttributes"]
    key = a["resource"] + ("." + a["group"] if a["group"] else "")
    if a.get("subresource"):
        key += "/" + a["subresource"]
    can = kc.get("can_i", {})
    ans = can.get(key + "@" + a.get("namespace", "") + ":" + a["verb"],
                  can.get(key + "@" + a.get("namespace", ""), can.get(key, "yes")))
    if ans == "error":
        sys.stderr.write("error: the server could not answer\n"); sys.exit(1)
    print(json.dumps({"kind": "SelfSubjectAccessReview", "status": {"allowed": ans == "yes"}})); sys.exit(0)
if argv[2:5] == ["get", "virtualmachines.kubevirt.io", "-A"]:
    if kc.get("vm_namespaces") is None:
        sys.exit(1)
    print("\n".join(kc["vm_namespaces"])); sys.exit(0)
sys.exit(1)
'''


@pytest.fixture()
def listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(16)
    yield f"https://127.0.0.1:{s.getsockname()[1]}"
    s.close()


@pytest.fixture()
def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"https://127.0.0.1:{port}"


@pytest.fixture()
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    k = bindir / "kubectl"
    k.write_text(FAKE_KUBECTL.replace("@LOG@", str(tmp_path / "kubectl.log")))
    k.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text("clusters: []\n")
    e = {"PATH": f"{bindir}:{os.environ['PATH']}", "PYTHONPATH": str(FAKE), "HARVESTER_OPS_STATE_DIR": str(state),
         "HARVESTER_OPS_CONFIG": str(cfg), "FAKE_KUBECTL_LOG": str(tmp_path / "kubectl.log"),
         "HOME": str(tmp_path), "KUBECONFIG": str(tmp_path / "env-kubeconfig")}
    return e


def kcfile(tmp_path, name, server, **fake):
    p = tmp_path / f"{name}.kc"
    p.write_text(json.dumps({"server": server, "fake": fake, "can_i": fake.pop("can_i", {})}))
    return str(p)


def run(env, *args):
    p = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout, p.stderr


def kubectl_calls(env):
    p = Path(env["FAKE_KUBECTL_LOG"])
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_run_two_clusters_stores_one_report(env, tmp_path, listener):
    a, b = kcfile(tmp_path, "a", listener), kcfile(tmp_path, "b", listener, vms=3)
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--cluster", "h2", "--kubeconfig", b,
                       "--author", "alice", "--role", "viewer", "--mode", "delegated", "--identity", "h1=alice",
                       "--id=abc123")
    assert rc == 0, err
    doc = json.loads(out)
    rid = doc["report_id"]
    assert [c["name"] for c in doc["summary"]["clusters"]] == ["h1", "h2"]
    d = Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports" / rid
    meta = json.loads((d / "meta.json").read_text())
    assert meta["author"] == "alice" and meta["mode"] == "delegated" and meta["action_id"] == "abc123"
    assert meta["clusters"] == ["h1", "h2"] and meta["identities"] == {"h1": "alice"}
    assert a not in json.dumps(meta) and b not in json.dumps(meta)
    steps = [ln for ln in err.splitlines() if ln.startswith("STEP_EVENT|")]
    assert "STEP_EVENT|audit:h1|done|2 VMs, 0 findings" in steps
    assert any(s.startswith("STEP_EVENT|audit:h1|running|read:") for s in steps)
    assert steps[-1].startswith(f"STEP_EVENT|store|done|{rid}")
    assert a not in err and b not in err


@pytest.mark.parametrize("label,clusters,rc", [
    ("all read", [("h1", "up", {})], 0),
    ("partial read error", [("h1", "up", {"errors": [{"code": "read_failed", "message": "Node: forbidden",
                                                      "kind": "Node"}]})], 3),
    ("one unreachable", [("h1", "up", {}), ("h2", "down", {})], 3),
    ("all unreachable (report stored)", [("h1", "down", {}), ("h2", "down", {})], 1),
    ("crash", [("h1", "up", {"raise": "RuntimeError"})], 1),
])
def test_exit_codes(env, tmp_path, listener, closed_port, label, clusters, rc):
    args = ["run"]
    for name, state, sc in clusters:
        args += ["--cluster", name, "--kubeconfig", kcfile(tmp_path, name, listener if state == "up" else closed_port,
                                                         **sc)]
    got, out, err = run(env, *args)
    assert got == rc, (label, err)
    assert json.loads(out)["report_id"]                       # rangé dans tous les cas


def test_failed_flag_never_reads_console_config(env, tmp_path, listener):
    a = kcfile(tmp_path, "a", listener)
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--cluster", "h2",
                       "--failed", "h2=kubeconfig_unavailable")
    assert rc == 3
    h2 = json.loads(out)["summary"]["clusters"][1]
    assert h2["errors"][0]["code"] == "kubeconfig_unavailable" and h2["state"] == "error"


def test_kubeconfig_env_ignored(env, tmp_path):
    """Sans --kubeconfig ni entrée dans la configuration : jamais KUBECONFIG."""
    Path(env["KUBECONFIG"]).write_text(json.dumps({"server": "https://127.0.0.1:1"}))
    rc, out, err = run(env, "run", "--cluster", "h1")
    assert rc == 1
    assert json.loads(out)["summary"]["clusters"][0]["errors"][0]["code"] == "kubeconfig_unavailable"
    assert all(c["argv"][1] != env["KUBECONFIG"] for c in kubectl_calls(env))


def test_library_never_sees_kubeconfig_env(env, tmp_path, listener):
    log = tmp_path / "lib.log"
    a = kcfile(tmp_path, "a", listener, log=str(log))
    run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--no-guest")
    seen = json.loads(log.read_text().splitlines()[0])
    assert seen["kubeconfig"] == a and seen["guest"] is False and seen["timeout"] == 60
    # KUBECONFIG reste dans l'environnement du processus, mais la bibliothèque
    # reçoit toujours un chemin explicite (0.2.0 n'a aucun repli)
    assert seen["cluster_name"] == "h1"


def test_kubectl_always_gets_kubeconfig(env, tmp_path, listener):
    a = kcfile(tmp_path, "a", listener, can_i={"nodes": "no"})
    rc, out, err = run(env, "check", "--cluster", "h1", "--kubeconfig", a, "--json")
    assert rc == 0
    calls = kubectl_calls(env)
    assert calls and all(c["argv"][0] == "--kubeconfig" and c["argv"][1] == a for c in calls)
    assert all(c["KUBECONFIG"] is None for c in calls)        # environnement minimal
    row = json.loads(out)["clusters"][0]
    assert row["reachable"] is True and row["can_list"]["Node"] is False and "partial_rights" in row["warnings"]
    assert "NODE-OVERCOMMIT" in row["not_evaluable"]


def test_check_unreachable(env, tmp_path, closed_port):
    rc, out, _ = run(env, "check", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", closed_port), "--json")
    row = json.loads(out)["clusters"][0]
    assert rc == 0 and row["reachable"] is False and row["warnings"] == ["cluster_unreachable"]


def test_config_invalid_stops_before_reading(env, tmp_path, listener):
    log = tmp_path / "lib.log"
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("invalid: yes\n")
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener, log=str(log)),
                       "--config", str(cfg))
    assert rc == 1 and out == "" and "config_invalid" in err
    assert not (Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports").exists()
    assert str(cfg) not in err


def test_bundle_run(env, tmp_path):
    bundle = tmp_path / "bundle.json"
    bundle.write_text(json.dumps({"fake": {"vms": 4}}))
    rc, out, err = run(env, "run", "--bundle", str(bundle), "--cluster-name", "site-a")
    assert rc == 0, err
    s = json.loads(out)["summary"]
    assert s["clusters"][0]["source"] == "bundle" and s["total"]["vms"] == 4


def test_out_and_no_store(env, tmp_path, listener):
    out_dir = tmp_path / "out"
    rc, out, _ = run(env, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener),
                     "--out", str(out_dir), "--no-store")
    assert rc == 0 and json.loads(out)["report_id"] is None
    # 2.11.2 : drivers.csv (bibliothèque 0.6.0 ou plus) ; 2.11.3 : hosts.csv (0.8.0)
    assert sorted(p.name for p in out_dir.iterdir()) == ["drivers.csv", "findings.csv", "hosts.csv", "report.html",
                                                         "report.json", "vms.csv"]
    assert not (Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports").exists()


@pytest.mark.parametrize("args,rc", [
    (["run"], 2),
    (["run", "--kubeconfig", "/x"], 2),
    (["run", "--cluster", "h1", "--cluster", "h1"], 2),
    (["run", "--cluster", "../x"], 2),
    (["run", "--cluster", "h1", "--no-store"], 2),
    (["run", "--cluster", "h1", "--failed", "h1=evil"], 2),
    (["run", "--bundle", "/b"], 2),
    (["delete", "--id", "nope"], 2),
    (["delete", "--id", "ar-0123456789ab"], 1),
    (["export", "--id", "ar-0123456789ab", "--file", "report.html", "--out", "/dev/null"], 1),
    (["export", "--id", "ar-0123456789ab", "--file", "meta.json", "--out", "/dev/null"], 2),
])
def test_usage_codes(env, args, rc):
    assert run(env, *args)[0] == rc


def test_list_export_delete(env, tmp_path, listener):
    _, out, _ = run(env, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener))
    rid = json.loads(out)["report_id"]
    rc, out, _ = run(env, "list", "--json")
    assert rc == 0 and [m["id"] for m in json.loads(out)["reports"]] == [rid]
    dest = tmp_path / "x.csv"
    assert run(env, "export", "--id", rid, "--file", "vms.csv", "--out", str(dest))[0] == 0
    assert dest.read_text().startswith("cluster,")
    rc, _, err = run(env, "delete", "--id", rid)
    assert rc == 0 and f"STEP_EVENT|delete|done|{rid} deleted" in err
    assert json.loads(run(env, "list", "--json")[1])["reports"] == []


def test_retention_applied_after_store(env, tmp_path, listener):
    state = Path(env["HARVESTER_OPS_STATE_DIR"])
    (state / "reports-settings.json").write_text(json.dumps({"retention_per_scope": 2}))
    a = kcfile(tmp_path, "a", listener)
    for _ in range(3):
        run(env, "run", "--cluster", "h1", "--kubeconfig", a)
    assert len(json.loads(run(env, "list", "--json")[1])["reports"]) == 2


# ---------------------------------------------------------------------------
# Revue 2.11.0
# ---------------------------------------------------------------------------
def test_retention_counts_per_author(env, tmp_path, listener):
    """I-3 : la rétention compte par (auteur, portée) ; les audits de bob ne
    retirent pas ceux d'alice."""
    state = Path(env["HARVESTER_OPS_STATE_DIR"])
    (state / "reports-settings.json").write_text(json.dumps({"retention_per_scope": 2}))
    a = kcfile(tmp_path, "a", listener)
    for who in ("alice", "alice", "bob", "bob", "bob"):
        run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--author", who, "--role", "viewer")
    metas = json.loads(run(env, "list", "--json")[1])["reports"]
    assert sorted(m["author"] for m in metas) == ["alice", "alice", "bob", "bob"]


def test_cli_author_is_marked_as_cli(env, tmp_path, listener):
    """M-5 : sans --author, l'auteur est `cli:<compte>` (jamais confondu avec
    un compte de la console du même nom)."""
    e = dict(env, USER="alice")
    _, out, _ = run(e, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener))
    rid = json.loads(out)["report_id"]
    meta = json.loads((Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports" / rid / "meta.json").read_text())
    assert meta["author"] == "cli:alice"


def test_kubectl_home_is_private_per_run_under_the_state_dir(env, tmp_path, listener):
    """M-6 : HOME (cache de kubectl) privé à chaque lancement, sous
    `--state-dir`, effacé à la fin."""
    other = tmp_path / "other-state"
    a = kcfile(tmp_path, "a", listener)
    for _ in range(2):
        assert run(env, "check", "--cluster", "h1", "--kubeconfig", a, "--json", f"--state-dir={other}")[0] == 0
    homes = {c["HOME"] for c in kubectl_calls(env)}
    assert len(homes) == 2
    for h in homes:
        assert Path(h).parent == other and not Path(h).exists()
    assert {c["home_mode"] for c in kubectl_calls(env)} == {"0o700"}


def test_reused_report_id_refused(env, tmp_path, listener):
    """M-12 : un `--report-id` déjà employé est refusé avant toute lecture,
    avec un message clair (pas de trace Python)."""
    log = tmp_path / "lib.log"
    a = kcfile(tmp_path, "a", listener, log=str(log))
    assert run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--report-id", "ar-0123456789ab")[0] == 0
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--report-id", "ar-0123456789ab")
    assert rc == 2 and "Traceback" not in err and "ar-0123456789ab is already used" in err
    assert len(log.read_text().splitlines()) == 1             # rien relu


@pytest.mark.parametrize("where", ["combine", "render"])
def test_combine_or_render_crash_is_reported_and_clusters_kept(env, tmp_path, listener, where):
    """I-4 : une exception de from_dict, merge ou render_* devient l'étape
    en erreur `audit_crashed` (type seul) ; les clusters lus sont quand même
    rangés (rendu de secours de la console)."""
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import harvester_reports as h\n"
        + ("h.merge = lambda r: (_ for _ in ()).throw(KeyError('/secret/kc token-abc'))\n" if where == "combine" else
           "h.render_html = lambda r: (_ for _ in ()).throw(TypeError('/secret/kc token-abc'))\n"))
    e = dict(env, PYTHONPATH=f"{shim}:{env['PYTHONPATH']}")
    a = kcfile(tmp_path, "a", listener, vms=3)
    rc, out, err = run(e, "run", "--cluster", "h1", "--kubeconfig", a, "--cluster", "h2",
                       "--failed", "h2=kubeconfig_unavailable")
    assert rc == 3, err
    exc = "KeyError" if where == "combine" else "TypeError"
    assert f"|error|audit_crashed: {exc}" in err and "token-abc" not in err and "/secret" not in err
    assert "Traceback" not in err
    doc = json.loads(out)
    rid = doc["report_id"]
    assert [c["name"] for c in doc["summary"]["clusters"]] == ["h1", "h2"] and doc["summary"]["total"]["vms"] == 3
    d = Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports" / rid
    meta = json.loads((d / "meta.json").read_text())
    assert meta["degraded"] == "audit_crashed"
    assert "h1" in (d / "report.html").read_text() and "<script" not in (d / "report.html").read_text().lower()
    assert (d / "vms.csv").read_text().splitlines()[0].startswith("cluster,")
    assert len((d / "vms.csv").read_text().splitlines()) == 4


def test_fallback_render_failure_stores_nothing(env, tmp_path, listener):
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import harvester_reports as h, audit_reports as ar\n"
        "h.merge = lambda r: (_ for _ in ()).throw(KeyError('x'))\n"
        "ar.fallback_render = lambda c: (_ for _ in ()).throw(ValueError('y'))\n")
    e = dict(env, PYTHONPATH=f"{shim}:{ROOT / 'bin' / 'lib'}:{env['PYTHONPATH']}")
    rc, out, err = run(e, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener))
    assert rc == 1 and "audit_crashed: KeyError" in err and "Traceback" not in err
    assert not list((Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports").glob("ar-*")) \
        if (Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports").exists() else True


def test_check_is_parallel_and_bounded_by_its_deadline(env, tmp_path, listener):
    """M-7 : clusters vérifiés en parallèle ; avec `--deadline`, la réponse
    arrive à temps et ce qui n'a pas répondu porte `check_timeout`."""
    import time as _t
    args = ["check", "--json"]
    for i in range(4):
        p = tmp_path / f"s{i}.kc"
        p.write_text(json.dumps({"server": listener, "slow": 0.4}))
        args += ["--cluster", f"h{i}", "--kubeconfig", str(p)]
    t0 = _t.monotonic()
    rc, out, err = run(env, *args)
    took = _t.monotonic() - t0
    assert rc == 0, err
    assert took < 4 * 6 * 0.4 * 0.6, took                 # séquentiel : 9,6 s
    assert all(r["warnings"] == [] for r in json.loads(out)["clusters"])
    slow = []
    for i in range(6):
        p = tmp_path / f"v{i}.kc"
        p.write_text(json.dumps({"server": listener, "slow": 3}))
        slow += ["--cluster", f"v{i}", "--kubeconfig", str(p)]
    t0 = _t.monotonic()
    rc, out, err = run(env, "check", "--json", "--deadline=2", *slow)
    took = _t.monotonic() - t0
    assert rc == 0 and took < 6, (took, err)
    rows = json.loads(out)["clusters"]
    assert len(rows) == 6 and all("check_timeout" in r["warnings"] for r in rows)
    assert all("NODE-OVERCOMMIT" in r["not_evaluable"] for r in rows)


# 2.11.0 tâche 7 : --failed n'est plus ignoré en silence
@pytest.mark.parametrize("args,needle", [
    (["run", "--bundle", "/b", "--cluster-name", "site-a", "--failed", "site-a=kubeconfig_unavailable"],
     "--failed cannot be used with --bundle"),
    (["run", "--cluster", "h1", "--failed", "h2=kubeconfig_unavailable"],
     "--failed names a cluster not given by --cluster: h2"),
    (["check", "--cluster", "h1", "--failed", "h2=kubeconfig_unavailable"],
     "--failed names a cluster not given by --cluster: h2"),
])
def test_failed_flag_without_its_cluster_is_refused(env, tmp_path, listener, args, needle):
    rc, out, err = run(env, *args)
    assert rc == 2 and needle in err, (rc, err)
    assert out == "" and not (Path(env["HARVESTER_OPS_STATE_DIR"]) / "reports").exists()


# 2.11.0 tâche 7 : un --out non inscriptible était découvert après la lecture
# de tous les clusters, avec une trace Python
def test_unwritable_out_refused_before_reading(env, tmp_path, listener):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", kcfile(tmp_path, "a", listener),
                       "--out", str(blocker / "sub"))
    assert rc == 2 and "cannot write to --out" in err and "Traceback" not in err, (rc, err)
    assert "STEP_EVENT" not in err and kubectl_calls(env) == []


def test_unknown_config_keys_are_a_note_not_an_error(env, tmp_path, listener):
    """harvester-reports 0.2.0 signale une clé inconnue de reports-config.yaml
    par un UserWarning : la ligne de commande le montre comme une note (une
    fois, sans le chemin du fichier), jamais comme une trace Python ou une
    erreur, et le rapport est rangé."""
    conf = tmp_path / "secret-dir" / "reports-config.yaml"
    conf.parent.mkdir()
    conf.write_text("dc_min_vcpu: 2\nfoo_bar: 1\nzz_top: 3\n")
    a, b = kcfile(tmp_path, "a", listener), kcfile(tmp_path, "b", listener)
    rc, out, err = run(env, "run", "--cluster", "h1", "--kubeconfig", a, "--cluster", "h2", "--kubeconfig", b,
                       "--config", str(conf))
    assert rc == 0, err
    assert json.loads(out)["report_id"]
    assert "Warning" not in err and "warnings.warn" not in err and str(conf.parent) not in err
    notes = [ln for ln in err.splitlines() if ln.startswith("STEP_EVENT|config|")]
    assert notes == ["STEP_EVENT|config|done|note: reports-config.yaml: unknown config key(s) ignored: "
                     "foo_bar, zz_top"]
    assert all(ln.startswith("STEP_EVENT|") for ln in err.splitlines() if ln.strip())
