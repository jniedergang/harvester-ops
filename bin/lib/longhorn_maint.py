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
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

SETTING = "concurrent-replica-rebuild-per-node-limit"
# Valeur par défaut de Longhorn pour ce réglage, et celle que remettait le
# démarrage avant la 2.11.1 : utilisée quand la valeur d'avant est inconnue.
DEFAULT_VALUE = "5"
MARKER_DIR = "longhorn-maintenance"
# même règle que les déclarations de cluster (cluster_decl.NAME_RE)
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}$")


def marker_path(state, cluster):
    """Chemin du marqueur d'un cluster ; ValueError pour un nom refusé
    (jamais de remontée de répertoire)."""
    if not isinstance(cluster, str) or not NAME_RE.match(cluster):
        raise ValueError(f"invalid cluster name: {cluster!r}")
    return Path(state) / MARKER_DIR / f"{cluster}.json"


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _match_owner(path, ref):
    """Lancé par root (arrêt en ligne de commande sur l'hôte), le marqueur
    prend le propriétaire du répertoire d'état : la console, qui tourne sous
    son propre compte dans le conteneur, doit pouvoir le lire et l'effacer.
    Sans effet pour un autre compte."""
    if os.geteuid() != 0:
        return
    try:
        st = os.stat(ref)
        os.chown(path, st.st_uid, st.st_gid)
    except OSError:
        pass


def write(state, cluster, previous, set_maintenance=True, origin="shutdown", now=None):
    """Écrit le marqueur d'un coup (fichier temporaire 0600 puis rename dans
    le même répertoire) : un lecteur voit l'ancien ou le nouveau, jamais un
    morceau. `previous` : chaîne, ou None si inconnue. Rend le contenu."""
    path = marker_path(state, cluster)
    path.parent.mkdir(parents=True, exist_ok=True)
    _match_owner(path.parent, state)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    prev = None if previous in (None, "") else str(previous)
    data = {"cluster": cluster, "setting": SETTING, "previous_value": prev,
            "set_maintenance": bool(set_maintenance),
            "set_at": _iso(time.time() if now is None else now), "origin": origin}
    fd, tmp = tempfile.mkstemp(prefix=f".{cluster}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        _match_owner(tmp, state)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return data


def read(state, cluster):
    """Le marqueur, ou None s'il n'existe pas. Un fichier illisible ou
    abîmé compte comme un marqueur à valeur inconnue (un arrêt a bien mis
    le réglage à 0) : on ne l'oublie pas en silence."""
    path = marker_path(state, cluster)
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return None
    except OSError:
        return {"cluster": cluster, "previous_value": None, "set_maintenance": True,
                "set_at": None, "corrupt": True}
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"cluster": cluster, "previous_value": None, "set_maintenance": True,
                "set_at": None, "corrupt": True}
    prev = data.get("previous_value")
    data["previous_value"] = None if prev in (None, "") else str(prev)
    data["set_maintenance"] = data.get("set_maintenance") is not False
    return data


def clear(state, cluster):
    """Efface le marqueur ; True s'il existait."""
    try:
        marker_path(state, cluster).unlink()
        return True
    except FileNotFoundError:
        return False


def target(marker):
    """Valeur à remettre : celle d'avant l'arrêt, sinon DEFAULT_VALUE."""
    prev = (marker or {}).get("previous_value")
    return DEFAULT_VALUE if prev in (None, "") else str(prev)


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
                                       "is-zero", "patch-body", "path"))
    p.add_argument("values", nargs="*")
    p.add_argument("--state-dir", default=os.environ.get("HARVESTER_OPS_STATE_DIR")
                   or "/var/lib/harvester-ops")
    p.add_argument("--cluster", default=os.environ.get("CLUSTER_NAME") or "")
    p.add_argument("--previous", default="")
    p.add_argument("--no-maintenance", action="store_true")
    p.add_argument("--origin", default="shutdown")
    a = p.parse_args(argv)
    try:
        if a.command == "same":
            return 0 if len(a.values) == 2 and same(*a.values) else 1
        if a.command == "is-zero":
            return 0 if a.values and is_zero(a.values[0]) else 1
        if a.command == "patch-body":
            print(patch_body(a.values[0] if a.values else DEFAULT_VALUE))
            return 0
        if a.command == "path":
            print(marker_path(a.state_dir, a.cluster))
            return 0
        if a.command == "write":
            write(a.state_dir, a.cluster, a.previous or None, not a.no_maintenance, a.origin)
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
