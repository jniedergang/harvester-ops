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

  root_drop.py exec [--stdin-null] [--path-opt OPT]... -- COMMANDE [ARGS...]
                                            (common.sh, `python3 -I`)
  root_drop.ensure_unprivileged(paths=(...)) (outils Python, avant tout)

Ce que le fils n'hérite plus de root : son agent SSH, ses clés par défaut,
son TMPDIR, ses variables (DRY_RUN, VERBOSE, KUBECONFIG...). Les chemins
relatifs donnés aux options de fichier (`paths`, `--path-opt`) sont rendus
absolus par le parent, par rapport au répertoire courant, avant la relance.

Limites connues, documentées :
- terminal : le fils garde la sortie (souvent ouverte en lecture-écriture)
  et, si l'outil pose ses questions, l'entrée du terminal de root ; sans terminal de contrôle il ne peut pas y
  injecter de frappes, mais un descendant laissé en arrière-plan pourrait le
  lire après coup. `Defaults use_pty` de sudo enferme ce reste dans un pseudo-
  terminal fermé à la fin de la commande. Un relais complet par pseudo-
  terminal est un chantier ultérieur.
- trousseau de session du noyau (keyrings) : le fils garde celui de root.
  L'en détacher demande keyctl(2), absent de la bibliothèque standard (pas
  de ctypes ici) ; les outils n'y rangent rien et n'en lisent rien.

Bibliothèque standard seulement, compatible Python 3.6 (SLES 15, RHEL 8).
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
# bloqués du fork à la pose des relais (parent) ou à l'exec (fils) ; SIGTSTP
# est ignoré par le parent : le fils, dans sa propre session, ne peut pas
# être suspendu avec lui (groupe orphelin), un Ctrl-Z le laisserait tourner
# derrière un shell qui le croit arrêté.
_BLOCKED = _FORWARD + (signal.SIGTSTP,)
# remis par défaut dans le fils avant l'exec (un SIG_IGN survit à execve ;
# Python ignore SIGPIPE et SIGXFSZ)
_RESET = _BLOCKED + (signal.SIGPIPE, signal.SIGXFSZ)
_FD_SCAN_ABOVE = 1 << 20     # au-delà, on liste /proc/self/fd au lieu de tout fermer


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
        pass
    else:
        raise DropError("root could be regained after the drop")
    caps = capabilities()
    if caps is None:
        raise DropError("could not read the capabilities left after the drop")
    if any(caps.values()):
        raise DropError("capabilities remain after the drop ("
                        + ", ".join(k for k, v in sorted(caps.items()) if v) + ")")


def capabilities(path="/proc/self/status"):
    """{CapEff, CapPrm, CapAmb} du processus (entiers), None si illisibles.
    Après le passage à un uid non nul, le noyau les vide ; un réglage
    (securebits, capacités ambiantes) qui les garderait fait refuser."""
    want = ("CapEff", "CapPrm", "CapAmb")
    out = {}
    try:
        with open(path) as f:
            for line in f:
                key, _, val = line.partition(":")
                if key in want:
                    out[key] = int(val.strip(), 16)
    except (OSError, ValueError):
        return None
    if "CapEff" not in out or "CapPrm" not in out:
        return None
    return out


def _fd_ceiling():
    """Plus grand descripteur possible + 1 : SC_OPEN_MAX ou la limite dure
    de RLIMIT_NOFILE, la plus grande ; si l'une est démesurée ou sans borne, le plus grand
    descripteur ouvert (/proc/self/fd) + 1."""
    import resource
    limits = []
    try:
        limits.append(os.sysconf("SC_OPEN_MAX"))
    except (OSError, ValueError):
        pass
    try:
        limits.extend(resource.getrlimit(resource.RLIMIT_NOFILE))
    except (OSError, ValueError):
        pass
    # -1 : indéterminé (sysconf) ou RLIM_INFINITY : pas de borne fiable
    if limits and all(isinstance(n, int) and 0 < n <= _FD_SCAN_ABOVE
                      and n != resource.RLIM_INFINITY for n in limits):
        return max(limits)
    try:
        return max(int(n) for n in os.listdir("/proc/self/fd")) + 1
    except (OSError, ValueError):
        return _FD_SCAN_ABOVE


def exit_code(status):
    """Code de sortie d'un statut de waitpid : -N si tué par le signal N
    (même convention que os.waitstatus_to_exitcode, absent avant 3.9)."""
    if os.WIFSIGNALED(status):
        return -os.WTERMSIG(status)
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    return EXIT_REFUSED


def _abs(value, cwd, keyed=False):
    if keyed:
        key, eq, rest = value.partition("=")
        return key + eq + _abs(rest, cwd) if eq else value
    if not value or value == "-" or os.path.isabs(value) or "://" in value:
        return value
    return os.path.normpath(os.path.join(cwd, value))


