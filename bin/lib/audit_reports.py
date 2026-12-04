"""harvester-ops : seule porte vers la bibliothèque harvester-reports (2.11.0).

Rien d'autre dans la console n'importe `harvester_reports`. Deux modes :

- `api` : la bibliothèque (API 0.2.0 : audit, merge, render_*, AuditResult,
  stable jusqu'à la 0.8.0, la version épinglée depuis la 2.11.3 ; la 0.7.0
  y a ajouté `collect_guest_drivers` et drivers.csv, la 0.8.0 l'analyse des
  hôtes, hosts.csv et `audit(kubeconfig=..., bundle=...)` qui prend les deux
  à la fois) est importable (roue embarquée dans l'image) ;
- `cli` : repli 0.1.0 (point 357) : `harvester-reports.pyz`, lancé avec un
  environnement minimal, son `report.json` converti dans la forme de
  `to_dict` ; HTML gardé par cluster, CSV fusionnés par la console. Ce
  fichier n'est PAS livré (package.sh ne le prend pas) ni vérifié : il ne
  sert que si un opérateur le pose lui-même dans `web/vendor/` ou le nomme
  par HARVESTER_REPORTS_PYZ (transition, essais).

La roue n'est importée qu'après vérification à l'exécution (revue finale
2.11.0 m1) : nom `harvester_reports-<version>-py3-none-any.whl`, version
égale à HARVESTER_REPORTS_VERSION et SHA-256 égal à l'épingle, les mêmes
que `scripts/embedded-providers.env` (test). HARVESTER_OPS_REPORTS_WHEEL
désigne une autre roue, vérifiée de même ; HARVESTER_OPS_REPORTS_WHEEL_UNVERIFIED
(développement seulement) en prend une sans contrôle, signalé au journal.

Un cluster en échec ne lève jamais : il devient un ClusterAudit d'erreur
(codes de la console ci-dessous). Seul un `ConfigError` de la bibliothèque
(seuils de `reports-config.yaml`) arrête tout, avant la première lecture
(`ConfigInvalid`). Aucun message rendu ne porte un chemin de kubeconfig, un
jeton ou le texte d'une exception inconnue (type seul).

Voir docs/design/2026-11-30-rapports-2110-plan.md (tâche 3).
"""

import csv
import datetime
import hashlib
import html
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA_VERSION = 1
LIBRARY_CODES = ("kubectl_missing", "read_failed", "read_timeout", "guest_info_failed", "bundle_no_yamls",
                 "bundle_file_unreadable", "vm_parse_failed", "metrics_failed", "metrics_timeout",
                 # 0.6.0 : collecte des pilotes invités
                 "guest_drivers_failed", "exec_forbidden",
                 # 0.8.0 : fichiers d'hôtes d'un paquet de support
                 "host_files_unreadable", "host_files_unsafe", "host_files_too_large", "host_files_no_match")
CONSOLE_CODES = ("cluster_unreachable", "cluster_not_visible", "kubeconfig_unavailable", "identity_unavailable",
                 "audit_crashed", "run_timeout", "config_invalid", "report_too_large")
ERROR_CODES = LIBRARY_CODES + CONSOLE_CODES
STEPS = ("read", "drivers", "model", "metrics", "rules", "done")
SEVERITIES = ("critical", "warning", "info")
# sorte de la bibliothèque dont l'échec de lecture vaut « cluster non lu »
VM_KIND = "VirtualMachine"
MESSAGE_MAX = 300
PYZ_ENV = "HARVESTER_REPORTS_PYZ"
# Épingle de la roue, recopiée de scripts/embedded-providers.env (absent de
# l'image) ; tests/api/test_audit_reports_2110.py vérifie l'égalité.
HARVESTER_REPORTS_VERSION = "0.8.0"
HARVESTER_REPORTS_SHA256 = "3350352c33be1c2cadf1dd00920c80eb2b376d08a4fe08a2e4d7b4fc0ae88f13"
# HARVESTER_REPORTS_WHEEL reste la source vérifiée du paquet (package.sh) ;
# à l'exécution, des noms à part.
WHEEL_ENV = "HARVESTER_OPS_REPORTS_WHEEL"
UNVERIFIED_WHEEL_ENV = "HARVESTER_OPS_REPORTS_WHEEL_UNVERIFIED"
WHEEL_RE = re.compile(r"^harvester_reports-(\d+(?:\.\d+)*)-py3-none-any\.whl$")
log = logging.getLogger("harvester_ops.reports")
_WARNED = set()
CLI_HTML_RE = re.compile(r"^report-[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}\.html$")


class ConfigInvalid(Exception):
    """`ConfigError` de la bibliothèque sur les seuils : l'action s'arrête
    avant toute lecture de cluster (code `config_invalid`)."""


class DuplicateCluster(ValueError):
    """Deux clusters de même nom dans un rapport (refusé avant la bibliothèque)."""


# ---------------------------------------------------------------------------
# Bibliothèque
# ---------------------------------------------------------------------------

