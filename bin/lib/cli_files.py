#!/usr/bin/env python3
"""Verrou du cluster et journaux des scripts bash, ouverts sans suivre de lien
(2.11.1).

`harvester-shutdown.sh` et `harvester-startup.sh` lancés par root sur l'hôte
écrivent dans /var/log/harvester-ops, qui appartient au compte de la console
(son conteneur le monte en lecture-écriture). Une redirection bash (`>>`,
`>`) ouvre par le chemin et suit un lien posé là par ce compte : root
écrirait, tronquerait ou créerait un fichier quelconque de l'hôte, et un
tube bloquerait l'arrêt. Bash ne sait pas ouvrir sans suivre de lien.

Ce petit processus ouvre le fichier par safe_fs (répertoire tenu par son
descripteur, O_NOFOLLOW, fichier ordinaire à un seul lien, créé neuf avec
O_EXCL), annonce `<pid> <fd>` sur sa sortie, et garde le descripteur ouvert
le temps que bash rouvre `/proc/<pid>/fd/<fd>` : ce lien magique désigne le
fichier déjà ouvert, sans relire aucun nom du répertoire. Puis il obéit à
ses commandes sur l'entrée standard (`note TEXTE`, `show`) et s'arrête à sa
fermeture. Voir `_hops_open_file` dans common.sh.

  cli_files.py lock BASE NOM      verrou (fichier existant gardé s'il est
                                  ordinaire ; lien, tube, lien physique ou
                                  répertoire remplacés par un fichier neuf)
  cli_files.py log BASE EPOCH SUFFIXE
                                  journal neuf `AAAAmmjj-HHMMSS<SUFFIXE>`
                                  (seconde suivante si le nom est pris)

Ce que root crée : un verrou prend le propriétaire du répertoire (la
console doit pouvoir le rouvrir), un journal reste à root et se lit par le
groupe du répertoire (0640), comme le journal de l'agent des mises à jour.
Bibliothèque standard seulement.
"""
import os
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_fs as sf  # noqa: E402

NOTE_LIMIT = 512
_OPEN = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY


def _plain(fd):
    st = os.fstat(fd)
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def open_lock(d, name):
    """Descripteur du verrou `name` dans le répertoire tenu `d` : le fichier
    s'il est ordinaire à un seul lien (lecture-écriture, sinon lecture
    seule : un verrou laissé à root par une ancienne version reste
    utilisable pour flock), sinon un fichier neuf à sa place."""
    owner = None
    if os.geteuid() == 0:
        st = os.fstat(d.fd)
        owner = (st.st_uid, st.st_gid)
    for _ in range(4):
        for flags in (os.O_RDWR, os.O_RDONLY):
            try:
                fd = os.open(name, flags | _OPEN, dir_fd=d.fd)
            except FileNotFoundError:
                break
            except PermissionError:
                continue
            except OSError:
                break                           # lien (ELOOP), répertoire...
            if _plain(fd):
                os.set_blocking(fd, True)
                return fd
            os.close(fd)                        # tube, lien physique...
            break
        else:
            raise sf.UnsafePath(f"{d.label}/{name} cannot be opened")
        # absent, ou à remplacer : jamais suivi ni parcouru
        d.set_aside(name)
        try:
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | _OPEN, 0o600, dir_fd=d.fd)
        except FileExistsError:
            continue                            # recréé entre-temps : on recommence
        os.set_blocking(fd, True)
        sf._set(fd, 0o640, owner)
        return fd
    raise sf.UnsafePath(f"{d.label}/{name} keeps changing")


def open_log(d, epoch, suffix):
    """(descripteur, nom) d'un journal neuf : jamais un fichier existant,
    jamais un lien posé d'avance sous le nom attendu."""
    group = None
    if os.geteuid() == 0:
        group = (0, os.fstat(d.fd).st_gid)
    for i in range(60):
        name = time.strftime("%Y%m%d-%H%M%S", time.localtime(epoch + i)) + suffix
        try:
            return d.open_new_append(name, 0o640, group), name
        except FileExistsError:
            continue
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(epoch)) + f".{sf.secrets.token_hex(4)}{suffix}"
    return d.open_new_append(name, 0o640, group), name


def _note(fd, text):
    text = sf.clean_line(text, NOTE_LIMIT) + "\n"
    os.ftruncate(fd, 0)
    os.pwrite(fd, text.encode(), 0)


def _show(fd):
    try:
        raw = os.pread(fd, NOTE_LIMIT, 0)
    except OSError:
        return ""
    return sf.clean_line(raw.decode(errors="replace").strip(), NOTE_LIMIT)


def serve(fd, extra=""):
    """Annonce le descripteur, puis exécute les commandes jusqu'à la
    fermeture de l'entrée standard."""
    sys.stdout.write(f"{os.getpid()} {fd}{extra}\n")
    sys.stdout.flush()
    while True:
        line = sys.stdin.readline()
        if not line:
            return 0
        cmd, _, arg = line.rstrip("\n").partition(" ")
        try:
            if cmd == "note":
                _note(fd, arg)
                reply = "ok"
            elif cmd == "show":
                reply = _show(fd)
            else:
                reply = "?"
        except OSError as e:
            reply = f"error {e.strerror or e}"
        sys.stdout.write(reply + "\n")
        sys.stdout.flush()


def main(argv):
    try:
        kind, base = argv[0], argv[1]
        with sf.SafeDir.open_base(base) as d:
            if kind == "lock":
                sf._check_name(argv[2])
                fd = open_lock(d, argv[2])
                extra = ""
            elif kind == "log":
                if "/" in argv[3]:
                    raise sf.UnsafePath("invalid log name")
                fd, name = open_log(d, int(argv[2]), argv[3])
                extra = f" {name}"
            else:
                raise IndexError
    except (IndexError, ValueError):
        print(__doc__, file=sys.stderr)
        return 2
    except OSError as e:
        print(f"cli_files: {e}", file=sys.stderr)
        sys.stdout.write("error\n")
        return 1
    return serve(fd, extra)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
