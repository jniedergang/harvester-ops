#!/usr/bin/env python3
"""Audits en lecture seule des VMs d'un ou de plusieurs clusters Harvester
(harvester-reports), rangés dans le répertoire d'état de la console.

    harvester-audit check  (--cluster NOM [--kubeconfig F])... [--json] [--deadline S]
                           [--no-guest] [--guest-drivers]
    harvester-audit run    (--cluster NOM [--kubeconfig F])... [--no-guest] [--guest-drivers]
                           [--config F] [--label TEXTE] [--out DIR] [--no-store]
                           [--author LOGIN --role R --mode M] [--report-id ar-...] [--id=<action>]
    harvester-audit run    --bundle CHEMIN --cluster-name NOM [...]
    harvester-audit run    --cluster NOM [--kubeconfig F] --bundle CHEMIN [...]
    harvester-audit list   [--scope SCOPE_ID] [--json]
    harvester-audit export --id ar-... --file report.html|report.json|vms.csv|findings.csv|drivers.csv|hosts.csv --out F
    harvester-audit delete --id ar-... [--action-id=<action>]

`--kubeconfig` suit le `--cluster` qui le précède ; sans lui, le kubeconfig
de la console pour ce cluster (configuration `HARVESTER_OPS_CONFIG`).
`--bundle` seul audite un paquet de support ; avec un seul `--cluster`
(2.11.3, point 373 B), l'état vient du cluster en direct et les fichiers
d'hôtes (supportconfig, fichiers OEM, journal du noyau) du paquet. La
console, elle, n'audite qu'en direct.
Jamais `KUBECONFIG` ni `~/.kube`. Rien n'est écrit sur un cluster.

Codes de sortie : 0 tous les clusters lus sans erreur ; 3 rapport rangé avec
au moins une erreur ; 1 aucune lecture possible (rapport rangé quand même,
sauf seuils invalides) ou rapport introuvable ; 2 usage invalide.
"""

import argparse
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
if __name__ == "__main__":
    # 2.11.1 : lancé par root, relancé sous le compte de la console avant
    # toute lecture de déclaration (bin/lib/root_drop.py)
    import root_drop
    root_drop.ensure_unprivileged(paths=("--kubeconfig", "--bundle", "--config", "--out", "--state-dir"))

import audit_reports as ar  # noqa: E402
import cluster_decl  # noqa: E402
import reports_store as rs  # noqa: E402

EXIT_OK, EXIT_NONE, EXIT_USAGE, EXIT_PARTIAL = 0, 1, 2, 3
MAX_CLUSTERS = 20
MODES = ("sso", "delegated", "console", "cli")
ROLES = ("viewer", "operator", "admin")


def step(sid, status, msg=""):
    clean = " ".join(str(msg).split())
    sys.stderr.write(f"STEP_EVENT|{sid}|{status}|{clean}\n")
    sys.stderr.flush()


class _Cluster(argparse.Action):
    def __call__(self, parser, ns, value, option_string=None):
        ns.clusters = list(ns.clusters or []) + [{"name": value, "kc": None, "failed": None}]


class _Kubeconfig(argparse.Action):
    def __call__(self, parser, ns, value, option_string=None):
        if not ns.clusters:
            parser.error("--kubeconfig must follow the --cluster it belongs to")
        if ns.clusters[-1]["kc"]:
            parser.error(f"two --kubeconfig for cluster {ns.clusters[-1]['name']}")
        ns.clusters[-1]["kc"] = value


def _failed_pairs(values):
    out = {}
    for v in values or []:
        name, _, code = v.partition("=")
        if code not in ar.CONSOLE_CODES:
            raise SystemExit(f"--failed expects NAME=CODE with a console code, got {v!r}")
        out[name] = code
    return out


def _console_kubeconfig(name):
    """Kubeconfig de la console pour un cluster de la configuration, ou None."""
    import kube
    try:
        return (kube.cluster_config(name) or {}).get("kubeconfig")
    except SystemExit:
        return None