def _vendor_dirs():
    """`web/vendor` de la racine de la console (revue 2.11.0 I-5) : dépôt en
    développement, `/opt/harvester-ops/web/vendor` dans l'image et après
    install.sh (bin/lib y est sous /usr/local/bin/lib, loin de web/)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import web_loader
    return [d / "vendor" for d in web_loader.web_dirs()]


def _warn_once(key, msg, *args):
    if key not in _WARNED:
        _WARNED.add(key)
        log.warning(msg, *args)


def _wheel_version(path):
    """Version tirée du nom de la roue (tuple d'entiers), ou None."""
    m = WHEEL_RE.match(Path(path).name)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _wheel_verified(path):
    """Vrai si la roue porte la version épinglée et le SHA-256 épinglé."""
    pin = tuple(int(x) for x in HARVESTER_REPORTS_VERSION.split("."))
    if _wheel_version(path) != pin:
        _warn_once(("version", str(path)), "harvester-reports wheel %s ignored: not version %s (pin)",
                   Path(path).name, HARVESTER_REPORTS_VERSION)
        return False
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        _warn_once(("read", str(path)), "harvester-reports wheel %s ignored: unreadable (%s)",
                   Path(path).name, type(e).__name__)
        return False
    if h.hexdigest() != HARVESTER_REPORTS_SHA256:
        _warn_once(("sha", str(path)), "harvester-reports wheel %s ignored: sha256 %s differs from the pin %s",
                   Path(path).name, h.hexdigest()[:12], HARVESTER_REPORTS_SHA256[:12])
        return False
    return True


def _wheel():
    """La roue harvester-reports à importer, ou None : la roue épinglée
    (version et SHA-256) de HARVESTER_OPS_REPORTS_WHEEL, sinon de
    `web/vendor/` (plus haute version d'abord). Surcharge de développement
    HARVESTER_OPS_REPORTS_WHEEL_UNVERIFIED : prise sans contrôle, signalée."""
    dev = os.environ.get(UNVERIFIED_WHEEL_ENV)
    if dev:
        _warn_once(("dev", dev), "UNVERIFIED harvester-reports wheel %s from %s: development only, "
                   "never in production", Path(dev).name, UNVERIFIED_WHEEL_ENV)
        return Path(dev) if Path(dev).is_file() else None
    if os.environ.get(WHEEL_ENV):
        cands = [Path(os.environ[WHEEL_ENV])]
    else:
        cands = [p for d in _vendor_dirs() if d.is_dir() for p in d.glob("harvester_reports-*.whl")]
    cands = sorted((p for p in cands if p.is_file()), key=lambda p: _wheel_version(p) or (), reverse=True)
    return next((p for p in cands if _wheel_verified(p)), None)


def _lib():
    """Le module harvester_reports s'il parle l'API 0.2.0, sinon None.
    Installé (image), ou à défaut lu dans la roue embarquée (roue pure
    Python, importable telle quelle : ligne de commande hors de l'image)."""
    try:
        import harvester_reports as lib
    except ImportError:
        whl = _wheel()
        if whl is None:
            return None
        if str(whl) not in sys.path:
            sys.path.insert(0, str(whl))
        try:
            import harvester_reports as lib
        except ImportError:
            return None
    needed = ("audit", "merge", "render_html", "render_csv", "render_json", "AuditResult", "ConfigError",
              "HarvesterReportsError")
    return lib if all(hasattr(lib, n) for n in needed) else None


def _pyz():
    """`harvester-reports.pyz` 0.1.0 du repli (chemin épinglé par
    l'environnement, sinon `web/vendor` de la racine de la console), ou None."""
    cand = [os.environ.get(PYZ_ENV)] if os.environ.get(PYZ_ENV) else []
    cand += [str(d / "harvester-reports.pyz") for d in _vendor_dirs()]
    for c in cand:
        if c and Path(c).is_file():
            return Path(c)
    return None


def available():
    """(utilisable, version | None, mode "api" | "cli" | None)."""
    lib = _lib()
    if lib is not None:
        return True, getattr(lib, "__version__", None), "api"
    pyz = _pyz()
    if pyz is not None:
        try:
            out = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True,
                                 timeout=30, env=_min_env(Path(tempfile.gettempdir())))
            ver = (out.stdout or out.stderr).strip().split()[-1:] or [None]
            return True, ver[0], "cli"
        except (OSError, subprocess.SubprocessError):
            return False, None, None
    return False, None, None


# ---------------------------------------------------------------------------
# Erreurs
# ---------------------------------------------------------------------------

def _scrub(text, secrets=()):
    """Texte d'erreur montrable : chemins remis masqués, une ligne, borné.
    `secrets` : chemins (masqués `<kubeconfig>`) ou couples (chemin, masque)
    (revue 2.11.3 m-8 : le paquet de support devient `<bundle>`)."""
    text = " ".join(str(text or "").split())
    for s in secrets or ():
        path, mask = s if isinstance(s, tuple) else (s, "<kubeconfig>")
        if path:
            text = text.replace(str(path), mask)
    return text[:MESSAGE_MAX]


