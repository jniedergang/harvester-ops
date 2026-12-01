#!/usr/bin/env python3
"""Lancés par root sur l'hôte, les outils de harvester-ops se relancent sous
le compte de la console avant de lire la moindre déclaration (2.11.1).

Les déclarations de clusters et d'hôtes (`<état>/clusters.d`, les
kubeconfigs et clés que la console range, ses réglages SSH) sont écrites par
le compte `harvester-ops`, que son conteneur expose. Lues par root, elles lui
feraient exécuter ce que ce compte veut : un kubeconfig peut demander à
kubectl de lancer une commande (`exec` credential plugin), une option SSH une
autre (`ProxyCommand`). Même règle que `harvester-secrets` (2.9.0) : root
n'en lit aucune ; l'outil se relance dans un processus fils passé au compte
de la console (groupes, puis gid, puis uid, les trois ids réels, effectifs
et sauvés, vérifiés), avec un environnement minimal, dans sa propre session
(sans terminal de contrôle : un fils ne peut pas injecter de frappes dans le
shell root avec TIOCSTI). Le parent root ne fait qu'attendre et relayer les
signaux (Ctrl-C) ; il rend le code de sortie du fils. Aucun fichier réservé
à root n'est nécessaire à ces outils : ils ne lisent que ce que la console
lit elle-même.

  root_drop.py exec -- COMMANDE [ARGS...]   (common.sh, scripts bash)
  root_drop.ensure_unprivileged()           (outils Python, avant tout)

Bibliothèque standard seulement.
"""
import os
import signal
import sys

SERVICE_ACCOUNT = "harvester-ops"
EXIT_REFUSED = 77            # EX_NOPERM
SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_KEEP = {"TERM", "COLORTERM", "LANG", "LANGUAGE", "TZ", "NO_COLOR",
         "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}
_KEEP_PREFIX = ("LC_", "HARVESTER_OPS_", "LH_RESTORE_")
_FORWARD = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


class DropError(Exception):
    pass


def account(name=SERVICE_ACCOUNT):
    """(uid, gid, home) du compte de la console ; DropError s'il manque."""
    import grp
    import pwd
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        raise DropError(f"no {name} account on this host: run the harvester-ops tools as root "
                        f"only where the console is installed") from None
    try:
        gid = grp.getgrnam(name).gr_gid
    except KeyError:
        gid = pw.pw_gid
    if pw.pw_uid == 0 or gid == 0:
        raise DropError(f"the {name} account must not be root")
    return pw.pw_uid, gid, pw.pw_dir or "/"


def clean_env(env, home, invoker):
    """Environnement minimal du fils : langue, terminal, mandataires, les
    réglages de harvester-ops ; PATH fixe ; HOME/USER du compte."""
    out = {k: v for k, v in env.items()
           if (k in _KEEP or k.startswith(_KEEP_PREFIX)) and "\0" not in v}
    out.update(PATH=SAFE_PATH, HOME=home, USER=SERVICE_ACCOUNT, LOGNAME=SERVICE_ACCOUNT,
               SHELL="/bin/sh", HARVESTER_OPS_INVOKED_BY=invoker)
    return out


def drop(uid, gid):
    """Groupes, gid puis uid (réels, effectifs, sauvés) ; vérifié, et un
    retour à root doit échouer."""
    try:
        os.setgroups([gid])
        os.setresgid(gid, gid, gid)
        os.setresuid(uid, uid, uid)
    except OSError as e:
        raise DropError(f"could not drop to the console account ({e.strerror or e})") from None
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid) or os.getgroups() not in ([gid], []):
        raise DropError("could not drop to the console account")
    try:
        os.setuid(0)
    except PermissionError:
        return
    raise DropError("root could be regained after the drop")


def _child(cmd, env, ids, cwd):        # pragma: no cover (processus fils : couvert par ses effets)
    code = EXIT_REFUSED
    try:
        os.setsid()                    # plus de terminal de contrôle (TIOCSTI)
        drop(ids[0], ids[1])
        os.umask(0o077)
        try:
            os.chdir(cwd)
        except OSError:
            os.chdir("/")
        os.closerange(3, 65536)
        os.execve(cmd[0], cmd, env)
    except DropError as e:
        print(f"harvester-ops: {e}", file=sys.stderr)
    except OSError as e:
        print(f"harvester-ops: could not run as {SERVICE_ACCOUNT}: {e}", file=sys.stderr)
        code = 126
    finally:
        os._exit(code)


def run_unprivileged(cmd, env=None, fork=os.fork):
    """Lance `cmd` (chemin absolu en tête) sous le compte de la console et
    rend son code de sortie. Appelé par root seulement."""
    if os.geteuid() != 0:
        raise DropError("only root re-runs a tool under the console account")
    uid, gid, home = account()
    env = os.environ if env is None else env
    invoker = env.get("SUDO_USER") or "root"
    child_env = clean_env(env, home, invoker)
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "/"
    sys.stdout.flush()
    sys.stderr.flush()
    pid = fork()
    if pid == 0:
        _child(cmd, child_env, (uid, gid), cwd)

    def relay(sig, _frame):
        try:
            os.killpg(pid, sig)
        except OSError:
            pass
    for s in _FORWARD:
        signal.signal(s, relay)
    while True:
        try:
            _, status = os.waitpid(pid, 0)
            break
        except InterruptedError:
            continue
    return os.waitstatus_to_exitcode(status)


def _code(rc):
    return 128 - rc if rc < 0 else rc


def ensure_unprivileged(argv=None):
    """Outils Python : lancé par root, relance le script sous le compte de
    la console et sort avec son code ; sinon ne fait rien."""
    if os.geteuid() != 0:
        return
    argv = sys.argv if argv is None else argv
    cmd = [sys.executable, os.path.abspath(argv[0]), *argv[1:]]
    try:
        rc = run_unprivileged(cmd)
    except DropError as e:
        print(f"harvester-ops: {e}", file=sys.stderr)
        sys.exit(EXIT_REFUSED)
    sys.exit(_code(rc))


def main(argv):
    if len(argv) < 3 or argv[0] != "exec" or argv[1] != "--":
        print(__doc__, file=sys.stderr)
        return 2
    cmd = list(argv[2:])
    if not os.path.isabs(cmd[0]):
        import shutil
        found = shutil.which(cmd[0], path=SAFE_PATH)
        if not found:
            print(f"harvester-ops: {cmd[0]} not found", file=sys.stderr)
            return 127
        cmd[0] = found
    try:
        return _code(run_unprivileged(cmd))
    except DropError as e:
        print(f"harvester-ops: {e}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
