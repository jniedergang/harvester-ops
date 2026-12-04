"""harvester-ops : rangement des rapports d'audit (2.11.0).

    <état>/reports/                 0700
    <état>/reports/.lock            verrou fcntl (console et outil)
    <état>/reports/ar-<12 hex>/     0700 : meta.json, report.json, report.html,
                                    vms.csv, findings.csv (0600)
    <état>/reports-settings.json    réglages, relus à chaque lancement (à chaud)

Écriture : `.ar-<id>.part/` rempli fichier par fichier, puis renommé : un
lecteur voit tout ou rien. Rétention par portée (ensemble trié des noms de
clusters), plafond global. Visibilité : l'auteur et les administrateurs ;
pour tout autre compte un rapport n'existe pas (None, jamais un refus).
Bibliothèque standard seulement.
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path

import kvm_decl

log = logging.getLogger("harvester-ops.reports")

DIR = "reports"
SETTINGS = "reports-settings.json"
ID_RE = re.compile(r"^ar-[0-9a-f]{12}$")
FILES = ("report.html", "report.json", "vms.csv", "findings.csv", "drivers.csv", "hosts.csv")
CLI_HTML_RE = re.compile(r"^report-[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}\.html$")
MAX_BYTES = 64 * 1024 * 1024
PART_MAX_AGE_S = 3600
DEFAULTS = {"retention_per_scope": 20, "max_reports": 200, "max_running_per_person": 1, "max_running": 3,
            "kubectl_timeout_s": 60, "run_timeout_min": 30, "guest_default": True}
BOUNDS = {"retention_per_scope": (1, 100), "max_reports": (20, 1000), "max_running_per_person": (1, 3),
          "max_running": (1, 10), "kubectl_timeout_s": (10, 300), "run_timeout_min": (5, 240)}


class ReportTooLarge(Exception):
    """Rapport de plus de MAX_BYTES : non rangé (`report_too_large`)."""


def root(state):
    return Path(state) / DIR


def _ensure(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


@contextlib.contextmanager
def locked(state):
    d = _ensure(root(state))
    fd = os.open(str(d / ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield d
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def new_id():
    return "ar-" + secrets.token_hex(6)


def scope_of(cluster_names):
    scope = ",".join(sorted(set(cluster_names)))
    return scope, hashlib.sha256(scope.encode()).hexdigest()[:12]


def settings(state):
    """Réglages bornés : fichier absent -> défauts ; valeur hors bornes ->
    défaut et avertissement au journal."""
    out = dict(DEFAULTS)
    try:
        raw = json.loads((Path(state) / SETTINGS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return out
    except (OSError, ValueError) as e:
        log.warning("%s unreadable (%s): defaults used", SETTINGS, type(e).__name__)
        return out
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k not in DEFAULTS:
            continue
        if k == "guest_default":
            if isinstance(v, bool):
                out[k] = v
            else:
                log.warning("%s: %s must be true or false: default kept", SETTINGS, k)
            continue
        lo, hi = BOUNDS[k]
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            out[k] = v
        else:
            log.warning("%s: %s out of bounds (%s to %s): default %s kept", SETTINGS, k, lo, hi, DEFAULTS[k])
    return out


def _clean_parts(d, now=None):
    """Sous le verrou : `.part` de plus d'une heure, et tout `.del` (reste
    d'une suppression interrompue : le renommage et l'effacement se font
    sous ce même verrou, revue 2.11.0 M-12)."""
    now = time.time() if now is None else now
    for p in d.glob(".ar-*.part"):
        try:
            if now - p.lstat().st_mtime > PART_MAX_AGE_S:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass
    for p in d.glob(".ar-*.del"):
        if not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                p.unlink()
            except OSError:
                pass


def exists(state, report_id):
    """Vrai si l'id est déjà employé (rapport rangé ou en cours de rangement)."""
    d = root(state)
    return ID_RE.match(report_id or "") is not None and (
        os.path.lexists(d / report_id) or os.path.lexists(d / f".{report_id}.part"))


def save(state, report_id, files, meta, now=None):
    """Range un rapport (atomique). `files` : {nom: texte}. Rend son chemin."""
    if not ID_RE.match(report_id):
        raise ValueError("invalid report id")
    for name in files:
        if name not in FILES and not CLI_HTML_RE.match(name):
            raise ValueError(f"unexpected report file: {name}")
    blobs = {k: (v.encode("utf-8") if isinstance(v, str) else bytes(v)) for k, v in files.items()}
    meta = dict(meta, id=report_id, files=sorted(blobs))
    size = sum(len(b) for b in blobs.values())
    meta["size"] = size
    meta_blob = json.dumps(meta, indent=1, sort_keys=True).encode()
    if size + len(meta_blob) > MAX_BYTES:
        raise ReportTooLarge(f"report of {size} bytes is over {MAX_BYTES}")
    with locked(state) as d:
        _clean_parts(d, now)
        final = d / report_id
        if final.exists():
            raise FileExistsError("report id already used")
        part = d / f".{report_id}.part"
        shutil.rmtree(part, ignore_errors=True)
        _ensure(part)
        try:
            for name, blob in blobs.items():
                kvm_decl.write_private(part / name, blob)
            kvm_decl.write_private(part / "meta.json", meta_blob)
            os.rename(part, final)
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
    return final