def _clean_error(err, secrets=()):
    """Erreur partielle réduite à {code, message, kind?, target?}."""
    if not isinstance(err, dict):
        err = {"code": "read_failed", "message": str(err)}
    code = err.get("code") if err.get("code") in ERROR_CODES else "read_failed"
    out = {"code": code, "message": _scrub(err.get("message"), secrets)}
    for k in ("kind", "target"):
        if err.get(k):
            out[k] = _scrub(err[k], secrets)[:120]
    return out


def failed_cluster(name, code, message, source="live"):
    """Le ClusterAudit (forme `to_dict`) d'un cluster non lu."""
    return {"name": name, "source": source, "harvester_version": None, "vms": [], "cluster": {},
            "findings": [], "counts": {}, "errors": [_clean_error({"code": code, "message": message})]}


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Audit d'un cluster
# ---------------------------------------------------------------------------

def audit_cluster(name, kubeconfig=None, bundle=None, guest=True, config=None, timeout=60, progress=None,
                  work_dir=None, guest_drivers=False):
    """Audite un cluster ; rend le dict de son ClusterAudit. Jamais
    d'exception pour un cluster (ClusterAudit d'erreur), sauf ConfigInvalid.
    `guest_drivers` (2.11.2, live seulement) : collecte des pilotes invités
    par l'agent (`collect_guest_drivers=True`, droit pods/exec).
    `kubeconfig` et `bundle` ensemble (2.11.3, ligne de commande seulement,
    point 373 B) : état du cluster par l'API, fichiers d'hôtes du paquet ;
    la source reste `live`."""
    notify = progress or (lambda step, message: None)
    secrets = [p for p in (kubeconfig, (bundle, "<bundle>") if bundle else None, config) if p]
    lib = _lib()
    if lib is None:
        if _pyz() is None:
            return failed_cluster(name, "audit_crashed", "harvester-reports is not installed")
        return _audit_cli(name, kubeconfig, bundle, guest, config, timeout, notify, work_dir, secrets)

    def relay(step, message):
        if step in STEPS:
            notify(step, _scrub(message, secrets))
    source = "live" if kubeconfig is not None else "bundle"
    if kubeconfig is not None and not os.path.isfile(kubeconfig):
        # la 0.2.0 lève ConfigError pour un kubeconfig absent, comme pour des
        # seuils invalides : sans ce contrôle, une copie disparue arrêterait
        # tous les clusters en `config_invalid` (revue 2.11.0 I-4)
        return failed_cluster(name, "kubeconfig_unavailable", "the kubeconfig copy is no longer there", source)
    try:
        kw = {k: v for k, v in (("kubeconfig", kubeconfig), ("bundle", bundle)) if v is not None}
        if guest_drivers and kubeconfig is not None:
            kw["collect_guest_drivers"] = True
        res = lib.audit(cluster_name=name, config=config, guest=guest, progress=relay, timeout=timeout, **kw)
        d = res.to_dict()
    except lib.ConfigError as e:
        if config is None:                      # pas de seuils : ce cluster seul, type seul
            return failed_cluster(name, "audit_crashed", type(e).__name__, source)
        raise ConfigInvalid(_scrub(e, secrets)) from None
    except lib.HarvesterReportsError as e:
        # SourceError d'un cluster illisible (toutes les sortes refusées,
        # injoignable) : son code stable est gardé, le message est sans secret
        code = getattr(e, "code", None)
        if code in LIBRARY_CODES:
            return failed_cluster(name, code, _scrub(e, secrets), source)
        return failed_cluster(name, "audit_crashed", type(e).__name__, source)
    except Exception as e:                      # noqa: BLE001 : un cluster ne casse pas le rapport
        return failed_cluster(name, "audit_crashed", type(e).__name__, source)
    clusters = d.get("clusters") or []
    if len(clusters) != 1:
        return failed_cluster(name, "audit_crashed", "unexpected result shape", source)
    c = clusters[0]
    c["name"] = name
    c["errors"] = [_clean_error(e, secrets) for e in c.get("errors") or []]
    return c