class _Deadline:
    """Échéance d'une vérification (revue 2.11.0 M-7) : chaque appel reçoit
    le temps qui reste, borné par son propre délai."""

    def __init__(self, seconds=None):
        self.end = None if seconds is None else time.monotonic() + seconds

    def left(self, cap):
        if self.end is None:
            return cap
        return max(0.0, min(cap, self.end - time.monotonic()))

    def passed(self):
        return self.end is not None and time.monotonic() >= self.end


_NO_DEADLINE = _Deadline()


def _endpoint(kc, deadline=_NO_DEADLINE):
    """(hôte, port) du serveur d'API d'un kubeconfig, ou None."""
    if deadline.passed():
        return None
    try:
        out = subprocess.run(["kubectl", "--kubeconfig", kc, "config", "view", "--minify", "-o",
                              "jsonpath={.clusters[0].cluster.server}"], capture_output=True, text=True,
                             timeout=max(0.5, deadline.left(10)), env=_kubectl_env())
    except (OSError, subprocess.SubprocessError):
        return None
    u = urlparse(out.stdout.strip())
    if not u.hostname:
        return None
    return u.hostname, u.port or (443 if u.scheme == "https" else 80)


def _state(args):
    """Répertoire d'état : `--state-dir` (la console le passe), sinon celui
    de l'environnement de la console."""
    sd = getattr(args, "state_dir", None)
    return Path(os.path.abspath(sd)) if sd else cluster_decl.state_dir()


_KUBE_HOME = []          # HOME privé de kubectl pour ce lancement (revue 2.11.0 M-6)


def _private_home(args):
    """Répertoire privé (0700) de ce lancement, sous HARVESTER_OPS_WORK_DIR
    ou le répertoire d'état (`--state-dir` compris) ; effacé par main()."""
    base = Path(os.environ.get("HARVESTER_OPS_WORK_DIR") or _state(args))
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    home = tempfile.mkdtemp(prefix=".audit-kube-", dir=str(base))
    os.chmod(home, 0o700)
    _KUBE_HOME[:] = [home]
    return home


def _kubectl_env():
    home = _KUBE_HOME[0] if _KUBE_HOME else tempfile.gettempdir()
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8"}


def reachable(kc, timeout=2.0, deadline=_NO_DEADLINE):
    """Sonde TCP de 2 s du serveur d'API (même règle que la console)."""
    ep = _endpoint(kc, deadline)
    if ep is None or deadline.passed():
        return False
    try:
        with socket.create_connection(ep, timeout=max(0.5, deadline.left(timeout))):
            return True
    except OSError:
        return False


# 2.11.2 (point 371) : les droits se demandent par SelfSubjectAccessReview
# (`kubectl create -f -` d'un objet jamais rangé), pas par `kubectl auth
# can-i` : celui-ci résout la ressource par la découverte de l'API et répond
# « non » à tort pour la sous-ressource guestosinfo sur Kubernetes 1.36 (le
# groupe subresources.kubevirt.io ne publie que la forme sous-ressource), et
# `can-i create pods/exec` vérifie un pod nommé « exec ». La revue nomme le
# groupe, la ressource et la sous-ressource, sans découverte (même méthode
# que harvester-reports 0.7.0, access.py).
SSAR_ARGS = ["create", "--validate=false", "-f", "-", "-o", "json"]
GUEST_INFO_RIGHT = ("get", "subresources.kubevirt.io", "virtualmachineinstances", "guestosinfo")
EXEC_VERBS = ("create", "get")          # SPDY (POST) ou WebSocket (GET) : les deux, comme la bibliothèque
SSAR_WORKERS = 6
EXEC_NAMESPACES_MAX = 50
EXEC_WARNINGS = {"no": "exec_forbidden", "partial": "exec_partial", "unknown": "exec_unknown"}


def ssar_body(verb, group, resource, subresource="", namespace=""):
    """La SelfSubjectAccessReview d'un droit (groupe "" = API de base)."""
    attrs = {"group": group, "resource": resource, "verb": verb}
    if subresource:
        attrs["subresource"] = subresource
    if namespace:
        attrs["namespace"] = namespace
    return {"apiVersion": "authorization.k8s.io/v1", "kind": "SelfSubjectAccessReview",
            "spec": {"resourceAttributes": attrs}}


