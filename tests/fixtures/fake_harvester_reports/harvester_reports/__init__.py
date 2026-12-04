"""Faux harvester-reports pour les tests de la console (2.11.0).

Reproduit EXACTEMENT l'API 0.2.0 confirmée par le mainteneur (plan
docs/design/2026-11-30-rapports-2110-plan.md, section « API de
harvester-reports 0.2.0 ») : audit, merge, render_html, render_csv,
render_json, AuditResult (to_dict / from_dict, schema_version 1, lecture du
report.json de 0.1.0), ClusterAudit, HarvesterReportsError > SourceError,
ConfigError ; progress(step, message) avec read, model, metrics, rules, done ;
2.11.2 : `collect_guest_drivers` et l'étape « drivers » de la 0.7.0, et
drivers.csv dans render_csv (0.6.0) ; 2.11.3 : comme la 0.8.0, kubeconfig et
bundle ensemble (état en direct, fichiers d'hôtes du paquet ; scénario lu
dans le kubeconfig, source `live`) et hosts.csv dans render_csv ;
erreurs partielles {"code", "message", "kind"?, "target"?} aux codes stables.

Strict comme la roue 0.2.0 publiée (revue 2.11.0 I-4/M-8, relu dans
harvester_reports/api.py et errors.py du dépôt de la bibliothèque, commit
« Release 0.2.0 ») : `code` d'une exception facultatif (None le plus souvent),
kubeconfig absent = ConfigError, `from_dict` qui valide le catalogue des
règles (id, severity, title) et normalise les erreurs, ConfigError
« malformed report » pour tout TypeError, KeyError, ValueError.

Le scénario d'un cluster est lu dans le kubeconfig (ou le paquet) remis : un
objet JSON {"fake": {...}} ; tout autre contenu donne deux VMs saines.
    vms        : nombre de VMs (défaut 2)
    findings   : [[règle, sévérité, cible, détail], ...]
    errors     : [{"code", "message", "kind"?, "target"?}, ...]
    raise      : "SourceError" | "HarvesterReportsError" | "RuntimeError" | "ConfigError"
    raise_code : code porté par l'exception (comme sources/live.py de la 0.2.0 ;
                 sans lui, aucun code, comme api.py pour un paquet illisible)
    version    : version de Harvester (défaut v1.9.1)
    sleep      : secondes d'attente pendant la lecture (annulation, délai)
    log        : fichier où ajouter une ligne JSON par appel (arguments vus)
"""
import copy
import csv
import datetime
import html
import io
import json
import os
import re
import time
import warnings
from dataclasses import dataclass, field
from typing import List, Optional

__version__ = "0.2.0"
SCHEMA_VERSION = 1
ERROR_CODES = ("kubectl_missing", "read_failed", "read_timeout", "guest_info_failed", "bundle_no_yamls",
               "bundle_file_unreadable", "vm_parse_failed", "metrics_failed", "metrics_timeout")
RULES = [
    {"id": "VM-EMULATED-NIC", "severity": "warning", "title": "Emulated NIC model", "scope": "vm",
     "restart": True, "references": ["https://docs.harvesterhci.io/"], "rationale": "", "fix": ""},
    {"id": "WIN-HYPERV", "severity": "critical", "title": "Windows without Hyper-V enlightenments",
     "scope": "vm", "restart": True, "references": [], "rationale": "", "fix": ""},
    {"id": "VM-AGENT", "severity": "info", "title": "Guest agent not connected", "scope": "vm",
     "restart": False, "references": [], "rationale": "", "fix": ""},
    {"id": "MET-CPU-THROTTLE", "severity": "warning", "title": "CPU throttling", "scope": "vm",
     "restart": False, "references": [], "rationale": "", "fix": ""},
]


class HarvesterReportsError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class SourceError(HarvesterReportsError):
    pass


class ConfigError(HarvesterReportsError, ValueError):
    pass