def _min_env(home):
    """Environnement minimal d'un processus de la bibliothèque : jamais
    KUBECONFIG ni ~/.kube de la console."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
            "KUBECACHEDIR": str(Path(home) / "kube-cache"), "LANG": "C.UTF-8"}


def _audit_cli(name, kubeconfig, bundle, guest, config, timeout, notify, work_dir, secrets):
    """Repli 0.1.0 : la ligne de commande dans un répertoire privé."""
    tmp = Path(tempfile.mkdtemp(prefix="hops-audit-", dir=str(work_dir) if work_dir else None))
    os.chmod(tmp, 0o700)
    source = "bundle" if bundle else "live"
    try:
        out = tmp / "out"
        cmd = [sys.executable, str(_pyz()), "audit",
               *(["--kubeconfig", str(kubeconfig)] if kubeconfig else ["--bundle", str(bundle)]),
               "--cluster-name", name, "--out", str(out)]
        if not guest:
            cmd.append("--no-guest")
        if config:
            cmd += ["--config", str(config)]
        notify("read", "reading the cluster with harvester-reports 0.1.0")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(60, timeout * 10),
                                  env=_min_env(tmp), cwd=str(tmp))
        except subprocess.TimeoutExpired:
            return failed_cluster(name, "read_timeout", "harvester-reports 0.1.0 did not answer in time", source)
        except OSError as e:
            return failed_cluster(name, "audit_crashed", type(e).__name__, source)
        try:
            legacy = json.loads((out / "report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if "config" in (proc.stderr or "").lower() and config:
                raise ConfigInvalid("invalid reports-config.yaml") from None
            return failed_cluster(name, "audit_crashed", f"harvester-reports 0.1.0 exit {proc.returncode}",
                                  source)
        c = from_legacy(legacy)
        c["name"] = name
        c["errors"] = [_clean_error(e, secrets) for e in c["errors"]]
        files = {}
        for f in ("report.html", "vms.csv", "findings.csv"):
            try:
                files[f] = (out / f).read_text(encoding="utf-8")
            except OSError:
                files[f] = ""
        c["_cli"] = files                        # retiré par combine/render
        notify("done", f"{len(c['vms'])} VMs, {len(c['findings'])} findings")
        return c
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def from_legacy(d):
    """report.json de 0.1.0 (meta, cluster, vms, findings, counts) -> dict
    de ClusterAudit ; erreurs chaînes -> {"code": "read_failed", ...}."""
    meta = d.get("meta") or {}
    facts = dict(d.get("cluster") or {})
    errs = [e if isinstance(e, dict) else {"code": "read_failed", "message": str(e)} for e in facts.get("errors") or []]
    facts["errors"] = errs
    return {"name": meta.get("cluster") or "cluster", "source": meta.get("source", ""),
            "harvester_version": facts.get("version"), "vms": list(d.get("vms") or []), "cluster": facts,
            "findings": list(d.get("findings") or []), "counts": dict(d.get("counts") or {}), "errors": errs}


# ---------------------------------------------------------------------------
# Rapport combiné
# ---------------------------------------------------------------------------

def _check_names(cluster_dicts):
    seen = set()
    for c in cluster_dicts:
        if c["name"] in seen:
            raise DuplicateCluster(f"duplicate cluster name: {c['name']}")
        seen.add(c["name"])


def combine(cluster_dicts):
    """Un rapport (forme `to_dict`) avec les clusters dans l'ordre donné."""
    cluster_dicts = list(cluster_dicts)
    _check_names(cluster_dicts)
    lib = _lib()
    if lib is None:                             # repli 0.1.0 : la console assemble elle-même
        return {"schema_version": SCHEMA_VERSION, "tool_version": available()[1] or "", "generated_at": _now(),
                "rules": [], "clusters": cluster_dicts, "mode": "cli"}
    stamp = _now()
    results = [lib.AuditResult.from_dict({"schema_version": SCHEMA_VERSION, "tool_version": "", "generated_at": stamp,
                                          "rules": [], "clusters": [c]}) for c in cluster_dicts]
    try:
        return lib.merge(results).to_dict()
    except lib.ConfigError as e:                # doublon vu par la bibliothèque
        raise DuplicateCluster(_scrub(e)) from None


def render(result_dict):
    """Les fichiers rangés : report.html, report.json, vms.csv, findings.csv,
    drivers.csv (2.11.2, bibliothèque 0.6.0 ou plus), hosts.csv (2.11.3,
    0.8.0) et report-<cluster>.html en repli 0.1.0."""
    if result_dict.get("mode") == "cli":
        return _render_cli(result_dict)
    lib = _lib()
    res = lib.AuditResult.from_dict(result_dict)
    csvs = lib.render_csv(res)
    out = {"report.html": lib.render_html(res), "report.json": lib.render_json(res),
           "vms.csv": csvs["vms.csv"], "findings.csv": csvs["findings.csv"]}
    for name in ("drivers.csv", "hosts.csv"):
        if name in csvs:
            out[name] = csvs[name]
    return out


def _safe_cell(v):
    """Cellule CSV sans formule (comme la bibliothèque)."""
    t = "" if v is None else str(v)
    return "'" + t if t[:1] in ("=", "+", "-", "@") else t


