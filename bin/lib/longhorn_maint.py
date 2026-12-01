"""Marqueur de maintenance Longhorn laissé par un arrêt de cluster (2.11.1).

`harvester-shutdown.sh` met `concurrent-replica-rebuild-per-node-limit` à 0
(plus aucune reconstruction de réplique pendant l'arrêt) et `harvester-
startup.sh` doit le rétablir. Après un démarrage à froid, le webhook de
Longhorn peut mettre 20 à 25 minutes à répondre (vécu sur harv1 le
01/12/2026, et déjà le 09/09/2026) : le démarrage abandonnait, et le cluster
tournait sans reconstruction jusqu'à ce qu'une personne la rétablisse.

Le marqueur garde ce que l'arrêt a trouvé, pour que le rétablissement (au
démarrage, ou plus tard par la console) remette CETTE valeur et pas une
constante :

    <état>/longhorn-maintenance/<cluster>.json   (0600, écrit d'un coup)
    {"cluster": ..., "setting": ..., "previous_value": "5" | null,
     "set_maintenance": true, "set_at": "2026-12-01T19:40:12Z", "origin": "shutdown"}

`previous_value` null : valeur d'avant inconnue (illisible à l'arrêt, ou
marqueur posé par un démarrage qui a trouvé 0 sans marqueur), on remet
DEFAULT_VALUE. Partagé par les scripts bash (ligne de commande ci-dessous)
et la console (import).
"""

import argparse
import calendar
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_fs as sf  # noqa: E402

SETTING = "concurrent-replica-rebuild-per-node-limit"
# Valeur par défaut de Longhorn pour ce réglage, et celle que remettait le
# démarrage avant la 2.11.1 : utilisée quand la valeur d'avant est inconnue.
DEFAULT_VALUE = "5"
MARKER_DIR = "longhorn-maintenance"
MARKER_LIMIT = 64 * 1024
# même règle que les déclarations de cluster (cluster_decl.NAME_RE)
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}$")
_COUNT_RE = re.compile(r"^[1-9][0-9]{0,5}$")
_DIGITS_RE = re.compile(r"^[0-9]{1,6}$")
_ENGINE_RE = re.compile(r"^[a-z0-9]{1,8}$")


def _check(cluster):
    if not isinstance(cluster, str) or not NAME_RE.match(cluster):
        raise ValueError(f"invalid cluster name: {cluster!r}")
    return f"{cluster}.json"


def marker_path(state, cluster):
    """Chemin du marqueur d'un cluster (affichage) ; ValueError pour un nom
    refusé (jamais de remontée de répertoire). Les lectures et écritures ne
    passent jamais par ce chemin : voir write/read/clear."""
    return Path(state) / MARKER_DIR / _check(cluster)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def parse_time(value):
    """Instant UTC (secondes) d'un horodatage `AAAA-MM-JJTHH:MM:SSZ` (celui
    du marqueur, ou celui de Kubernetes, fractions de seconde comprises), ou
    None."""
    if not isinstance(value, str):
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z$", value.strip())
    if not m:
        return None
    try:
        return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def valid_previous(value):
    """La valeur d'avant sous une forme sûre à remettre, ou None (inconnue) :
    un entier de 1 à 999999, ou un réglage par moteur en JSON (`{"v1":"5",
    "v2":"5"}`) aux valeurs entières dont le moteur v1 n'est pas 0. Jamais 0 :
    remettre 0 laisserait la reconstruction coupée."""
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip()
    if _COUNT_RE.match(s):
        return s
    if len(s) > 512 or not s.startswith("{"):
        return None
    try:
        parsed = json.loads(s)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or not parsed:
        return None
    out = {}
    for k, v in parsed.items():
        if not _ENGINE_RE.match(str(k)) or isinstance(v, bool) or not isinstance(v, (str, int)):
            return None
        if not _DIGITS_RE.match(str(v).strip()):
            return None
        out[str(k)] = str(int(str(v).strip()))
    if all(v == "0" for v in out.values()) or out.get("v1") == "0":
        return None
    return json.dumps(out, sort_keys=True, separators=(",", ":"))


def _owner(base):
    """Lancé par root (arrêt en ligne de commande sur l'hôte), ce que root
    crée prend le propriétaire du répertoire d'état, lu sur son descripteur :
    la console, qui tourne sous son propre compte dans le conteneur, doit
    pouvoir lire et effacer le marqueur. None pour un autre compte."""
    if os.geteuid() != 0:
        return None
    st = os.fstat(base.fd)
    return st.st_uid, st.st_gid