@dataclass
class ClusterAudit:
    name: str
    source: str
    harvester_version: Optional[str]
    vms: list = field(default_factory=list)
    cluster: object = None
    findings: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    errors: List[dict] = field(default_factory=list)


def _cluster_dict(c):
    return {"name": c.name, "source": c.source, "harvester_version": c.harvester_version,
            "vms": copy.deepcopy(c.vms), "cluster": copy.deepcopy(c.cluster or {}),
            "findings": copy.deepcopy(c.findings), "counts": copy.deepcopy(c.counts),
            "errors": copy.deepcopy(c.errors)}


@dataclass
class AuditResult:
    tool_version: str
    generated_at: str
    rules: List[dict] = field(default_factory=list)
    clusters: List[ClusterAudit] = field(default_factory=list)

    def to_dict(self):
        return {"schema_version": SCHEMA_VERSION, "tool_version": self.tool_version,
                "generated_at": self.generated_at, "rules": copy.deepcopy(self.rules),
                "clusters": [_cluster_dict(c) for c in self.clusters]}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise ConfigError("not a harvester-reports report: expected a JSON object")
        if "schema_version" not in d:
            if "meta" in d and "vms" in d:
                meta = d.get("meta") or {}
                facts = d.get("cluster") or {}
                errs = [e if isinstance(e, dict) else {"code": "read_failed", "message": str(e)}
                        for e in facts.get("errors") or []]
                return cls(meta.get("version", ""), meta.get("generated", ""), copy.deepcopy(RULES),
                           [ClusterAudit(meta.get("cluster") or "cluster", meta.get("source", ""),
                                         facts.get("version"), list(d.get("vms") or []), facts,
                                         list(d.get("findings") or []), dict(d.get("counts") or {}), errs)])
            raise ConfigError("not a harvester-reports report: no schema_version")
        v = d["schema_version"]
        if not isinstance(v, int) or isinstance(v, bool) or v != SCHEMA_VERSION:
            raise ConfigError("unsupported report schema_version %r (this version reads %d)" % (v, SCHEMA_VERSION))
        try:
            rules = [_validate_rule(r) for r in d.get("rules") or []]
            clusters = [ClusterAudit(c["name"], c.get("source", ""), c.get("harvester_version"),
                                     [dict(v) for v in c.get("vms") or []], dict(c.get("cluster") or {}),
                                     [dict(f) for f in c.get("findings") or []], dict(c.get("counts") or {}),
                                     [_normalise_error(e) for e in c.get("errors") or []])
                        for c in d.get("clusters") or []]
        except (TypeError, AttributeError, KeyError, ValueError) as exc:
            raise ConfigError("malformed report: %s" % exc)
        return cls(d.get("tool_version", ""), d.get("generated_at", ""), rules, clusters)


def _validate_rule(r):
    if not isinstance(r, dict):
        raise ValueError("a rule must be a mapping, got %s" % type(r).__name__)
    missing = [k for k in ("id", "severity", "title") if k not in r]
    if missing:
        raise ValueError("rule missing required key(s): %s" % ", ".join(missing))
    if r["severity"] not in ("critical", "warning", "info"):
        raise ValueError("rule %r has an invalid severity: %r" % (r.get("id"), r["severity"]))
    return dict(r)