def fallback_render(cluster_dicts):
    """Rendu de secours de la console (revue 2.11.0 I-4) quand la
    bibliothèque échoue à fusionner ou à rendre : les clusters déjà lus sont
    rangés tels quels (report.json de la forme `to_dict`, page HTML sans
    script, CSV). Rend (dict du rapport, fichiers)."""
    clusters = []
    for c in cluster_dicts:
        c = {k: v for k, v in dict(c).items() if k != "_cli"}
        clusters.append(c)
    doc = {"schema_version": SCHEMA_VERSION, "tool_version": available()[1] or "", "generated_at": _now(),
           "rules": [], "clusters": clusters}
    e = html.escape
    parts = ["<!DOCTYPE html><html><head><meta charset='utf-8'><title>Harvester VM audit</title></head><body>",
             "<h1>Harvester VM audit</h1><p>The report could not be rendered by harvester-reports "
             "(audit_crashed); the clusters read are listed below.</p>"]
    for c in clusters:
        parts.append(f"<section><h2>Cluster {e(str(c.get('name')))}</h2><p>{len(c.get('vms') or [])} VMs, "
                     f"{len(c.get('findings') or [])} findings</p>")
        errs = c.get("errors") or []
        if errs:
            parts.append("<ul>" + "".join(f"<li>{e(str(x.get('code', '')))}: {e(str(x.get('message', '')))}</li>"
                                          for x in errs) + "</ul>")
        parts.append("</section>")
    parts.append("</body></html>")
    vms, fnd = io.StringIO(), io.StringIO()
    w = csv.writer(vms)
    w.writerow(["cluster", "namespace", "name"])
    for c in clusters:
        for v in c.get("vms") or []:
            v = v if isinstance(v, dict) else {}
            w.writerow([_safe_cell(c.get("name")), _safe_cell(v.get("namespace")), _safe_cell(v.get("name"))])
    w = csv.writer(fnd)
    w.writerow(["cluster", "rule_id", "severity", "target", "detail"])
    for c in clusters:
        for f in c.get("findings") or []:
            f = f if isinstance(f, dict) else {}
            w.writerow([_safe_cell(c.get("name"))] + [_safe_cell(f.get(k)) for k in
                                                       ("rule_id", "severity", "target", "detail")])
    return doc, {"report.html": "".join(parts), "report.json": json.dumps(doc, indent=1, sort_keys=True),
                 "vms.csv": vms.getvalue(), "findings.csv": fnd.getvalue()}


def _with_cluster_column(text, name):
    rows = list(csv.reader(io.StringIO(text or "")))
    if not rows:
        return []
    return [["cluster"] + rows[0]] + [[name] + r for r in rows[1:]]


def _render_cli(result_dict):
    files, vms, fnd = {}, [], []
    clusters = []
    for c in result_dict.get("clusters") or []:
        extra = c.pop("_cli", None) or {}
        clusters.append(c)
        files[f"report-{c['name']}.html"] = extra.get("report.html") or _error_page(c)
        for acc, key in ((vms, "vms.csv"), (fnd, "findings.csv")):
            rows = _with_cluster_column(extra.get(key), c["name"])
            acc.extend(rows if not acc else rows[1:])
    doc = dict(result_dict, clusters=clusters)
    doc.pop("mode", None)
    out = io.StringIO()
    csv.writer(out).writerows(vms or [["cluster"]])
    files["vms.csv"] = out.getvalue()
    out = io.StringIO()
    csv.writer(out).writerows(fnd or [["cluster"]])
    files["findings.csv"] = out.getvalue()
    files["report.json"] = json.dumps(doc, indent=1, sort_keys=True)
    files["report.html"] = _index_page(clusters)
    return files


def _error_page(c):
    e = html.escape
    items = "".join(f"<li>{e(x.get('code', ''))}: {e(x.get('message', ''))}</li>" for x in c.get("errors") or [])
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{e(c['name'])}</title></head><body>"
            f"<h1>Cluster {e(c['name'])}</h1><p>Not read.</p><ul>{items}</ul></body></html>")


def _index_page(clusters):
    e = html.escape
    rows = "".join(f"<li>{e(c['name'])}: {len(c.get('vms') or [])} VMs, {len(c.get('findings') or [])} findings, "
                   f"{len(c.get('errors') or [])} errors</li>" for c in clusters)
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Harvester VM audit</title></head><body>"
            f"<h1>Harvester VM audit</h1><ul>{rows}</ul></body></html>")


# ---------------------------------------------------------------------------
# Résumé (méta et écran)
# ---------------------------------------------------------------------------

def cluster_state(c):
    """`error` : aucune VM lue et la liste des VMs non lue (ou cluster pas
    lu du tout) ; `partial` : lu avec des erreurs ; `ok` sinon."""
    errs = c.get("errors") or []
    if not errs:
        return "ok"
    if not c.get("vms"):
        # kubectl_missing : rien n'a pu être lu (2.11.3)
        if any(e.get("code") in CONSOLE_CODES or e.get("code") == "kubectl_missing" for e in errs):
            return "error"
        if any(e.get("code") in ("read_failed", "read_timeout") and e.get("kind") in (None, VM_KIND)
               for e in errs):
            return "error"
    return "partial"


def _cluster_summary(c, rule_ids):
    sev = {s: 0 for s in SEVERITIES}
    for f in c.get("findings") or []:
        if f.get("severity") in sev:
            sev[f["severity"]] += 1
    counts = c.get("counts") or {}
    na = sum(1 for r in rule_ids if not ((counts.get(r) or {}).get("pass") or (counts.get(r) or {}).get("finding")))
    out = {"name": c["name"], "source": c.get("source") or "", "harvester_version": c.get("harvester_version"),
           "vms": len(c.get("vms") or []), **sev, "not_evaluable": na, "state": cluster_state(c),
           "errors": [{k: v for k, v in e.items() if k in ("code", "message", "target", "kind")}
                      for e in c.get("errors") or []]}
    return out


