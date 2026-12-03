"""Clusters déclarés par la console elle-même (v1.78.0).

La configuration de l'opérateur (`/etc/harvester-ops/config.yaml`) est en
lecture seule pour le service packagé. Tout ce que la console écrit d'elle-
même vit dans son répertoire d'état (`/var/lib/harvester-ops` par défaut,
`HARVESTER_OPS_STATE_DIR` sinon) :

    <état>/clusters.d/<nom>.yaml     une déclaration par cluster (0600)
    <état>/kubeconfigs/<nom>.yaml    son kubeconfig (0600)
    <état>/ssh/<nom>_id              sa clé (+ .pub, _known_hosts)

Les chemins rangés dans ces déclarations sont RELATIFS au répertoire d'état
(`kubeconfigs/lab1.yaml`) et résolus au chargement : copier la configuration
et l'état vers un autre hôte, ou sous un autre chemin, suffit à déplacer la
console. Un chemin absolu donné par l'opérateur reste absolu.

Partagé par la console (web/app.py) et la ligne de commande (kube.py) ;
common.sh applique les mêmes règles pour les scripts bash.
"""

import contextlib
import fcntl
import os
import re
import time
from pathlib import Path

DEFAULT_STATE_DIR = "/var/lib/harvester-ops"
DECL_DIR = "clusters.d"
KUBECONFIG_DIR = "kubeconfigs"
SSH_DIR = "ssh"
# même règle que la déclaration d'un cluster (Settings > Clusters) : un nom
# qui commence par une lettre ou un chiffre ne remonte jamais d'un répertoire
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}$")


DEFAULT_LOG_DIR = "/var/log/harvester-ops"
DEFAULT_CONFIG = "/etc/harvester-ops/config.yaml"
_SETTINGS_CACHE = {}


def config_setting(key):
    """`settings.<key>` du fichier de configuration (`HARVESTER_OPS_CONFIG`),
    chemin rendu absolu (relatif : au répertoire du fichier), ou None.
    2.11.2 (point 370) : un outil lancé hors du paquet range son état et ses
    journaux là où la configuration le dit, comme les scripts bash
    (common.sh, hops_dirs_from_config). Lu avec yq ou PyYAML (kube.py),
    gardé en cache tant que le fichier ne change pas."""
    cfg = os.environ.get("HARVESTER_OPS_CONFIG") or DEFAULT_CONFIG
    try:
        st = os.stat(cfg)
    except OSError:
        return None
    sig = (cfg, st.st_mtime_ns, st.st_size, st.st_ino)
    if sig not in _SETTINGS_CACHE:
        import kube
        doc = kube._read_yaml(cfg)
        sets = (doc or {}).get("settings") if isinstance(doc, dict) else None
        _SETTINGS_CACHE.clear()
        _SETTINGS_CACHE[sig] = sets if isinstance(sets, dict) else {}
    v = _SETTINGS_CACHE[sig].get(key)
    if not isinstance(v, str) or not v.strip() or "\n" in v or "\0" in v:
        return None
    return os.path.join(os.path.dirname(os.path.abspath(cfg)), v.strip())


def state_dir(default=None):
    """Répertoire d'état de la console, toujours absolu : un chemin relatif
    donné par l'environnement le serait au répertoire courant du processus,
    qui diffère entre la console et les scripts qu'elle lance. Ordre :
    HARVESTER_OPS_STATE_DIR, `default` (la console), `settings.state_dir`
    de la configuration (2.11.2), /var/lib/harvester-ops."""
    return Path(os.path.abspath(str(os.environ.get("HARVESTER_OPS_STATE_DIR")
                                    or default or config_setting("state_dir") or DEFAULT_STATE_DIR)))


def log_dir():
    """Répertoire des journaux et des verrous de cluster (2.11.2) :
    HARVESTER_OPS_LOG_DIR, puis `settings.log_dir` de la configuration,
    puis /var/log/harvester-ops."""
    return Path(os.path.abspath(str(os.environ.get("HARVESTER_OPS_LOG_DIR")
                                    or config_setting("log_dir") or DEFAULT_LOG_DIR)))