def _split(resource):
    """`nom.groupe` -> (groupe, nom) ; `nodes` -> ("", "nodes")."""
    name, _, group = resource.partition(".")
    return group, name


def can_i(kc, verb, group, resource, subresource="", namespace="", timeout=10, deadline=_NO_DEADLINE):
    """Vrai si la revue répond `allowed`, faux sinon (refus, erreur,
    réponse illisible, échéance passée)."""
    if deadline.passed():
        return False
    try:
        p = subprocess.run(["kubectl", "--kubeconfig", kc, *SSAR_ARGS],
                           input=json.dumps(ssar_body(verb, group, resource, subresource, namespace)),
                           capture_output=True, text=True, timeout=max(0.5, deadline.left(timeout)),
                           env=_kubectl_env())
        allowed = ((json.loads(p.stdout or "{}").get("status") or {}).get("allowed"))
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return False
    return p.returncode == 0 and allowed is True


def can_list(kc, timeout=10, deadline=_NO_DEADLINE, guest=True):
    """{sorte: True/False} : `list` de chaque sorte lue, sur tout le
    cluster, et (`guest`) `get` de guestosinfo (ar.GUEST_INFO) ; une sorte
    non demandée avant l'échéance compte comme non lisible."""
    from concurrent.futures import ThreadPoolExecutor
    asks = [(kind, ("list",) + _split(res) + ("",)) for kind, res in ar.KINDS.items()]
    if guest:
        verb, group, res, sub = GUEST_INFO_RIGHT
        asks.append((ar.GUEST_INFO, (verb, group, res, sub)))
    with ThreadPoolExecutor(max_workers=SSAR_WORKERS) as pool:
        answers = list(pool.map(lambda a: can_i(kc, *a[1], timeout=timeout, deadline=deadline), asks))
    return {kind: ok for (kind, _), ok in zip(asks, answers)}


def vm_namespaces(kc, timeout=10, deadline=_NO_DEADLINE):
    """Namespaces qui portent des VMs (liste triée), ou None si illisible."""
    if deadline.passed():
        return None
    try:
        p = subprocess.run(["kubectl", "--kubeconfig", kc, "get", "virtualmachines.kubevirt.io", "-A", "-o",
                            "jsonpath={range .items[*]}{.metadata.namespace}{\"\\n\"}{end}"],
                           capture_output=True, text=True, timeout=max(0.5, deadline.left(timeout)),
                           env=_kubectl_env())
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return sorted({ln.strip() for ln in p.stdout.splitlines() if ln.strip()})


def exec_rights(kc, timeout=10, deadline=_NO_DEADLINE):
    """Droit pods/exec (`create` et `get`) par namespace de VMs, comme le
    pose examples/rbac-guest-drivers.yaml (un RoleBinding par namespace) :
    {"state": "yes"|"partial"|"no"|"unknown", "namespaces": n,
    "missing": [namespaces sans le droit], "unchecked": nombre}. Au-delà de
    EXEC_NAMESPACES_MAX namespaces, les premiers seuls sont vérifiés et les
    autres comptés dans `unchecked` (revue 2.11.2 M-7) : l'état n'est alors
    jamais `yes` (au mieux `partial`), ni `no` (le reste peut l'accorder)."""
    from concurrent.futures import ThreadPoolExecutor
    nss = vm_namespaces(kc, timeout, deadline)
    if nss is None:
        return {"state": "unknown", "namespaces": 0, "missing": [], "unchecked": 0}
    if not nss:
        return {"state": "yes", "namespaces": 0, "missing": [], "unchecked": 0}
    checked = nss[:EXEC_NAMESPACES_MAX]
    unchecked = len(nss) - len(checked)

    def one(ns):
        return all(can_i(kc, v, "", "pods", "exec", ns, timeout=timeout, deadline=deadline) for v in EXEC_VERBS)
    with ThreadPoolExecutor(max_workers=SSAR_WORKERS) as pool:
        oks = list(pool.map(one, checked))
    missing = [ns for ns, ok in zip(checked, oks) if not ok]
    state = ("no" if len(missing) == len(checked) and not unchecked
             else "partial" if missing or unchecked else "yes")
    return {"state": state, "namespaces": len(nss), "missing": missing, "unchecked": unchecked}