def summary(result_dict):
    rule_ids = [r.get("id") for r in result_dict.get("rules") or [] if r.get("id")]
    if not rule_ids:
        rule_ids = sorted({r for c in result_dict.get("clusters") or [] for r in (c.get("counts") or {})})
    clusters = [_cluster_summary(c, rule_ids) for c in result_dict.get("clusters") or []]
    total = {"vms": sum(c["vms"] for c in clusters), **{s: sum(c[s] for c in clusters) for s in SEVERITIES},
             "errors": sum(len(c["errors"]) for c in clusters),
             "clusters_in_error": sum(1 for c in clusters if c["state"] == "error"),
             "clusters_partial": sum(1 for c in clusters if c["state"] == "partial")}
    return {"tool_version": result_dict.get("tool_version") or "", "generated_at": result_dict.get("generated_at") or "",
            "clusters": clusters, "total": total}


# ---------------------------------------------------------------------------
# Vérification préalable : règles non évaluables selon les sortes lisibles
# ---------------------------------------------------------------------------

# Sortes lues par la bibliothèque (harvester-reports sources/live.py,
# RESOURCES et SELECTORS) et règles qui en dépendent (rules/*.py, model.py,
# metrics.py, hosts.py), relevé du 04/12/2026 dans la roue publiée 0.8.0
# (76 règles : les 53 de la 0.7.0 et 23 règles d'hôtes, rules/host_rules.py).
# Une lecture refusée rend ces règles non évaluables, jamais conformes. Une
# règle Windows ne dépend des instances (VMI) que si elle en tire autre
# chose que la famille d'OS (le libellé harvesterhci.io/os suffit à la
# trouver). Relevés qui comptent :
# - VMI : état d'exécution (LiveMigratable, Paused, migrationState, mémoire
#   à chaud, image du lanceur, guestOSInfo, délai d'arrêt en vigueur) ;
# - KubeVirt : modèle de CPU et stratégie d'éviction par défaut, bande
#   passante de migration ;
# - Setting : overcommit-config, vm-migration-network, upgrade-config,
#   backup-target, storage-network, csi-driver-config, réglages de reprise,
#   additional-guest-memory-overhead-ratio (MIGRATION-BANDWIDTH vient de
#   KubeVirt seul, plus de Setting depuis la relecture de la 0.7.0) ;
# - PVC et StorageClass : disques suivis jusqu'à leur classe (les règles de
#   stockage les exigent toutes deux) ; volumes et réglages Longhorn :
#   facultatifs (Longhorn absent n'est pas une erreur) ;
# - VlanConfig : MTU des réseaux de cluster ; ClusterNetwork : relevé
#   seulement (montré dans le rapport, aucune règle) ;
# - pods du lanceur (kubevirt.io=virt-launcher) : contraintes de placement
#   (VM-MIGRATION-TARGETS) et pod où interroger l'agent (pilotes invités) ;
# - guestosinfo (sous-ressource, `get`) : fuseau de l'invité
#   (WIN-CLOCK-UTC), version de Windows quand la VMI ne la porte pas ;
# - pods/exec (`create` et `get`, par namespace de VMs) : pilotes invités
#   (DRIVER-MIX, DRIVER-OUTDATED), seulement si la collecte est demandée ;
# - 0.8.0, hôtes : Node (capacité, allouable, versions, libellés CPU de
#   KubeVirt), VMI et VM (charge des VMs en marche par hôte), LonghornNode
#   (disques Longhorn, facultatif), VlanStatus (liens montants par hôte,
#   facultatif : sans lui, les sélecteurs des VlanConfig ; seules HOST-MTU
#   et HOST-LINK s'en servent, et elles exigent node-exporter). NODE-HYGIENE
#   ne signale plus l'écart de noyau ou d'OS : c'est HOST-VERSION-SKEW.
KINDS = {"VirtualMachine": "virtualmachines.kubevirt.io",
         "VirtualMachineInstance": "virtualmachineinstances.kubevirt.io",
         "KubeVirt": "kubevirts.kubevirt.io",
         "Node": "nodes",
         "NetworkAttachmentDefinition": "network-attachment-definitions.k8s.cni.cncf.io",
         "Setting": "settings.harvesterhci.io",
         # 0.4.0
         "VirtualMachineInstanceMigration": "virtualmachineinstancemigrations.kubevirt.io",
         "PersistentVolumeClaim": "persistentvolumeclaims",
         "StorageClass": "storageclasses.storage.k8s.io",
         "VirtualMachineBackup": "virtualmachinebackups.harvesterhci.io",
         "LonghornVolume": "volumes.longhorn.io",
         "LonghornSetting": "settings.longhorn.io",
         "VlanConfig": "vlanconfigs.network.harvesterhci.io",
         "ClusterNetwork": "clusternetworks.network.harvesterhci.io",
         "LauncherPod": "pods",
         # 0.8.0 : analyse des hôtes
         "LonghornNode": "nodes.longhorn.io",
         "VlanStatus": "vlanstatuses.network.harvesterhci.io"}