def discard_part(state, report_id):
    """Efface le `.part` d'un rangement interrompu (action annulée)."""
    if ID_RE.match(report_id or ""):
        shutil.rmtree(root(state) / f".{report_id}.part", ignore_errors=True)


def _read_meta(d):
    try:
        fd = os.open(str(d / "meta.json"), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            meta = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _all(state):
    d = root(state)
    out = []
    if not d.is_dir():
        return out
    for p in d.iterdir():
        if not ID_RE.match(p.name) or p.is_symlink() or not p.is_dir():
            continue
        meta = _read_meta(p)
        if meta is not None and meta.get("id") == p.name:
            out.append(meta)
    out.sort(key=lambda m: (m.get("created_at") or "", m["id"]), reverse=True)
    return out


def _evictable(keep, new):
    """Rapports que le plafond global peut retirer pour faire place à `new`
    (méta du rapport qui vient d'être rangé, ou None) : jamais `new` ; pour
    l'audit d'une personne qui n'est pas administratrice, seulement les
    siens (revue 2.11.0 I-3 : un lecteur ne fait jamais disparaître les
    rapports d'autrui) ; sinon tous."""
    new_id = (new or {}).get("id")
    pool = [m for m in keep if m["id"] != new_id]
    if new and new.get("role") != "admin":
        pool = [m for m in pool if m.get("author") == new.get("author")]
    return pool


def apply_retention(state, conf=None, new=None):
    """Garde `retention_per_scope` rapports par (auteur, portée), puis
    `max_reports` au total : le plafond retire d'abord chez l'auteur le plus
    prolifique (à égalité, le rapport le plus ancien), jamais `new`, et pour
    l'audit d'un lecteur seulement ses propres rapports (au-delà du plafond
    s'il n'a rien d'autre, signalé au journal). Le plus ancien part d'abord.
    La suppression explicite reste à l'administrateur (`delete`). Rend les
    ids retirés."""
    conf = conf or settings(state)
    removed = []
    with locked(state) as d:
        _clean_parts(d)
        metas = _all(state)                     # plus récent d'abord
        # le rapport qui vient d'être rangé compte en premier : même seconde
        # de création que les précédents, il ne doit pas en garder un de trop
        metas.sort(key=lambda m: m["id"] != (new or {}).get("id"))
        per = {}
        keep = []
        for m in metas:
            key = (m.get("author"), m.get("scope_id"))
            n = per.get(key, 0)
            if n >= conf["retention_per_scope"] and m["id"] != (new or {}).get("id"):
                removed.append(m["id"])
            else:
                per[key] = n + 1
                keep.append(m)
        while len(keep) > conf["max_reports"]:
            pool = _evictable(keep, new)
            if not pool:
                log.warning("%d reports kept, over the limit of %d: the audit of %s removes none of "
                            "another person's reports", len(keep), conf["max_reports"], (new or {}).get("author"))
                break
            counts = {}
            for m in pool:
                counts[m.get("author")] = counts.get(m.get("author"), 0) + 1
            oldest = {}
            for m in reversed(pool):            # plus ancien d'abord
                oldest.setdefault(m.get("author"), m)
            author = max(counts, key=lambda a: (counts[a], keep.index(oldest[a])))   # keep : récent d'abord
            victim = oldest[author]
            keep.remove(victim)
            removed.append(victim["id"])
        for rid in removed:
            _remove(d, rid)
    return removed


def _remove(d, report_id):
    p = d / report_id
    if not p.is_dir() or p.is_symlink():
        return False
    trash = d / f".{report_id}.del"
    os.rename(p, trash)
    shutil.rmtree(trash, ignore_errors=True)
    return True


def visible(meta, viewer, is_admin):
    return bool(meta) and (is_admin or (viewer and meta.get("author") == viewer))


def list_reports(state, viewer, is_admin, scope_id=None):
    return [m for m in _all(state) if visible(m, viewer, is_admin)
            and (scope_id is None or m.get("scope_id") == scope_id)]


def get(state, report_id, viewer, is_admin):
    if not ID_RE.match(report_id or ""):
        return None
    p = root(state) / report_id
    if p.is_symlink() or not p.is_dir():
        return None
    meta = _read_meta(p)
    if meta is None or meta.get("id") != report_id or not visible(meta, viewer, is_admin):
        return None
    return meta


def path(state, report_id, filename, viewer, is_admin):
    """Chemin d'un fichier du rapport (liste fermée, fichier ordinaire, pas
    de lien symbolique), ou None."""
    meta = get(state, report_id, viewer, is_admin)
    if meta is None:
        return None
    if filename not in FILES and not (CLI_HTML_RE.match(filename or "") and filename in (meta.get("files") or [])):
        return None
    p = root(state) / report_id / filename
    try:
        st = os.lstat(p)
    except OSError:
        return None
    return p if stat.S_ISREG(st.st_mode) else None


def read_bytes(state, report_id, filename, viewer, is_admin):
    """Contenu d'un fichier du rapport, ouvert sans suivre de lien."""
    p = path(state, report_id, filename, viewer, is_admin)
    if p is None:
        return None
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        return f.read()


def delete(state, report_id):
    if not ID_RE.match(report_id or ""):
        return False
    with locked(state) as d:
        return _remove(d, report_id)


# `list` de l'interface de la tâche 3 (nom gardé pour les appelants)
list = list_reports  # noqa: A001