def _resolve(args):
    """Clusters demandés avec leur kubeconfig (ou leur code d'échec)."""
    failed = _failed_pairs(getattr(args, "failed", None))
    unknown = sorted(set(failed) - {c["name"] for c in args.clusters})
    if unknown:
        # 2.11.0 : un code d'échec sans son cluster était ignoré en silence
        raise SystemExit(f"--failed names a cluster not given by --cluster: {', '.join(unknown)}")
    seen = set()
    for c in args.clusters:
        if not cluster_decl.NAME_RE.match(c["name"]):
            raise SystemExit(f"invalid cluster name: {c['name']!r}")
        if c["name"] in seen:
            raise SystemExit(f"cluster given twice: {c['name']}")
        seen.add(c["name"])
        if c["name"] in failed:
            c["failed"] = failed[c["name"]]
            c["kc"] = None              # jamais de repli sur la console pour une personne
            continue
        if not c["kc"]:
            c["kc"] = _console_kubeconfig(c["name"])
            if not c["kc"]:
                c["failed"] = "kubeconfig_unavailable"
    return args.clusters


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------

CHECK_WORKERS = 4


def _check_one(c, deadline, guest=True, drivers=False):
    row = {"cluster": c["name"], "reachable": False, "can_list": {}, "not_evaluable": [], "warnings": []}
    if drivers:
        row["exec"] = {"state": "unknown", "namespaces": 0, "missing": [], "unchecked": 0}
    if c["failed"]:
        row["warnings"].append(c["failed"])
    elif not reachable(c["kc"], deadline=deadline):
        row["warnings"].append("check_timeout" if deadline.passed() else "cluster_unreachable")
    else:
        row["reachable"] = True
        t = 5 if deadline.end is not None else 10
        row["can_list"] = can_list(c["kc"], timeout=t, deadline=deadline, guest=guest)
        if drivers:
            row["exec"] = exec_rights(c["kc"], timeout=t, deadline=deadline)
            row["can_list"][ar.GUEST_EXEC] = row["exec"]["state"] == "yes"
        if deadline.passed() and not all(row["can_list"].values()):
            row["warnings"].append("check_timeout")
        elif not all(v for k, v in row["can_list"].items() if k != ar.GUEST_EXEC):
            row["warnings"].append("partial_rights")
        if drivers and row["exec"]["state"] != "yes" and "check_timeout" not in row["warnings"]:
            # revue 2.11.2 M-7 : refusé partout, accordé en partie (ou pas
            # tout vérifié), illisible : trois avertissements distincts
            row["warnings"].append(EXEC_WARNINGS[row["exec"]["state"]])
    can = row["can_list"] or dict({k: False for k in ar.KINDS}, **{ar.GUEST_INFO: False, ar.GUEST_EXEC: False})
    row["not_evaluable"] = ar.not_evaluable(can, guest=guest, drivers=drivers)
    return row


def cmd_check(args):
    """Clusters vérifiés en parallèle (CHECK_WORKERS), chaque appel borné
    par `--deadline` (revue 2.11.0 M-7) : ce qui n'a pas répondu à temps est
    rendu avec `check_timeout`, jamais attendu au-delà."""
    from concurrent.futures import ThreadPoolExecutor
    deadline = _Deadline(args.deadline) if args.deadline else _NO_DEADLINE
    clusters = _resolve(args)
    with ThreadPoolExecutor(max_workers=max(1, min(CHECK_WORKERS, len(clusters)))) as pool:
        out = list(pool.map(lambda c: _check_one(c, deadline, guest=not args.no_guest,
                                                 drivers=args.guest_drivers), clusters))
    if args.json:
        print(json.dumps({"clusters": out}))
    else:
        for r in out:
            print(f"{r['cluster']}: {'reachable' if r['reachable'] else 'not reachable'}"
                  + (f", warnings: {', '.join(r['warnings'])}" if r["warnings"] else "")
                  + f", not evaluable: {len(r['not_evaluable'])} rules")
    return EXIT_OK


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def _progress(name):
    started = []

    def cb(stage, message):
        if not started:
            started.append(1)
        step(f"audit:{name}", "running", f"{stage}: {message}")
    return cb