# droits qui ne sont pas des listes : `get` de la sous-ressource guestosinfo
# (relevé des invités), `create` et `get` de pods/exec (pilotes invités)
GUEST_INFO = "GuestOSInfo"
GUEST_EXEC = "GuestExec"
# règles qui ne lisent pas les VMs (le cluster seul)
CLUSTER_RULES = ("NAD-CONTAINER-IF", "MIGRATION-BANDWIDTH", "MIGRATION-NETWORK", "NET-MTU-CONSISTENCY",
                 "CLUSTER-RESILIENCE-SETTINGS")
VM_RULES = ("HW-EMULATED-NIC", "HW-EMULATED-DISK", "WIN-HYPERV", "WIN-TIMERS", "NET-SINGLE-QUEUE",
            "CPU-LIMIT-EQ-VCPU", "DC-SIZING", "AGENT-MISSING", "LARGE-VM-PLACEMENT", "DC-ANTIAFFINITY",
            "DRIVER-MIX", "DRIVER-OUTDATED", "NODE-OVERCOMMIT",
            # 0.3.0
            "MIGRATION-SINGLE-STREAM", "PANIC-DEVICE", "DISK-CACHE-POLICY", "INVTSC-WINDOWS",
            "WIN-VBS-NESTED", "DC-RESTORE-ROLLBACK", "WIN-SHUTDOWN-GRACE", "WIN-RESERVED-MEMORY",
            # 0.4.0
            "VM-NOT-MIGRATABLE", "VM-MIGRATION-TARGETS", "CPU-MODEL-NOT-PORTABLE", "EVICTION-STRATEGY-NONE",
            "CLUSTER-N1-HEADROOM", "VMI-PAUSED-OR-ERROR", "MIGRATION-FAILURE-HISTORY",
            "UPGRADE-MIGRATION-FAILURE-POLICY", "VMI-OUTDATED-LAUNCHER", "VM-RESTART-REQUIRED",
            "WIN-MEMORY-HOTPLUG-NO-DRIVER", "WIN-SQL-SOCKET-LIMIT", "WIN-SQL-64LP-NUMA", "WIN-TPM-NOT-PERSISTENT",
            "WIN-LEFTOVER-DEVICES", "BACKUP-COVERAGE", "SNAPSHOT-ACCUMULATION", "LONGHORN-REDUNDANCY",
            "NO-STORAGE-NETWORK", "DISK-FILESYSTEM-MODE", "RUNSTRATEGY-HA-GAP", "NODE-HYGIENE",
            # 0.5.0, 0.7.0
            "WIN-CLOCK-UTC", "DRIVER-NOT-WHQL")
# 0.8.0 : règles d'hôtes lisibles par l'API seule (audit en direct)
HOST_LIVE_RULES = ("HOST-CPU-OVERCOMMIT", "HOST-MEM-OVERCOMMIT", "HOST-RESERVED-LOW", "LONGHORN-DISK-PRESSURE",
                   "HOST-CPU-MISMATCH", "HOST-VERSION-SKEW")
# 0.8.0 : règles d'hôtes qui lisent les fichiers d'hôtes d'un paquet de
# support (supportconfig, fichiers OEM, journal du noyau) ou les métriques
# node-exporter par Prometheus ; HOST-POWER-PROFILE, HOST-SWAP et HOST-NTP
# prennent l'un ou l'autre, HOST-MTU, HOST-LINK, HOST-BOND-DEGRADED et
# HOST-NIC-ERRORS node-exporter seul
HOST_OFFLINE_RULES = ("HOST-NUMA-FIT", "HOST-ISCSI-INITIATOR-DUP", "HOST-ISCSI-PATHS", "HOST-MULTIPATH-PROFILE",
                      "HOST-VENDOR-RULES-MISSING", "HOST-DISK-ERRORS", "HOST-DISK-SCHEDULER", "HOST-CLOCKSOURCE",
                      "HOST-THP-HUGEPAGES", "HOST-KERNEL-ERRORS", "HOST-POWER-PROFILE", "HOST-SWAP", "HOST-NTP",
                      "HOST-MTU", "HOST-LINK", "HOST-BOND-DEGRADED", "HOST-NIC-ERRORS")