def absolute_paths(args, options, cwd):
    """Rend absolus, par rapport à `cwd`, les chemins relatifs donnés aux
    options de `options` (`--opt valeur` ou `--opt=valeur` ; `-` = entrée
    standard, laissé tel quel ; `CLUSTER=CHEMIN` pour les options de
    KEYED_PATH_OPTIONS). Rien après `--`."""
    options = set(options)
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i:])
            break
        name, eq, val = a.partition("=")
        if name in options and a.startswith("--"):
            keyed = name in KEYED_PATH_OPTIONS
            if eq:
                out.append(name + "=" + _abs(val, cwd, keyed))
            elif i + 1 < len(args):
                out.extend([a, _abs(args[i + 1], cwd, keyed)])
                i += 2
                continue
            else:
                out.append(a)
        else:
            out.append(a)
        i += 1
    return out


KEYED_PATH_OPTIONS = {"--kubeconfig-for"}


def _child(cmd, env, ids, cwd, stdin_null=False):   # pragma: no cover (processus fils : couvert par ses effets)
    code = EXIT_REFUSED
    try:
        os.setsid()                    # plus de terminal de contrôle (TIOCSTI)
        if stdin_null:                 # l'outil ne pose pas de question
            null = os.open(os.devnull, os.O_RDONLY)
            os.dup2(null, 0)
            if null != 0:
                os.close(null)
        drop(ids[0], ids[1])
        os.umask(0o077)
        try:
            os.chdir(cwd)
        except OSError:
            os.chdir("/")
        os.closerange(3, _fd_ceiling())
        for s in _RESET:
            signal.signal(s, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _BLOCKED)
        os.execve(cmd[0], cmd, env)
    except DropError as e:
        print("harvester-ops: {}".format(e), file=sys.stderr)
    except OSError as e:
        print("harvester-ops: could not run as {}: {}".format(SERVICE_ACCOUNT, e), file=sys.stderr)
        code = 126
    finally:
        os._exit(code)


def run_unprivileged(cmd, env=None, fork=os.fork, stdin_null=False):
    """Lance `cmd` (chemin absolu en tête) sous le compte de la console et
    rend son code de sortie (-N : tué par le signal N). Appelé par root
    seulement."""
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
    # un Ctrl-C entre le fork et la pose des relais tuerait le parent seul
    signal.pthread_sigmask(signal.SIG_BLOCK, _BLOCKED)
    try:
        pid = fork()
        if pid == 0:
            _child(cmd, child_env, (uid, gid), cwd, stdin_null)

        def relay(sig, _frame):
            try:
                os.killpg(pid, sig)
            except OSError:
                pass
        for s in _FORWARD:
            signal.signal(s, relay)
        signal.signal(signal.SIGTSTP, signal.SIG_IGN)
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _BLOCKED)
    while True:
        try:
            _, status = os.waitpid(pid, 0)
            break
        except InterruptedError:
            continue
    return exit_code(status)


def _code(rc):
    return 128 - rc if rc < 0 else rc


def ensure_unprivileged(argv=None, paths=()):
    """Outils Python : lancé par root, relance le script sous le compte de
    la console et sort avec son code ; sinon ne fait rien. `paths` : les
    options de l'outil qui désignent un fichier local (rendues absolues).
    L'entrée standard reste celle de root : elle porte des données (`-`,
    `--password-stdin`, `--secrets-stdin`)."""
    if os.geteuid() != 0:
        return
    argv = sys.argv if argv is None else argv
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "/"
    cmd = [sys.executable, os.path.abspath(argv[0])] + absolute_paths(list(argv[1:]), paths, cwd)
    try:
        rc = run_unprivileged(cmd)
    except DropError as e:
        print("harvester-ops: {}".format(e), file=sys.stderr)
        sys.exit(EXIT_REFUSED)
    sys.exit(_code(rc))


def main(argv):
    argv = list(argv)
    if not argv or argv[0] != "exec":
        print(__doc__, file=sys.stderr)
        return 2
    argv.pop(0)
    stdin_null, path_opts = False, []
    while argv and argv[0] != "--":
        opt = argv.pop(0)
        if opt == "--stdin-null":
            stdin_null = True
        elif opt == "--path-opt" and argv:
            path_opts.append(argv.pop(0))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    if not argv or len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[1:]
    if not os.path.isabs(cmd[0]):
        import shutil
        found = shutil.which(cmd[0], path=SAFE_PATH)
        if not found:
            print("harvester-ops: {} not found".format(cmd[0]), file=sys.stderr)
            return 127
        cmd[0] = found
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "/"
    cmd = cmd[:1] + absolute_paths(cmd[1:], path_opts, cwd)
    try:
        return _code(run_unprivileged(cmd, stdin_null=stdin_null))
    except DropError as e:
        print("harvester-ops: {}".format(e), file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