def write(state, cluster, previous, set_maintenance=True, origin="shutdown", now=None):
    """Écrit le marqueur d'un coup, sans jamais suivre de lien (safe_fs) :
    répertoire tenu par son descripteur, fichier neuf 0600 (O_EXCL,
    O_NOFOLLOW) qui reçoit droits et propriétaire sur son descripteur, puis
    rename(2) qui remplace un lien sans le suivre. Un lecteur voit l'ancien
    ou le nouveau, jamais un morceau. `previous` : la valeur lue, gardée si
    elle est sûre à remettre (valid_previous), sinon inconnue. Rend le
    contenu."""
    name = _check(cluster)
    data = {"cluster": cluster, "setting": SETTING, "previous_value": valid_previous(previous),
            "set_maintenance": bool(set_maintenance),
            "set_at": _iso(time.time() if now is None else now), "origin": origin}
    with sf.SafeDir.open_base(state, create_mode=0o750) as base:
        owner = _owner(base)
        with base.makedirs(MARKER_DIR, 0o700, owner, replace=True) as d:
            d.write(name, json.dumps(data).encode(), 0o600, owner)
    return data


def _corrupt(cluster):
    return {"cluster": cluster, "previous_value": None, "set_maintenance": True,
            "set_at": None, "origin": None, "corrupt": True}


def read(state, cluster):
    """Le marqueur, ou None s'il n'existe pas. Ce qui n'est pas un fichier
    ordinaire à un seul lien (lien, tube, lien physique, répertoire), un
    fichier trop gros, illisible ou abîmé compte comme un marqueur à valeur
    inconnue (un arrêt a bien mis le réglage à 0) : on ne l'oublie pas en
    silence, et on ne lit jamais au travers."""
    name = _check(cluster)
    try:
        base = sf.SafeDir.open_base(state)
    except OSError:
        return None                    # pas de répertoire d'état lisible : rien de connu
    try:
        with base, base.open_rel(MARKER_DIR) as d:
            raw = d.read(name, limit=MARKER_LIMIT)
    except FileNotFoundError:
        return None
    except OSError:
        return _corrupt(cluster)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        return _corrupt(cluster)
    data["previous_value"] = valid_previous(data.get("previous_value"))
    data["set_maintenance"] = data.get("set_maintenance") is not False
    if not isinstance(data.get("set_at"), str):
        data["set_at"] = None
    return data


def clear(state, cluster):
    """Efface le marqueur par le descripteur de son répertoire (un lien est
    retiré, jamais suivi) ; True s'il existait."""
    name = _check(cluster)
    try:
        with sf.SafeDir.open_base(state) as base:
            try:
                d = base.subdir(MARKER_DIR)
            except FileNotFoundError:
                return False
            except sf.UnsafePath:
                base.unlink(MARKER_DIR)        # lien ou fichier à la place du répertoire
                return False
            with d:
                existed = d.lexists(name)
                d.unlink(name)
                return existed
    except FileNotFoundError:
        return False


def move(state, old, new):
    """Cluster renommé : son marqueur le suit (réécrit sous le nouveau nom,
    même valeur, même instant, puis l'ancien effacé). Rend le marqueur
    déplacé, ou None s'il n'y en avait pas."""
    _check(new)
    m = read(state, old)
    if m is None:
        return None
    when = parse_time(m.get("set_at"))
    data = write(state, new, m.get("previous_value"), m.get("set_maintenance", True),
                 m.get("origin") or "shutdown", now=when)
    clear(state, old)
    return data


def target(marker):
    """Valeur à remettre : celle d'avant l'arrêt si elle est sûre
    (valid_previous), sinon DEFAULT_VALUE ; jamais 0."""
    return valid_previous((marker or {}).get("previous_value")) or DEFAULT_VALUE


def _norm(value):
    """Forme comparable d'une valeur : Longhorn 1.8+ peut rendre un réglage
    par moteur en JSON (`{"v1":"5","v2":"5"}`), réécrit à sa façon."""
    s = "" if value is None else str(value).strip()
    try:
        parsed = json.loads(s)
    except ValueError:
        return s
    if isinstance(parsed, dict):
        return json.dumps({k: str(v) for k, v in parsed.items()}, sort_keys=True)
    return str(parsed)


def same(a, b):
    """Vrai si deux valeurs du réglage disent la même chose."""
    return _norm(a) == _norm(b)


def is_zero(value):
    """Vrai si la valeur coupe la reconstruction : "0", ou un réglage par
    moteur dont le moteur v1 (celui de Harvester) vaut 0."""
    n = _norm(value)
    if n == "0":
        return True
    try:
        parsed = json.loads(n)
    except ValueError:
        return False
    return isinstance(parsed, dict) and str(parsed.get("v1", "")) == "0"


def restored(value, want):
    """Vrai si la valeur relue après le patch dit que `want` est en place.
    Longhorn 1.8+ réécrit un réglage par moteur : un `5` posé se relit
    `{"v1":"5","v2":"5"}`. Un moteur v1 égal à la valeur posée compte."""
    if same(value, want):
        return True
    w = _norm(want)
    try:
        parsed = json.loads(_norm(value))
    except ValueError:
        return False
    return (isinstance(parsed, dict) and w.isdigit() and str(parsed.get("v1", "")) == w)