# règles d'hôtes qui comptent la charge des VMs en marche
HOST_LOAD_RULES = ("HOST-CPU-OVERCOMMIT", "HOST-MEM-OVERCOMMIT")
DRIVER_RULES = ("DRIVER-MIX", "DRIVER-OUTDATED")
STORAGE_RULES = ("BACKUP-COVERAGE", "LONGHORN-REDUNDANCY", "NO-STORAGE-NETWORK", "DISK-FILESYSTEM-MODE")
KIND_RULES = {"VirtualMachine": VM_RULES + HOST_LOAD_RULES + ("HOST-CPU-MISMATCH",),
              "VirtualMachineInstance": ("AGENT-MISSING", "NODE-OVERCOMMIT", "WIN-VBS-NESTED", "WIN-SHUTDOWN-GRACE",
                                         "VM-NOT-MIGRATABLE", "VM-MIGRATION-TARGETS", "CLUSTER-N1-HEADROOM",
                                         "VMI-PAUSED-OR-ERROR", "MIGRATION-FAILURE-HISTORY",
                                         "UPGRADE-MIGRATION-FAILURE-POLICY", "VMI-OUTDATED-LAUNCHER",
                                         "WIN-MEMORY-HOTPLUG-NO-DRIVER", "WIN-CLOCK-UTC", "WIN-TPM-NOT-PERSISTENT")
              + DRIVER_RULES + HOST_LOAD_RULES,
              "KubeVirt": ("MIGRATION-BANDWIDTH", "WIN-VBS-NESTED", "CPU-MODEL-NOT-PORTABLE", "EVICTION-STRATEGY-NONE",
                           "VM-MIGRATION-TARGETS", "HOST-CPU-MISMATCH"),
              "Node": ("NODE-OVERCOMMIT", "VM-MIGRATION-TARGETS", "CPU-MODEL-NOT-PORTABLE", "CLUSTER-N1-HEADROOM",
                       "NODE-HYGIENE") + HOST_LIVE_RULES,
              "NetworkAttachmentDefinition": ("NAD-CONTAINER-IF", "NET-MTU-CONSISTENCY"),
              # revue 2.11.3 m-2 : HOST-CPU-OVERCOMMIT prend son seuil dans
              # overcommit-config et LONGHORN-DISK-PRESSURE dans
              # storage-minimal-available-percentage ; illisibles, la
              # bibliothèque retombe sur sa valeur par défaut sans le dire
              "Setting": ("NODE-OVERCOMMIT", "WIN-RESERVED-MEMORY", "MIGRATION-NETWORK",
                          "UPGRADE-MIGRATION-FAILURE-POLICY", "CLUSTER-RESILIENCE-SETTINGS", "BACKUP-COVERAGE",
                          "NO-STORAGE-NETWORK", "HOST-CPU-OVERCOMMIT"),
              "VirtualMachineInstanceMigration": ("MIGRATION-FAILURE-HISTORY",),
              "PersistentVolumeClaim": STORAGE_RULES,
              "StorageClass": STORAGE_RULES,
              "VirtualMachineBackup": ("BACKUP-COVERAGE", "SNAPSHOT-ACCUMULATION"),
              "LonghornVolume": ("LONGHORN-REDUNDANCY",),
              "LonghornSetting": ("LONGHORN-REDUNDANCY", "LONGHORN-DISK-PRESSURE"),
              "VlanConfig": ("NET-MTU-CONSISTENCY",),
              "ClusterNetwork": (),
              "LauncherPod": ("VM-MIGRATION-TARGETS",) + DRIVER_RULES,
              "LonghornNode": ("LONGHORN-DISK-PRESSURE",),
              "VlanStatus": (),
              GUEST_INFO: ("WIN-CLOCK-UTC", "WIN-VBS-NESTED", "WIN-TPM-NOT-PERSISTENT"),
              GUEST_EXEC: DRIVER_RULES}
# point 359 : pas d'adresse Prometheus en 2.11.0, ces règles ne sont jamais évaluées
METRIC_RULES = ("MET-CPU-THROTTLE", "MET-RX-DROPS", "MET-VCPU-DELAY")
# 2.11.2 : la signature des pilotes ne vient que d'un CSV de pilotes (script
# côté invité), que la console ne prend pas : jamais évaluée d'ici ; 2.11.3 :
# ni les règles d'hôtes hors ligne (la console audite en direct seulement,
# sans paquet de support ni Prometheus, point 373 B)
CONSOLE_NEVER = METRIC_RULES + ("DRIVER-NOT-WHQL",) + HOST_OFFLINE_RULES


def not_evaluable(can_list, guest=True, drivers=False):
    """Règles non évaluables d'après {sorte: lisible} (métriques comprises).
    `guest` : relevé des invités demandé (sinon les règles de guestosinfo
    sont non évaluables) ; `drivers` : collecte des pilotes invités demandée
    (sinon DRIVER-MIX et DRIVER-OUTDATED le sont). Une sorte absente du
    relevé ne compte pas ; GUEST_EXEC ne compte qu'avec `drivers`."""
    out = set(CONSOLE_NEVER)
    if not guest:
        out.update(KIND_RULES[GUEST_INFO])
    if not drivers:
        out.update(DRIVER_RULES)
    for kind, ok in (can_list or {}).items():
        if kind == GUEST_EXEC and not drivers:
            continue
        if not ok:
            out.update(KIND_RULES.get(kind, ()))
    return sorted(out)