def _normalise_error(err):
    """Comme la 0.2.0 : une erreur {code, message} est gardée telle quelle
    (code de la console compris) ; une chaîne devient read_failed."""
    if isinstance(err, dict) and "code" in err and "message" in err:
        return dict(err)
    text = str(err.get("message", err) if isinstance(err, dict) else err)
    return {"code": "read_failed", "message": text}


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scenario(path):
    try:
        with open(os.fspath(path), encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return (doc.get("fake") or {}) if isinstance(doc, dict) else {}


_CONFIG_KEYS = ("dc_min_memory_gib", "dc_min_vcpu", "dc_name_patterns", "large_vm_memory_gib", "large_vm_vcpu",
                "metrics_rx_drops_warn", "metrics_throttle_warn", "metrics_vcpu_delay_warn", "multiqueue_min_vcpu",
                "node_memory_ratio_warn", "node_vcpu_ratio_warn", "vmdp_latest")


def audit(kubeconfig=None, bundle=None, cluster_name=None, config=None, context=None, guest=True,
          drivers_csv=None, prometheus_url=None, prometheus_token=None, window="24h",
          progress=None, timeout=60, collect_guest_drivers=False):
    if kubeconfig is None and bundle is None:                   # 0.8.0 : l'un, l'autre ou les deux
        raise ConfigError("give a kubeconfig, a bundle, or both")
    if collect_guest_drivers and kubeconfig is None:            # comme la 0.8.0
        raise ConfigError("guest driver collection needs a live cluster (kubeconfig)")
    notify = progress or (lambda step, message: None)
    if isinstance(config, (str, os.PathLike)):
        try:
            with open(os.fspath(config), encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise ConfigError("cannot read config: %s" % (exc.strerror or type(exc).__name__))
        if "invalid" in text:
            raise ConfigError("invalid threshold in config")
        # comme la 0.2.0 publiée (config.merge_config) : clé inconnue = UserWarning
        unknown = sorted(set(re.findall(r"^([A-Za-z_][\w-]*):", text, re.M)) - set(_CONFIG_KEYS))
        if unknown:
            warnings.warn("%s: unknown config key(s): %s" % (os.fspath(config), ", ".join(unknown)), UserWarning,
                          stacklevel=2)
    if kubeconfig is not None and not os.path.isfile(os.fspath(kubeconfig)):
        raise ConfigError("kubeconfig not found: %s" % os.fspath(kubeconfig))
    sc = _scenario(kubeconfig if kubeconfig is not None else bundle)
    if sc.get("log"):
        with open(sc["log"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kubeconfig": None if kubeconfig is None else os.fspath(kubeconfig),
                                 "bundle": None if bundle is None else os.fspath(bundle),
                                 "cluster_name": cluster_name, "guest": guest, "timeout": timeout,
                                 "config": None if config is None else str(config),
                                 "collect_guest_drivers": collect_guest_drivers,
                                 "env_kubeconfig": os.environ.get("KUBECONFIG")}) + "\n")
    notify("read", "reading support bundle" if bundle is not None else "reading the cluster through kubectl")
    if sc.get("sleep"):
        time.sleep(float(sc["sleep"]))
    if collect_guest_drivers:                                   # 0.7.0 : étape « drivers »
        notify("drivers", "guest drivers: 1/1")
    exc = sc.get("raise")
    if exc:
        cls = {"SourceError": SourceError, "HarvesterReportsError": HarvesterReportsError,
               "ConfigError": ConfigError}.get(exc, RuntimeError)
        if cls is RuntimeError:
            raise RuntimeError("boom /secret/path/kubeconfig token-abc")
        raise cls("boom /secret/path/kubeconfig token-abc", code=sc.get("raise_code"))
    n = int(sc.get("vms", 2))
    vms = [{"namespace": "default", "name": "vm-%d" % i, "os_family": "linux", "running": True}
           for i in range(n)]
    notify("model", "normalising %d VM objects" % n)
    if prometheus_url:
        notify("metrics", "querying Prometheus")
    notify("rules", "running the rules on %d VMs" % n)
    findings = [{"rule_id": f[0], "severity": f[1], "target": f[2], "detail": f[3]}
                for f in sc.get("findings") or []]
    counts = {}
    for r in RULES:
        if r["id"].startswith("MET-") or not n:
            counts[r["id"]] = {"pass": 0, "finding": 0, "na": max(n, 1)}
        else:
            k = sum(1 for f in findings if f["rule_id"] == r["id"])
            counts[r["id"]] = {"pass": n - k, "finding": k, "na": 0}
    c = ClusterAudit(cluster_name or "cluster", "live" if kubeconfig is not None else "bundle",
                     sc.get("version", "v1.9.1"), vms, {"version": sc.get("version", "v1.9.1")}, findings, counts,
                     [dict(e) for e in sc.get("errors") or []])
    notify("done", "%d VMs, %d findings" % (n, len(findings)))
    return AuditResult(__version__, _now(), copy.deepcopy(RULES), [c])


def merge(results):
    clusters, stamps, seen = [], [], set()
    for r in results:
        stamps.append(r.generated_at)
        for c in r.clusters:
            if c.name in seen:
                raise ConfigError("duplicate cluster name in merge: %s" % c.name)
            seen.add(c.name)
            clusters.append(copy.deepcopy(c))
    if not stamps:
        raise ConfigError("nothing to merge")
    return AuditResult(__version__, max(stamps), copy.deepcopy(RULES), clusters)


def render_html(result):
    e = lambda s: html.escape(str(s), quote=True)  # noqa: E731
    parts = ["<!DOCTYPE html><html><head><meta charset='utf-8'><title>Harvester VM audit</title>"
             "<style>body{font-family:sans-serif}</style></head><body><h1>Harvester VM audit</h1>"]
    for c in result.clusters:
        parts.append("<section class='cluster'><h2>Cluster %s</h2><div>%d VMs</div>" % (e(c.name), len(c.vms)))
        if c.errors:
            parts.append("<details open><summary>Data not collected (%d)</summary><ul>%s</ul></details>"
                         % (len(c.errors), "".join("<li>%s</li>" % e(x.get("message", "")) for x in c.errors)))
        parts.append("</section>")
    parts.append("<p><a href='https://docs.harvesterhci.io/'>Harvester documentation</a></p></body></html>")
    return "".join(parts)


def _safe(v):
    t = str(v)
    return "'" + t if t[:1] in ("=", "+", "-", "@") else t


def render_csv(result):
    vms, fnd = io.StringIO(), io.StringIO()
    w = csv.writer(vms)
    w.writerow(["cluster", "namespace", "name", "os_family", "running"])
    for c in result.clusters:
        for v in c.vms:
            w.writerow([_safe(c.name), _safe(v.get("namespace")), _safe(v.get("name")), v.get("os_family"),
                        v.get("running")])
    w = csv.writer(fnd)
    w.writerow(["cluster", "rule_id", "severity", "target", "detail"])
    for c in result.clusters:
        for f in c.findings:
            w.writerow([_safe(c.name), f["rule_id"], f["severity"], _safe(f["target"]), _safe(f["detail"])])
    drv = io.StringIO()
    csv.writer(drv).writerow(["cluster", "namespace", "vm", "driver_name", "driver_version", "driver_date",
                              "vendor_id", "device_id", "source", "signature"])
    # 0.6.0 : drivers.csv (en-tête seul ici, aucune VM n'a de pilote)
    # 0.8.0 : hosts.csv (une ligne par hôte du relevé, colonnes réduites ici)
    hst = io.StringIO()
    w = csv.writer(hst)
    w.writerow(["cluster", "name"])
    for c in result.clusters:
        for h in (c.cluster or {}).get("hosts") or [] if isinstance(c.cluster, dict) else []:
            w.writerow([c.name, h.get("name", "")])
    return {"vms.csv": vms.getvalue(), "findings.csv": fnd.getvalue(), "drivers.csv": drv.getvalue(),
            "hosts.csv": hst.getvalue()}


def render_json(result):
    return json.dumps(result.to_dict(), indent=1, sort_keys=True)


__all__ = ["__version__", "audit", "merge", "render_html", "render_csv", "render_json", "AuditResult",
           "ClusterAudit", "HarvesterReportsError", "SourceError", "ConfigError"]