def decl_path(state, name):
    """Fichier de déclaration d'un cluster, None pour un nom refusé."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        return None
    return Path(state) / DECL_DIR / f"{name}.yaml"


LOCK_NAME = ".lock"


@contextlib.contextmanager
def decl_lock(state, wait=10.0):
    """Verrou exclusif des déclarations de clusters entre processus
    (`<état>/clusters.d/.lock`, flock) : la console (CONFIG_LOCK de
    web/app.py) et harvester-folders.py relisent puis réécrivent la même
    déclaration ; sans lui, la seconde écriture efface la première.
    TimeoutError au-delà de `wait` secondes."""
    d = Path(state) / DECL_DIR
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(d / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise TimeoutError("another cluster declaration change is in progress: try again") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)                              # libère le verrou


_REF_PREFIXES = ("openbao:", "local:")


def _is_ref(v):
    """Référence du magasin de secrets (2.9.0) : jamais un chemin, ni
    résolue ni relativisée."""
    return isinstance(v, str) and v.startswith(_REF_PREFIXES)


def _map_paths(cluster, fn):
    out = dict(cluster)
    if isinstance(out.get("kubeconfig"), str) and out["kubeconfig"] and not _is_ref(out["kubeconfig"]):
        out["kubeconfig"] = fn(out["kubeconfig"])
    if isinstance(out.get("ssh"), dict):
        ssh = dict(out["ssh"])
        if isinstance(ssh.get("key"), str) and ssh["key"] and not _is_ref(ssh["key"]):
            ssh["key"] = fn(ssh["key"])
        out["ssh"] = ssh
    return out


def materialize(cluster, purpose="tool", identity=None):
    """2.9.0 : l'entrée d'un cluster dont le kubeconfig ou la clé SSH porte
    une référence du magasin de secrets, avec à la place un chemin de
    travail (copie tmpfs gardée le temps du processus). Une entrée sans
    référence est rendue telle quelle. Pour les outils de bin/ lancés seuls ;
    la console passe par `_cluster_kubeconfig_path`. `identity` (2.10.0) :
    identité de la lecture de la clé SSH (classe personnelle), service par
    défaut ; le kubeconfig reste lu par le service."""
    if not isinstance(cluster, dict):
        return cluster
    kc = cluster.get("kubeconfig")
    key = (cluster.get("ssh") or {}).get("key") if isinstance(cluster.get("ssh"), dict) else None
    if not (_is_ref(kc) or _is_ref(key)):
        return cluster
    import secret_store
    out = dict(cluster)
    if _is_ref(kc):
        out["kubeconfig"] = secret_store.path_of(kc, f"{purpose}-kubeconfig")
    if _is_ref(key):
        out["ssh"] = dict(out["ssh"], key=secret_store.path_of(key, f"{purpose}-ssh", identity=identity))
    return out


def resolve(cluster, state):
    """Chemins relatifs rendus absolus sous le répertoire d'état."""
    state = Path(state)
    return _map_paths(cluster, lambda p: p if os.path.isabs(p) else str(state / p))


def relativize(cluster, state):
    """Chemins situés sous le répertoire d'état rendus relatifs à lui ; les
    autres (donnés par l'opérateur ailleurs) restent tels quels."""
    base = os.path.abspath(str(state))

    def rel(p):
        if not os.path.isabs(p):
            return p
        ap = os.path.abspath(p)
        if ap == base or not ap.startswith(base + os.sep):
            return p
        return Path(os.path.relpath(ap, base)).as_posix()
    return _map_paths(cluster, rel)


def check_decl(doc, path):
    """Raison du refus d'un fichier de déclaration, None s'il est bon."""
    if not isinstance(doc, dict):
        return "not a mapping"
    name = doc.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        return "invalid or missing name"
    if name != Path(path).stem:
        return f"name '{name}' does not match the file name"
    if not isinstance(doc.get("nodes", []), list):
        return "nodes must be a list"
    # 2.0.0 : dossier de l'hôte (facultatif), écrit par harvester-folders.py
    if doc.get("folder") is not None:
        import folders
        why = folders.check_path(doc["folder"])
        if why:
            return f"folder: {why}"
    return None


def decl_files(state):
    """Fichiers de déclaration présents, triés."""
    d = Path(state) / DECL_DIR
    try:
        return sorted(p for p in d.glob("*.yaml") if p.is_file())
    except OSError:
        return []


def merge(config_clusters, decls, state, warn=None):
    """Clusters de config.yaml suivis de ceux de la console. `decls` :
    [(chemin, document lu ou None)]. Un nom déjà dans config.yaml l'emporte ;
    un fichier illisible ou invalide est ignoré, jamais fatal."""
    warn = warn or (lambda msg: None)
    out = list(config_clusters or [])
    seen = {c.get("name") for c in out if isinstance(c, dict)}
    for path, doc in decls:
        why = check_decl(doc, path)
        if why:
            warn(f"cluster declaration {Path(path).name} ignored: {why}")
            continue
        if doc["name"] in seen:
            warn(f"cluster declaration {Path(path).name} ignored: "
                 f"'{doc['name']}' is declared in config.yaml")
            continue
        seen.add(doc["name"])
        out.append(resolve(doc, state))
    return out