def _audit_all(args, conf):
    results = []
    if args.bundle and not args.clusters:
        targets = [{"name": args.cluster_name, "kc": None, "failed": None, "bundle": args.bundle}]
    else:
        targets = _resolve(args)
        if args.bundle:                 # 2.11.3 : état en direct + fichiers d'hôtes du paquet
            targets[0]["host_files"] = args.bundle
    for c in targets:
        sid = f"audit:{c['name']}"
        step(sid, "running", "starting")
        if c.get("failed"):
            d = ar.failed_cluster(c["name"], c["failed"], c["failed"].replace("_", " "))
        elif not c.get("bundle") and shutil.which("kubectl", path=_kubectl_env()["PATH"]) is None:
            # 2.11.3 (vu sur un hôte client) : sans kubectl, la sonde ne lit
            # pas l'adresse du serveur et le disait injoignable
            d = ar.failed_cluster(c["name"], "kubectl_missing", "no kubectl in the PATH of the command")
        elif not c.get("bundle") and not reachable(c["kc"]):
            d = ar.failed_cluster(c["name"], "cluster_unreachable", "the API server did not answer within 2 s")
        else:
            drivers, refused = _drivers_precheck(args, c, sid)
            d = ar.audit_cluster(c["name"], kubeconfig=c["kc"], bundle=c.get("bundle") or c.get("host_files"),
                                 guest=not args.no_guest, config=args.config, timeout=conf["kubectl_timeout_s"],
                                 progress=_progress(c["name"]), work_dir=os.environ.get("HARVESTER_OPS_WORK_DIR"),
                                 guest_drivers=drivers)
            if refused:
                d.setdefault("errors", []).append(refused)
        state = ar.cluster_state(d)
        codes = sorted({e["code"] for e in d.get("errors") or []})
        msg = f"{len(d.get('vms') or [])} VMs, {len(d.get('findings') or [])} findings"
        if codes:
            msg += "; errors: " + ", ".join(codes)
        step(sid, "error" if state == "error" else "done", msg)
        results.append(d)
    return results


def _drivers_precheck(args, c, sid):
    """2.11.2 (point 369) : collecte des pilotes invités demandée. Avant la
    lecture du cluster, le droit pods/exec (`create` et `get`) est demandé
    par SelfSubjectAccessReview dans chaque namespace de VMs : refusé
    partout, la collecte n'est pas tentée et le cluster porte l'erreur
    `exec_forbidden` ; accordé en partie ou illisible, la bibliothèque
    essaie et s'arrête d'elle-même dans un namespace refusé. Rend
    (collecter ?, erreur à ajouter ou None)."""
    if not getattr(args, "guest_drivers", False) or c.get("bundle"):
        return False, None
    r = exec_rights(c["kc"])
    if r["state"] == "no":
        msg = (f"guest drivers not collected: pods/exec (create, get) is not granted in any of the "
               f"{r['namespaces']} VM namespaces; re-apply examples/rbac-guest-drivers.yaml")
        step(sid, "running", f"drivers: {msg}")
        return False, {"code": "exec_forbidden", "message": msg, "kind": "VirtualMachineInstance"}
    if r["state"] == "partial":
        msg = f"drivers: pods/exec missing in {len(r['missing'])} of {r['namespaces']} VM namespaces"
        if r["missing"]:
            msg += f" ({', '.join(r['missing'][:5])})"
        if r.get("unchecked"):
            msg += f"; {r['unchecked']} namespaces beyond the first {EXEC_NAMESPACES_MAX} not checked"
        step(sid, "running", msg)
    return True, None