def restarted_after(marker, started):
    """Vrai si le cluster a redémarré depuis que le marqueur a été posé :
    chaque conteneur `longhorn-manager` prêt (`started`, horodatages
    `startedAt` de Kubernetes) a démarré après `set_at`, et il y en a au
    moins un. Un arrêt qui vient de finir, dont le dernier nœud s'éteint
    encore, ne l'est pas : la garde de la console n'y touche pas.

    Un marqueur posé par un démarrage (`origin: startup`) porte dans
    `set_at` l'instant où ce démarrage a commencé, avant l'allumage.
    Sans `set_at` lisible (marqueur abîmé), jamais : une personne décide.
    Repose sur des horloges à l'heure (NTP) sur l'hôte et les nœuds."""
    since = parse_time((marker or {}).get("set_at"))
    if since is None or not started:
        return False
    times = [parse_time(t) for t in started]
    return all(t is not None and t > since for t in times)


def patch_body(value):
    """Corps du merge patch qui pose `value` (chaîne JSON échappée)."""
    return json.dumps({"value": str(value)})


def finding(marker, current, busy=False):
    """Ce que la console dit du réglage d'un cluster, ou None.

    - marqueur + réglage à 0 (ou illisible : cluster pas encore prêt) :
      `maintenance-left`, rétablissement en attente, que la console peut
      terminer d'elle-même ;
    - réglage à 0 sans marqueur : `disabled`, posé par quelqu'un d'autre ;
      dit, jamais changé d'office ;
    - marqueur alors que le réglage n'est plus à 0 : rien à dire (marqueur
      périmé, effacé par le prochain rétablissement).
    Un marqueur `set_maintenance: false` (réglage déjà à 0 avant l'arrêt)
    compte comme l'absence de marqueur.
    `busy` : un arrêt ou un démarrage tourne, l'état est attendu."""
    if marker is not None and not marker.get("set_maintenance", True):
        marker = None                     # déjà 0 avant l'arrêt : choix de quelqu'un
    if marker is not None:
        if current is not None and not is_zero(current):
            return None
        return {"code": "maintenance-left", "setting": SETTING,
                "value": None if current is None else str(current),
                "since": marker.get("set_at"), "target": target(marker),
                "origin": marker.get("origin") or "shutdown", "busy": bool(busy)}
    if current is not None and is_zero(current):
        return {"code": "disabled", "setting": SETTING, "value": str(current),
                "since": None, "target": DEFAULT_VALUE, "origin": None, "busy": bool(busy)}
    return None


def main(argv=None):
    """Ligne de commande des scripts bash. Codes de sortie : 0 succès (ou
    « oui » pour same/is-zero/exists), 1 « non », 2 erreur d'usage ou
    d'écriture."""
    p = argparse.ArgumentParser(prog="longhorn_maint.py")
    p.add_argument("command", choices=("write", "read", "clear", "target", "exists", "state", "same",
                                       "is-zero", "patch-body", "path", "restored", "previous"))
    p.add_argument("values", nargs="*")
    p.add_argument("--state-dir", default=os.environ.get("HARVESTER_OPS_STATE_DIR")
                   or "/var/lib/harvester-ops")
    p.add_argument("--cluster", default=os.environ.get("CLUSTER_NAME") or "")
    p.add_argument("--previous", default="")
    p.add_argument("--no-maintenance", action="store_true")
    p.add_argument("--origin", default="shutdown")
    # instant posé dans set_at (secondes UTC) : le démarrage y met son début
    p.add_argument("--set-at", type=int, default=None)
    a = p.parse_args(argv)
    try:
        if a.command == "same":
            return 0 if len(a.values) == 2 and same(*a.values) else 1
        if a.command == "is-zero":
            return 0 if a.values and is_zero(a.values[0]) else 1
        if a.command == "restored":
            return 0 if len(a.values) == 2 and restored(*a.values) else 1
        if a.command == "patch-body":
            print(patch_body(a.values[0] if a.values else DEFAULT_VALUE))
            return 0
        if a.command == "path":
            print(marker_path(a.state_dir, a.cluster))
            return 0
        if a.command == "write":
            write(a.state_dir, a.cluster, a.previous or None, not a.no_maintenance, a.origin, now=a.set_at)
            return 0
        if a.command == "clear":
            clear(a.state_dir, a.cluster)
            return 0
        m = read(a.state_dir, a.cluster)
        if a.command == "exists":
            return 0 if m is not None else 1
        if a.command == "target":
            print(target(m))
            return 0
        if a.command == "previous":
            # valeur d'avant gardée (vide si inconnue) : un nouvel arrêt la reprend
            print((m or {}).get("previous_value") or "")
            return 0
        if a.command == "state":
            # none : aucun marqueur ; maintenance : l'arrêt a mis 0 ;
            # no-maintenance : déjà 0 avant l'arrêt, rien à rétablir
            print("none" if m is None else "maintenance" if m["set_maintenance"] else "no-maintenance")
            return 0
        if m is None:
            return 1
        print(json.dumps(m))
        return 0
    except (ValueError, OSError) as e:
        print(f"longhorn_maint: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