def _audit_with_notes(args, conf):
    """`_audit_all`, les UserWarning de harvester-reports (0.2.0 : clé
    inconnue de reports-config.yaml) relevés et montrés une fois comme une
    note (étape `config`), sans le chemin du fichier ; jamais une trace sur
    stderr que la console prendrait pour l'explication d'un échec."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            return _audit_all(args, conf)
        finally:
            seen = []
            for w in caught:
                msg = str(w.message)
                if args.config:
                    msg = msg.replace(str(args.config), Path(args.config).name)
                if issubclass(w.category, UserWarning) and "unknown config key" in msg:
                    msg = msg.replace("unknown config key(s):", "unknown config key(s) ignored:")
                if msg not in seen:
                    seen.append(msg)
            for msg in seen:
                step("config", "done", f"note: {msg}")


def cmd_run(args):
    combined = bool(args.bundle and args.clusters)
    if args.bundle:
        if args.failed:
            raise SystemExit("--failed cannot be used with --bundle")
        if combined and len(args.clusters) > 1:
            raise SystemExit("--bundle with a live cluster takes one --cluster: a support bundle belongs to "
                             "one cluster")
        if combined and args.cluster_name:
            raise SystemExit("--cluster-name is for a bundle alone: with --cluster the cluster keeps its name")
        if not combined and not args.cluster_name:
            raise SystemExit("--bundle needs --cluster-name, or one --cluster to add the host files of the "
                             "bundle to a live audit")
        if not os.path.exists(args.bundle) or not os.access(args.bundle, os.R_OK):
            # le chemin n'est pas répété : la sortie peut finir dans un journal ;
            # lancé en root, l'outil passe sur le compte de la console, qui
            # doit pouvoir lire le paquet (revue 2.11.3)
            raise SystemExit("--bundle: not found or not readable by the console account")
        names = [c["name"] for c in args.clusters] if combined else [args.cluster_name]
    else:
        if not args.clusters:
            raise SystemExit("give at least one --cluster")
        if len(args.clusters) > MAX_CLUSTERS:
            raise SystemExit(f"at most {MAX_CLUSTERS} clusters in one report")
        names = [c["name"] for c in args.clusters]
    if args.no_store and not args.out:
        raise SystemExit("--no-store needs --out")
    if args.guest_drivers and args.bundle and not combined:
        raise SystemExit("--guest-drivers needs a live cluster, not --bundle")
    if args.out:
        # 2.11.0 : vérifié avant toute lecture, pas après l'audit de tous les clusters
        try:
            Path(args.out).mkdir(parents=True, exist_ok=True)
            if not os.access(args.out, os.W_OK | os.X_OK):
                raise PermissionError(errno.EACCES, "permission denied")
        except OSError as e:
            raise SystemExit(f"cannot write to --out {args.out}: {e.strerror or e}") from None
    if args.report_id and not rs.ID_RE.match(args.report_id):
        raise SystemExit("invalid --report-id")
    if args.report_id and not args.no_store and rs.exists(_state(args), args.report_id):
        # revue 2.11.0 M-12 : refusé avant toute lecture, sans trace
        raise SystemExit(f"report id {args.report_id} is already used")
    ok, version, mode = ar.available()
    if not ok:
        step("audit", "error", "harvester-reports is not installed")
        return EXIT_NONE
    if args.guest_drivers and mode != "api":
        # revue 2.11.2 M-8 : le repli 0.1.0 ne sait pas relever les pilotes
        # invités ; refusé plutôt qu'un rapport sans pilotes et sans le dire
        step("audit", "error", f"guest drivers need harvester-reports {ar.HARVESTER_REPORTS_VERSION}: the "
                               f"0.1.0 fallback in use cannot collect them; run the audit without the option")
        return EXIT_NONE
    if combined and mode != "api":
        # le repli 0.1.0 lit un paquet seul, jamais avec un cluster en direct
        step("audit", "error", f"host files of a support bundle need harvester-reports "
                               f"{ar.HARVESTER_REPORTS_VERSION}: the 0.1.0 fallback in use reads a bundle alone; "
                               f"run the audit without --bundle")
        return EXIT_NONE
    state = _state(args)
    conf = rs.settings(state)
    config = args.config
    if config is None and (state / "reports-config.yaml").is_file():
        config = str(state / "reports-config.yaml")
    args.config = config
    try:
        results = _audit_with_notes(args, conf)
    except ar.ConfigInvalid as e:
        step("audit", "error", f"config_invalid: {e}")
        return EXIT_NONE
    result, files, degraded = _combine_and_render(results)
    if result is None:
        return EXIT_NONE
    summ = ar.summary(result)
    step("render", "done", f"{summ['total']['vms']} VMs")
    scope, scope_id = rs.scope_of(names)
    rid = args.report_id or rs.new_id()
    meta = {"created_at": result.get("generated_at") or "", "author": args.author or _cli_author(),
            "role": args.role or "admin", "mode": args.mode or "cli", "clusters": names, "scope": scope,
            "scope_id": scope_id, "guest": not args.no_guest, "label": (args.label or "")[:80],
            "summary": summ, "action_id": args.id or None, "guest_drivers": bool(args.guest_drivers), "tool_version": summ["tool_version"] or version or "",
            "library_mode": mode, "schema_version": ar.SCHEMA_VERSION,
            "source": "live+bundle" if combined else "bundle" if args.bundle else "live", "identities": {}}
    if degraded:
        meta["degraded"] = degraded
    for pair in args.identity or []:
        n, _, who = pair.partition("=")
        if n in names:
            meta["identities"][n] = who[:120]
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (out / name).write_text(text, encoding="utf-8")
    if not args.no_store:
        step("store", "running", "")
        try:
            rs.save(state, rid, files, meta)
        except rs.ReportTooLarge:
            step("store", "error", "report_too_large: the report is over 64 MiB and was not stored")
            return EXIT_NONE
        except FileExistsError:
            step("store", "error", f"report id {rid} is already used: nothing stored")
            return EXIT_USAGE
        removed = rs.apply_retention(state, conf, rs.get(state, rid, None, True))
        step("store", "done", rid + (f"; {len(removed)} older reports removed" if removed else ""))
    print(json.dumps({"report_id": None if args.no_store else rid, "summary": summ,
                      **({"degraded": degraded} if degraded else {})}))
    if summ["total"]["vms"] == 0 and all(c["state"] == "error" for c in summ["clusters"]):
        return EXIT_NONE
    if summ["total"]["errors"] or degraded:
        return EXIT_PARTIAL
    return EXIT_OK


def _combine_and_render(results):
    """Fusion et rendu par la bibliothèque ; toute exception (from_dict,
    merge, render_*) devient l'étape en erreur `audit_crashed` avec le seul
    type (revue 2.11.0 I-4), puis les clusters lus sont rendus par la console
    (`fallback_render`). Rend (rapport, fichiers, None | "audit_crashed"),
    ou (None, None, None) si même le rendu de secours échoue."""
    sid = "merge"
    try:
        step("merge", "running", f"{len(results)} clusters")
        result = ar.combine(results)
        step("merge", "done", "")
        sid = "render"
        step("render", "running", "")
        return result, ar.render(result), None
    except Exception as e:                      # noqa: BLE001 : jamais de trace, jamais le message
        step(sid, "error", f"audit_crashed: {type(e).__name__}")
    try:
        result, files = ar.fallback_render(results)
    except Exception as e:                      # noqa: BLE001
        step("store", "error", f"audit_crashed: the clusters read could not be stored ({type(e).__name__})")
        return None, None, None
    return result, files, "audit_crashed"


def _cli_author():
    """Auteur d'un audit lancé en ligne de commande (revue 2.11.0 M-5) :
    `cli:<compte>`, jamais confondu avec un compte de la console."""
    user = os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user:
        try:
            import pwd
            user = pwd.getpwuid(os.getuid()).pw_name
        except (ImportError, KeyError):
            user = str(os.getuid())
    return f"cli:{user}"


# ---------------------------------------------------------------------------
# list, export, delete
# ---------------------------------------------------------------------------

def cmd_list(args):
    metas = rs.list_reports(_state(args), None, True, args.scope)
    if args.json:
        print(json.dumps({"reports": metas}))
    else:
        for m in metas:
            t = (m.get("summary") or {}).get("total") or {}
            print(f"{m['id']}  {m.get('created_at', '')}  {','.join(m.get('clusters') or [])}  "
                  f"{t.get('vms', 0)} VMs  {t.get('critical', 0)} critical  {t.get('errors', 0)} errors")
    return EXIT_OK


def cmd_export(args):
    if not rs.ID_RE.match(args.id or ""):
        print("invalid report id", file=sys.stderr)
        return EXIT_USAGE
    data = rs.read_bytes(_state(args), args.id, args.file, None, True)
    if data is None:
        print("report or file not found", file=sys.stderr)
        return EXIT_NONE
    Path(args.out).write_bytes(data)
    return EXIT_OK


def cmd_delete(args):
    if not rs.ID_RE.match(args.id or ""):
        step("delete", "error", "invalid report id")
        return EXIT_USAGE
    if not rs.delete(_state(args), args.id):
        step("delete", "error", f"{args.id}: no such report")
        return EXIT_NONE
    step("delete", "done", f"{args.id} deleted")
    return EXIT_OK


def main(argv=None):
    ap = argparse.ArgumentParser(prog="harvester-audit", allow_abbrev=False, description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    parsers = []

    def clusters(sp):
        sp.add_argument("--cluster", action=_Cluster, dest="cluster_marker", metavar="NAME")
        sp.add_argument("--kubeconfig", action=_Kubeconfig, dest="kubeconfig_marker", metavar="FILE")
        sp.add_argument("--failed", action="append", metavar="NAME=CODE",
                        help="cluster not read (console code), for example kubeconfig_unavailable")
        sp.set_defaults(clusters=[])

    sp = sub.add_parser("check", allow_abbrev=False)
    parsers.append(sp)
    clusters(sp)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--no-guest", action="store_true", help="the guest OS info right is not needed")
    sp.add_argument("--guest-drivers", action="store_true",
                    help="also check pods/exec in each VM namespace (guest driver collection)")
    sp.add_argument("--deadline", type=float, metavar="SECONDS",
                    help="answer within this time; what did not answer is reported as check_timeout")
    sp.set_defaults(fn=cmd_check)

    sp = sub.add_parser("run", allow_abbrev=False)
    parsers.append(sp)
    clusters(sp)
    sp.add_argument("--bundle", help="support bundle (zip or directory): alone with --cluster-name, or with one "
                                     "--cluster to add its host files to a live audit")
    sp.add_argument("--cluster-name")
    sp.add_argument("--no-guest", action="store_true")
    sp.add_argument("--guest-drivers", action="store_true",
                    help="collect the guest device drivers through the guest agent (needs pods/exec)")
    sp.add_argument("--config")
    sp.add_argument("--label")
    sp.add_argument("--out")
    sp.add_argument("--no-store", action="store_true")
    sp.add_argument("--author")
    sp.add_argument("--role", choices=ROLES)
    sp.add_argument("--mode", choices=MODES)
    sp.add_argument("--identity", action="append", metavar="CLUSTER=WHO",
                    help="identity presented to the cluster, recorded in the report (never a token)")
    sp.add_argument("--report-id")
    sp.add_argument("--id", help="action id (links the report to the Activity)")
    sp.set_defaults(fn=cmd_run)

    sp = sub.add_parser("list", allow_abbrev=False)
    parsers.append(sp)
    sp.add_argument("--scope")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_list)

    sp = sub.add_parser("export", allow_abbrev=False)
    parsers.append(sp)
    sp.add_argument("--id", required=True)
    sp.add_argument("--file", required=True, choices=rs.FILES)
    sp.add_argument("--out", required=True)
    sp.set_defaults(fn=cmd_export)

    sp = sub.add_parser("delete", allow_abbrev=False)
    parsers.append(sp)
    sp.add_argument("--id", required=True)
    sp.add_argument("--action-id")
    sp.set_defaults(fn=cmd_delete)

    for sp in parsers:
        sp.add_argument("--state-dir", help="console state directory (reports are stored under it)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return EXIT_USAGE if e.code else EXIT_OK
    try:
        if args.cmd in ("check", "run"):
            _private_home(args)
        return args.fn(args)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return EXIT_USAGE
        raise
    finally:
        if _KUBE_HOME:
            shutil.rmtree(_KUBE_HOME.pop(), ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
