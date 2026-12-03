#!/usr/bin/env python3
"""Magasin de secrets de la console : OpenBao (2.9.0, tâche 7).

    harvester-secrets status [--json]
    harvester-secrets assistant --addr URL --console-cidr CIDR [--mount M] [--prefix P]
    harvester-secrets check --mode a|b1 [--addr URL --ca FILE --mount M --prefix P]
                            [--wrapped-stdin] [--transit] [--dry-run]
    harvester-secrets enable --mode a --addr URL --role-id ID --wrapped-stdin [--ca FILE]
                             [--mount M] [--prefix P] [--dry-run]
    harvester-secrets enable --mode b1 --bundle FILE [--dry-run]
    harvester-secrets disable [--remove-b1] [--leave-plan-secrets] [--dry-run]
    harvester-secrets migrate --to openbao|local [--class C ...] [--name N] [--dry-run]
    harvester-secrets confirm --class C [--older-than-days N]
    harvester-secrets outage-test
    harvester-secrets versions REF
    harvester-secrets rollback REF --version N [--dry-run]
    harvester-secrets rotate secret-id | unseal-key | transit DECL | ssh-kvm HOST
    harvester-secrets offline-copy export [--to FILE] | done | ack --key-id ID
    harvester-secrets snapshot [--dest DIR] [--keep N] [--dry-run]
    harvester-secrets snapshots
    harvester-secrets settings [--set KEY=VALUE ...]
    harvester-secrets sweep-orphans [--class C ...] [--min-age-days N] [--dry-run]
    harvester-secrets restore FILE [--dry-run]
    harvester-secrets restore-settle
    harvester-secrets bundle --registry R --user U --password-stdin [--repository P] [--tag T]
                             [--cosign-key FILE] -o DIR|FILE
    harvester-secrets file REF
    harvester-secrets tf-encryption status | ack-vault
    harvester-secrets tf-entity-remove DECL [--done] [--trial]
    harvester-secrets tf-keys list | delete DECL --confirm DECL | sweep
    harvester-secrets person-token status
    harvester-secrets person-token assistant --rancher ID --issuer URL --client-id ID [--ca FILE]
                                             [--keys discovery|static] [--console-cidr CIDR]
    harvester-secrets person-token check|enable --rancher ID --id-token-stdin
    harvester-secrets person-token disable [--rancher ID [--remove]]
    harvester-secrets person-token groups list | set NAME --class C --cluster X [--member ID]
                                          | remove NAME | only on|off
    harvester-secrets person-token keys --rancher ID [--refresh | --confirm]

Options communes : `--id` (action de la console, en-tête X-Hops-Action),
`--actor` (personne, en-tête X-Hops-Actor).

Ce qui demande root (dépôt du `secret_id`, pose de B1, rotations, restauration)
passe par l'agent de l'hôte (`harvester-secrets-agent`) : une demande dans
<état>/secrets-agent/request.json, suivie jusqu'à son état. Lancé en root sur
l'hôte, l'outil joue l'agent lui-même (même code), ce qui permet
`sudo harvester-secrets enable ...` sans agent installé.

Jamais de secret en argument : le jeton d'enveloppe et le mot de passe du
compte de service de l'Application Collection ne se lisent que sur l'entrée
standard ; aucune valeur dans les étapes, la sortie ni les erreurs.

Progression sur stderr au format STEP_EVENT|<étape>|<statut>|<message> ;
résultat en JSON sur stdout. Codes : 0 succès, 1 échec, 2 refus.

Plan : docs/design/2026-11-08-openbao-290-plan.md (tâches 7, 8, 11).
"""

import argparse
import calendar
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import openbao_bundle as ob  # noqa: E402
import openbao_client as oc  # noqa: E402
import openbao_jwt as oj  # noqa: E402
import openbao_policy as pol  # noqa: E402
import secret_classes as sc  # noqa: E402
import secret_store as ss  # noqa: E402

EXIT_OK, EXIT_FAIL, EXIT_REFUSED = 0, 1, 2
AGENT_TIMEOUT = {"b1-install": 1800, "b1-upgrade": 1800, "restore-snapshot": 1800}
SNAP_RE = re.compile(r"^openbao-[0-9A-Za-z_.-]{1,80}\.snap$")
COSIGN_KEY = HERE.parent / "config" / "openbao" / "application-collection-cosign.pub"
ARGS = argparse.Namespace(id=None, actor=None)
SPEC = {}                     # --spec : fichier 0600 de la console (jeton d'enveloppe, CA), effacé par elle
SERVICE_ACCOUNT = "harvester-ops"
# 2.9.0, revue de la seconde passe (I1) : lancé en root, l'outil ne fait
# lui-même que l'appel en mémoire à l'agent ; tout le reste tourne dans un
# fils passé au compte de la console AVANT de lire son état. `bundle` ne lit
# ni n'écrit l'état de la console (il reste en root) ; `snapshot` écrit dans
# un répertoire de l'administrateur avec l'identité de la console : refusé
# en root (le lancer avec `sudo -u harvester-ops`).
ROOT_DIRECT = ("bundle",)
ROOT_REFUSED = ("snapshot",)
AGENT_CHANNEL = None          # fils : envoie une demande au parent root, rend son état
INPUT_FDS = {}                # chemin donné par l'administrateur -> fd ouvert par root
OUTPUT_FDS = {}
REQUEST_LINE_MAX = 64 << 10
ROTATE_RUNNER = None                          # ssh de la rotation d'une clé KVM (tests)
OUTAGE_ADDR = "https://127.0.0.1:9"           # panne simulée : port sans serveur (discard)


def cosign_key():
    """Clé publique de l'Application Collection : celle qu'install.sh pose
    dans /opt/harvester-ops/openbao (le script tourne depuis /usr/local/bin,
    où `HERE.parent/config` n'existe pas), sinon celle du dépôt."""
    opt = Path(os.environ.get("HARVESTER_OPS_OPT") or "/opt/harvester-ops") / "openbao" / ob.COSIGN_KEY_NAME
    return opt if opt.is_file() else COSIGN_KEY


def hcl_template():
    """Modèle de configuration de B1 : celui qu'install.sh pose dans
    /opt/harvester-ops/openbao (relecture finale m17 : depuis
    /usr/local/bin, `HERE.parent/config` n'existe pas), sinon celui du dépôt."""
    opt = Path(os.environ.get("HARVESTER_OPS_OPT") or "/opt/harvester-ops") / "openbao" / "openbao.hcl.tpl"
    return opt if opt.is_file() else HERE.parent / "config" / "openbao" / "openbao.hcl.tpl"


def step(sid, status, msg=""):
    clean = " ".join(str(msg).split())
    sys.stderr.write(f"STEP_EVENT|{sid}|{status}|{clean}\n")
    sys.stderr.flush()


def out(obj):
    print(json.dumps(obj, indent=2))


def refuse(code, message, **extra):
    step("refused", "error", f"{code}: {message}")
    out({"ok": False, "code": code, "error": message, **extra})
    return EXIT_REFUSED


def fail(code, message, **extra):
    step("failed", "error", f"{code}: {message}")
    out({"ok": False, "code": code, "error": message, **extra})
    return EXIT_FAIL


# ---------------------------------------------------------------------------
# Réglages (<état>/secrets-settings.json, sans secret)
# ---------------------------------------------------------------------------
def state():
    return ss._state_dir()


def raw_settings():
    try:
        doc = json.loads((state() / ss.SETTINGS_FILE).read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(doc):
    """Écrit les réglages sous un nom neuf puis les renomme, droits posés sur
    le descripteur (jamais un chmod par chemin qu'un lien posé entre-temps
    pourrait détourner)."""
    import safe_fs as sf
    p = state()
    p.mkdir(parents=True, exist_ok=True)
    with sf.SafeDir.open_base(p) as d:
        d.write(ss.SETTINGS_FILE, json.dumps(doc, indent=2).encode(), 0o600)


def ensure_console_id(doc):
    """Identifiant de la console : tiré à la première activation, gardé,
    jamais réutilisé par une autre console."""
    if not pol.ID_RE.match(str(doc.get("console_id") or "")):
        doc["console_id"] = secrets.token_hex(6)
        save_settings(doc)
    return doc["console_id"]


def settings():
    return ss.load_settings(state())


# ---------------------------------------------------------------------------
# Connexion d'administration (l'outil se connecte lui-même : il EST l'outil
# d'administration, même lancé par la console ; les lectures ordinaires des
# autres outils passent par les copies remises, revue I6)
# ---------------------------------------------------------------------------
def creds_present():
    d = ss.openbao_dir()
    return (d / "role-id").is_file() and (d / "secret-id").is_file()


def ca_of(path=None):
    p = Path(path) if path else ss.openbao_dir() / "ca.pem"
    try:
        return p.read_text() if p.is_file() else None
    except OSError:
        raise oc.OpenBaoError("openbao-tls", None, "CA file unreadable") from None


def admin_client(addr=None, ca=None, s=None):
    s = s or settings()
    c = oc.Client(addr or s["addr"], ca_pem=ca if ca is not None else ca_of(s.get("ca_file")),
                  timeout=oc.clamp_timeout(s.get("timeout")), actor=ARGS.actor or "service", action=ARGS.id)
    d = ss.openbao_dir()
    try:
        role_id, secret_id = (d / "role-id").read_text().strip(), (d / "secret-id").read_text().strip()
    except OSError:
        raise oc.OpenBaoError("openbao-login-failed", None, "AppRole credentials not deposited") from None
    c.login_approle(role_id, secret_id)
    return c


def admin_store(s=None):
    s = s or settings()
    if not ss.openbao_active(s):
        raise ss.SecretError("openbao-inactive", detail="OpenBao is not active (harvester-secrets enable)")
    base = admin_client(s=s)
    return ss.OpenBaoStore(s, lambda actor=None, action=None: base.with_headers(action or ARGS.id,
                                                                                actor or ARGS.actor),
                           files_dir=lambda: ss.secret_files_dir(s))


# ---------------------------------------------------------------------------
# Agent de l'hôte
# ---------------------------------------------------------------------------
def _agent_module():
    spec = importlib.util.spec_from_file_location("harvester_secrets_agent", HERE / "harvester-secrets-agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _is_root():
    return os.geteuid() == 0


def run_agent(req, timeout=None):
    """Une opération de l'agent ; rend son état final. Lancé par root, le
    fils sans privilège la passe au parent root, qui la joue en mémoire ;
    sinon l'outil dépose la demande (refus si une autre attend) et suit
    status.json."""
    timeout = timeout or AGENT_TIMEOUT.get(req["op"], 600)
    req = dict(req, id=secrets.token_hex(8), requested_by=ARGS.actor or os.environ.get("USER") or "cli")
    d = state() / "secrets-agent"
    rp = d / "request.json"
    if AGENT_CHANNEL is not None:
        if os.path.lexists(rp):
            raise CliError("secrets-agent-busy", "another request is waiting for the agent", EXIT_REFUSED)
        st = AGENT_CHANNEL(req)
        for s in st.get("steps") or []:
            step(f"agent-{s.get('id')}", s.get("status"), s.get("message") or "")
        if st.get("state") not in ("done", "failed"):
            raise CliError("secrets-agent-failed", "the agent did not run (see its log)", EXIT_FAIL)
        return st
    if not (d / "agent.json").is_file():
        raise CliError("secrets-agent-missing", "no secret store agent on this host: run "
                       "`sudo harvester-secrets ...` on the host, or install the agent (install.sh --upgrade)",
                       EXIT_REFUSED)
    d.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(rp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        raise CliError("secrets-agent-busy", "another request is waiting for the agent", EXIT_REFUSED) from None
    with os.fdopen(fd, "w") as f:
        json.dump(req, f)
    deadline = time.monotonic() + timeout
    shown = {}
    while True:
        try:
            st = json.loads((d / "status.json").read_text())
        except (OSError, ValueError):
            st = {}
        if st.get("request_id") == req["id"]:
            for s in st.get("steps") or []:
                key = (s.get("status"), s.get("message"))
                if shown.get(s["id"]) != key:
                    shown[s["id"]] = key
                    step(f"agent-{s['id']}", s.get("status"), s.get("message") or "")
            if st.get("state") in ("done", "failed"):
                return st
        if time.monotonic() > deadline:
            raise CliError("secrets-agent-timeout", f"no answer from the agent after {timeout} s", EXIT_FAIL)
        _pause(0.5)


def _pause(s):
    time.sleep(s)


# ---------------------------------------------------------------------------
# Lancé en root (revue I1 de la seconde passe)
# ---------------------------------------------------------------------------
def _agent_env(state_dir):
    """Répertoires de l'agent joué en mémoire : ceux de l'outil (revue M11
    des tâches 5-7)."""
    env = dict(os.environ, HARVESTER_OPS_STATE_DIR=str(state_dir))
    if ss.openbao_dir().name == "openbao":
        env["HARVESTER_OPS_ETC"] = str(ss.openbao_dir().parent)
    return env


def _root_agent_call(state_dir):
    """Le parent root : joue l'agent en mémoire avec la demande du fils
    (l'agent la contrôle comme une demande déposée : liste fermée, clés,
    identifiants) et rend son état. Rien d'autre n'est fait en root."""
    def call(req):
        if not isinstance(req, dict):
            return {"state": "failed", "code": "bad-request", "message": "not an object", "steps": []}
        mod = _agent_module()
        agent = mod.Agent(paths=mod.Paths(_agent_env(state_dir)))
        agent.process(request=req)
        return agent.status
    return call


def _drop_privileges():
    """Le fils passe au compte de la console (groupes, puis gid, puis uid,
    les trois ids réels/effectifs/sauvés) : il ne peut plus lire ni écrire
    que ce que la console peut lire ou écrire elle-même."""
    import grp
    import pwd
    try:
        pw = pwd.getpwnam(SERVICE_ACCOUNT)
    except KeyError:
        raise CliError("service-account-missing", f"no {SERVICE_ACCOUNT} account on this host: "
                       "the tool never works on the console state as root", EXIT_REFUSED) from None
    try:
        gid = grp.getgrnam(SERVICE_ACCOUNT).gr_gid
    except KeyError:
        gid = pw.pw_gid
    os.setgroups([gid])
    os.setresgid(gid, gid, gid)
    os.setresuid(pw.pw_uid, pw.pw_uid, pw.pw_uid)
    if os.getresuid() != (pw.pw_uid,) * 3 or os.getresgid() != (gid,) * 3:
        raise CliError("privilege-drop-failed", "could not drop to the console account", EXIT_FAIL)
    os.environ["HOME"] = pw.pw_dir
    os.umask(0o077)


def _pipe_channel(w, r):
    wf, rf = os.fdopen(w, "wb"), os.fdopen(r, "rb")

    def call(req):
        wf.write(json.dumps(req).encode() + b"\n")
        wf.flush()
        line = rf.readline(REQUEST_LINE_MAX * 16)
        if not line:
            raise CliError("secrets-agent-failed", "no answer from the root parent", EXIT_FAIL)
        return json.loads(line)
    return call


def _spawn_unprivileged(fn, handler):
    """fn() dans un fils passé au compte de la console ; ses appels à
    l'agent remontent par un tube au parent root, qui les passe à
    handler(demande) et renvoie l'état. Le demandeur est fixé par le parent
    (utilisateur de sudo). Rend le code de sortie du fils."""
    req_r, req_w = os.pipe()
    resp_r, resp_w = os.pipe()
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:                                        # pragma: no cover (fils, couvert par son code de sortie)
        code = EXIT_FAIL
        try:
            os.close(req_r)
            os.close(resp_w)
            _drop_privileges()
            global AGENT_CHANNEL
            AGENT_CHANNEL = _pipe_channel(req_w, resp_r)
            code = fn()
        except CliError as e:
            code = (refuse if e.exit_code == EXIT_REFUSED else fail)(e.code, str(e))
        except BaseException:                           # noqa: BLE001
            import traceback
            traceback.print_exc()
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code if isinstance(code, int) else EXIT_FAIL)
    os.close(req_w)
    os.close(resp_r)
    who = ARGS.actor or os.environ.get("SUDO_USER") or "root"
    with os.fdopen(req_r, "rb") as rin, os.fdopen(resp_w, "wb") as rout:
        while True:
            line = rin.readline(REQUEST_LINE_MAX)
            if not line:
                break
            try:
                req = json.loads(line)
                if isinstance(req, dict):
                    req["requested_by"] = who
                st = handler(req)
            except Exception as e:                      # noqa: BLE001 : rendu au fils, jamais propagé
                st = {"state": "failed", "code": "secrets-agent-failed",
                      "message": f"{type(e).__name__}", "steps": []}
            try:
                rout.write(json.dumps(st).encode() + b"\n")
                rout.flush()
            except BrokenPipeError:
                break
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def _console_account():
    import pwd
    try:
        return pwd.getpwnam(SERVICE_ACCOUNT)
    except KeyError:
        return None


def _console_controls(st, acct):
    """Vrai si le compte de la console possède cet objet ou peut l'écrire
    (groupe, ou tous sans sticky bit pour un répertoire)."""
    if acct is None:
        return False
    if st.st_uid == acct.pw_uid:
        return True
    if st.st_gid == acct.pw_gid and st.st_mode & stat.S_IWGRP:
        return True
    return bool(st.st_mode & stat.S_IWOTH) and not (stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX)


def _root_may_open(path, acct):
    """Relecture finale I6 : root n'ouvre que le fichier ordinaire d'un
    chemin absolu dont aucun composant n'est un lien ni n'est contrôlé par
    le compte de la console (sinon un lien posé dans `staged/` lui faisait
    lire un fichier de root). Le reste est ouvert par le fils, sans droit."""
    if not os.path.isabs(path):
        return False
    parts = Path(path).parts
    cur = Path(parts[0])
    try:
        for name in parts[1:]:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or _console_controls(st, acct):
                return False
            cur = cur / name
        st = os.lstat(cur)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and not _console_controls(st, acct)


def _preopen(args):
    """Fichiers de l'administrateur (chemins tapés après sudo) ouverts par
    root avant de quitter ses droits : le fils les lit ou les écrit par
    descripteur, jamais par chemin. Un chemin que la console contrôle est
    laissé au fils, qui l'ouvre sous le compte de la console."""
    acct = _console_account()
    for attr in ("ca", "bundle"):
        path = getattr(args, attr, None)
        if path and _root_may_open(path, acct):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                continue                # le fils le dira (il l'ouvre alors sans droit particulier)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or _console_controls(st, acct):
                os.close(fd)            # changé entre le contrôle et l'ouverture
                continue
            INPUT_FDS[path] = fd
    to = getattr(args, "to", None) if args.cmd == "offline-copy" else None
    if to:
        try:
            OUTPUT_FDS[to] = os.open(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NOCTTY, 0o600)
        except OSError as e:
            raise CliError("offline-copy-write", f"--to: {e.strerror} (a new file is required)", EXIT_REFUSED) \
                from None


def open_input(path):
    """Fichier d'entrée donné en argument : par le descripteur ouvert par
    root s'il y en a un, sinon par son chemin."""
    fd = INPUT_FDS.get(path)
    if fd is None:
        return open(path, "rb")
    os.lseek(fd, 0, os.SEEK_SET)
    return os.fdopen(os.dup(fd), "rb")


def read_input_text(path):
    with open_input(path) as f:
        return f.read(1 << 20).decode()


def _root_state_dir():
    """Répertoire d'état vu de root : HARVESTER_OPS_STATE_DIR ou le défaut,
    sans lire la configuration (chemin seulement, rien n'est ouvert)."""
    import cluster_decl
    return Path(os.path.abspath(os.environ.get("HARVESTER_OPS_STATE_DIR") or cluster_decl.DEFAULT_STATE_DIR))


def _main_as_root(args):
    if args.cmd in ROOT_DIRECT:
        return COMMANDS[args.cmd](args)
    if args.cmd in ROOT_REFUSED:
        return refuse("root-refused", f"`{args.cmd}` runs as the console account: "
                      f"sudo -u {SERVICE_ACCOUNT} harvester-secrets {args.cmd} ...")
    # revue 2.11.2 M-4 : root ne lit jamais le fichier de configuration
    # (`settings.state_dir`, point 370) ; variable d'environnement ou défaut
    # seulement, transmis au fils pour qu'il travaille dans le même répertoire
    state_dir = _root_state_dir()
    os.environ["HARVESTER_OPS_STATE_DIR"] = str(state_dir)
    _preopen(args)
    to = OUTPUT_FDS and next(iter(OUTPUT_FDS))
    rc = _spawn_unprivileged(lambda: _dispatch(args), _root_agent_call(state_dir))
    if to and rc != EXIT_OK:
        try:
            if os.fstat(OUTPUT_FDS[to]).st_size == 0:
                os.unlink(to)                           # fichier neuf resté vide : retiré
        except OSError:
            pass
    return rc


class CliError(Exception):
    def __init__(self, code, message, exit_code=EXIT_FAIL):
        super().__init__(message)
        self.code, self.exit_code = code, exit_code


def agent_ok(st):
    if st.get("state") != "done":
        raise CliError(st.get("code") or "secrets-agent-failed", st.get("message") or "agent failed", EXIT_FAIL)
    return st


# ---------------------------------------------------------------------------
# Vérifications avant activation (plan, « Mode A ») : chacune son résultat
# et sa raison ; rien n'est activé tant qu'une vérification est rouge
# ---------------------------------------------------------------------------
def run_checks(addr, ca, mount, prefix, cid, b1=False, wrap=None, use_creds=True, mutate=True, transit=False,
               precheck=False):
    res = []

    def put(cid_, ok, reason=""):
        res.append({"id": cid_, "ok": ok, "reason": reason})
        step(f"check-{cid_}", "done" if ok else ("skipped" if ok is None else "error"), reason)
        return ok

    try:
        u = __import__("urllib.parse").parse.urlparse(addr or "")
        loop = u.hostname in ("127.0.0.1", "localhost", "::1")
        if u.scheme not in ("https", "http") or (u.scheme == "http" and not loop) or not u.hostname:
            put("address", False, "https:// address required (http only on the loopback)")
            return res
        put("address", True, addr)
        c = oc.Client(addr, ca_pem=ca, timeout=10, actor=ARGS.actor or "service", action=ARGS.id)
        try:
            st = c.seal_status()
        except oc.OpenBaoError as e:
            put("tls", False, f"{e.code}: {e.detail}"[:200])
            return res
        put("tls", True, "server reached" + (", certificate checked" if u.scheme == "https" else ""))
        if not put("seal", bool(st.get("initialized")) and not st.get("sealed"),
                   "unsealed" if not st.get("sealed") else "sealed or not initialized"):
            return res
        if wrap is not None:
            try:
                _, info = c._request("POST", "sys/wrapping/lookup", {"token": wrap}, token=False, retry=False)
                path = ((info or {}).get("data") or {}).get("creation_path")
                put("wrap", path == pol.secret_id_path(cid),
                    "wrapped secret_id of the console role" if path == pol.secret_id_path(cid)
                    else f"wrapping token from another path: {path}")
            except oc.OpenBaoError as e:
                put("wrap", False, f"{e.code}: already unwrapped, expired or unknown")
        if not use_creds:
            return res
        if precheck:
            # relecture finale I7 (et tâche 13 : identifiants laissés par un
            # serveur précédent) : avant activation, la connexion est
            # « après » ; `enable` dépose puis refait toutes les vérifications
            put("login", None, "after activation: enable deposits the AppRole credentials, then checks "
                               "login, KV v2, capabilities and a test write before activating")
            return res
        if not creds_present():
            put("login", False, "AppRole credentials missing on this host")
            return res
        try:
            a = admin_client(addr, ca)
            put("login", True, "AppRole login")
        except oc.OpenBaoError as e:
            put("login", False, f"{e.code}: {e.detail}"[:200])
            return res
        v = a.kv_mount_version(mount)
        put("kv2", v == 2, f"{mount}: KV version {v}" if v else f"{mount}: no such mount")
        need = pol.required_capabilities(mount, prefix, cid, b1)
        if not transit:
            need = {p: c_ for p, c_ in need.items() if not p.startswith(("transit/", "auth/token/create/"))}
        got = a.capabilities(list(need))
        missing = sorted(p for p, caps in need.items() if not set(caps) <= set(got.get(p) or []))
        put("capabilities", not missing, "all paths allowed" if not missing
            else "missing: " + ", ".join(missing)[:200])
        if not mutate:
            put("roundtrip", None, "dry run: no write")
            return res
        probe = f"{prefix}/check/{secrets.token_hex(6)}"
        marker = secrets.token_hex(16)
        try:
            a.kv_put(mount, probe, {"probe": marker}, cas=0)
            ok = a.kv_get(mount, probe)[0].get("probe") == marker
            a.kv_delete_all(mount, probe)
            put("roundtrip", ok, "write, read back, destroy under the console prefix")
        except oc.OpenBaoError as e:
            put("roundtrip", False, f"{e.code}: {e.detail}"[:200])
        if transit:
            key = f"hops-{cid}-check"
            try:
                a.transit_create(key)
                put("transit", a.transit_roundtrip(key), "transit key created, encrypt and decrypt")
            except oc.OpenBaoError as e:
                put("transit", False, f"{e.code}: {e.detail}"[:200])
            try:
                t = a.token_create_child(pol.tf_role(cid), [pol.tf_role(cid)], "60s", entity_alias="tf-check")
                tc = oc.Client(addr, ca_pem=ca, timeout=10)
                tc.set_token(t)
                tc.revoke_self()
                put("tf-role", True, "child token role for OpenTofu")
            except oc.OpenBaoError as e:
                put("tf-role", False, f"{e.code}: {e.detail}"[:200])
        a.revoke_self()
    except oc.OpenBaoError as e:
        put("openbao", False, f"{e.code}: {e.detail}"[:200])
    return res


def all_green(res):
    return all(r["ok"] is not False for r in res) and any(r["ok"] for r in res)


# ---------------------------------------------------------------------------
# Sous-commandes
# ---------------------------------------------------------------------------
def cmd_status(args):
    s, raw = settings(), raw_settings()
    d = state() / "secrets-agent"
    try:
        last = json.loads((d / "status.json").read_text())
    except (OSError, ValueError):
        last = {}
    info = {"mode": s["mode"], "active": ss.openbao_active(s), "addr": s["addr"], "mount": s["mount"],
            "prefix": s["prefix"], "console_id": s["console_id"], "cache_ttl_min": s["cache_ttl_min"],
            "migrated": sorted(s.get("migrated") or {}), "credentials": creds_present(),
            "agent": (d / "agent.json").is_file(),
            "agent_last": {k: last.get(k) for k in ("op", "state", "message", "ended")} if last else None,
            "snapshot_dir": raw.get("snapshot_dir")}
    if info["active"]:
        try:
            h = oc.Client(s["addr"], ca_pem=ca_of(s.get("ca_file")), timeout=5).health()
            info["health"] = {"sealed": h.get("sealed"), "initialized": h.get("initialized")}
        except oc.OpenBaoError as e:
            info["health"] = {"error": e.code}
    if args.json:
        out(info)
    else:
        for k, v in info.items():
            print(f"{k}: {v}")
    return EXIT_OK


def cmd_assistant(args):
    doc = raw_settings()
    cid = ensure_console_id(doc)
    prefix = args.prefix or f"consoles/{cid}"
    try:
        cmds = pol.mode_a_commands(args.addr, args.mount, prefix, cid, args.console_cidr)
    except ValueError as e:
        return refuse("bad-input", str(e))
    out({"ok": True, "console_id": cid, "mount": args.mount, "prefix": prefix,
         "policy": pol.console_policy(args.mount, prefix, cid), "commands": cmds})
    return EXIT_OK


def _mode_target(args, s):
    if args.mode == "b1":
        return pol.B1_ADDR, ca_of(), pol.DEFAULT_MOUNT
    return args.addr or s["addr"], (read_input_text(args.ca) if args.ca else ca_of()), args.mount or s["mount"]


def cmd_check(args):
    s = settings()
    doc = raw_settings()
    cid = ensure_console_id(doc)
    addr, ca, mount = _mode_target(args, s)
    if args.mode == "a" and SPEC.get("ca_pem"):
        ca = SPEC["ca_pem"]
    prefix = args.prefix or s["prefix"] or f"consoles/{cid}"
    wrap = SPEC.get("wrap_token") or (sys.stdin.readline().strip() if args.wrapped_stdin else None)
    res = run_checks(addr, ca, mount, prefix, cid, b1=args.mode == "b1", wrap=wrap,
                     precheck=not ss.openbao_active(s),
                     mutate=not args.dry_run, transit=args.transit or args.mode == "b1")
    ok = all_green(res)
    out({"ok": ok, "checks": res, "dry_run": args.dry_run})
    return EXIT_OK if ok else EXIT_FAIL


def cmd_enable(args):
    doc = raw_settings()
    if ss.openbao_active(ss.load_settings(state())):
        return refuse("openbao-already-active", f"OpenBao is already active (mode {doc.get('mode')}); disable first")
    if args.mode == "a":
        return _enable_a(args, doc)
    return _enable_b1(args, doc)


def _enable_a(args, doc):
    if not args.addr or not args.role_id or not (args.wrapped_stdin or SPEC.get("wrap_token")):
        return refuse("bad-input", "mode a needs --addr, --role-id and --wrapped-stdin")
    wrap = SPEC.get("wrap_token") or sys.stdin.readline().strip()
    if not wrap:
        return refuse("bad-input", "no wrapping token on stdin")
    ca = read_input_text(args.ca) if args.ca else (SPEC.get("ca_pem") or None)
    cid = ensure_console_id(doc)
    mount = args.mount or pol.DEFAULT_MOUNT
    prefix = args.prefix or f"consoles/{cid}"
    try:
        pol.console_rules(mount, prefix, cid)
    except ValueError as e:
        return refuse("bad-input", str(e))
    pre = run_checks(args.addr, ca, mount, prefix, cid, wrap=wrap, use_creds=False)
    if not all_green(pre):
        out({"ok": False, "code": "check-failed", "checks": pre})
        return EXIT_FAIL
    if args.dry_run:
        out({"ok": True, "dry_run": True, "checks": pre, "would": ["deposit the secret_id (agent)",
                                                                    "run every check", "activate mode a"]})
        return EXIT_OK
    step("deposit", "running", "the agent unwraps and stores the secret_id")
    agent_ok(run_agent({"op": "store-secret-id", "console_id": cid, "addr": args.addr, "role_id": args.role_id,
                        "wrap_token": wrap, **({"ca_pem": ca} if ca else {})}))
    step("deposit", "done")
    res = run_checks(args.addr, ca_of(), mount, prefix, cid, transit=True)
    if not all_green(res):
        out({"ok": False, "code": "check-failed", "checks": res, "note": "credentials deposited, OpenBao NOT active"})
        return EXIT_FAIL
    doc.update(mode="a", addr=args.addr, mount=mount, prefix=prefix)
    save_settings(doc)
    step("activate", "done", f"mode a, {args.addr}")
    out({"ok": True, "mode": "a", "addr": args.addr, "console_id": cid, "checks": res})
    return EXIT_OK


def _stage_bundle(local):
    """Le paquet vérifié rangé dans <état>/secrets-agent/staged/ : répertoires
    ouverts sans suivre de lien (un lien posé à leur place est remplacé),
    fichier écrit sous un nom neuf puis renommé (un lien à son nom est
    remplacé, jamais suivi)."""
    import safe_fs as sf
    with sf.SafeDir.open_base(state()) as base, \
            base.makedirs("secrets-agent/staged", 0o750) as d:
        d.copy_from(str(local), local.name, 0o640)


def _enable_b1(args, doc):
    if not args.bundle:
        return refuse("bad-input", "mode b1 needs --bundle")
    src = Path(args.bundle)
    if not ob.NAME_RE.match(src.name):
        return refuse("bundle-bad-name", "not an OpenBao bundle name (harvester-ops-openbao-<version>-<tag>.tar.gz)")
    step("bundle", "running", "checking the OpenBao bundle")
    with tempfile.TemporaryDirectory(prefix="openbao-bundle-") as tmp:
        # copie privée d'abord (par le descripteur de root s'il y en a un),
        # vérifiée, puis rangée dans staged/ sans suivre de lien : c'est
        # cette copie vérifiée que l'agent revérifie
        local = Path(tmp) / src.name
        with open_input(args.bundle) as f, open(local, "wb") as o:
            shutil.copyfileobj(f, o, 1 << 20)
        try:
            info = ob.verify(local, Path(tmp) / "check", cosign_key=cosign_key())
        except ob.BundleError as e:
            return refuse(e.code, str(e))
        step("bundle", "done", f"OpenBao {info['version']} ({info['tag']}, {info['index_digest'][:19]})")
        if args.dry_run:
            out({"ok": True, "dry_run": True, "version": info["version"], "tag": info["tag"],
                 "would": ["stage the bundle", "install OpenBao B1 (agent)", "run every check", "activate mode b1"]})
            return EXIT_OK
        cid = ensure_console_id(doc)
        _stage_bundle(local)
    agent_ok(run_agent({"op": "b1-install", "console_id": cid, "bundle": src.name}))
    # décision 275 : la copie hors ligne de la clé se fait maintenant qu'elle
    # existe (offline-copy export, puis ack) ; migrer attend l'acquittement
    doc["offline_copy"] = {"pending": True, "since": int(time.time())}
    prefix = f"consoles/{cid}"
    res = run_checks(pol.B1_ADDR, ca_of(), pol.DEFAULT_MOUNT, prefix, cid, b1=True, transit=True)
    if not all_green(res):
        out({"ok": False, "code": "check-failed", "checks": res, "note": "B1 installed, OpenBao NOT active"})
        return EXIT_FAIL
    doc.update(mode="b1", addr=pol.B1_ADDR, mount=pol.DEFAULT_MOUNT, prefix=prefix)
    save_settings(doc)
    out({"ok": True, "mode": "b1", "addr": pol.B1_ADDR, "console_id": cid, "version": info["version"],
         "checks": res, "offline_copy": "pending: harvester-secrets offline-copy export, then ack"})
    return EXIT_OK


def cmd_upgrade_b1(args):
    """Mise à jour de l'image d'OpenBao B1 par un nouveau paquet (tâche 13 :
    l'opération `b1-upgrade` de l'agent n'avait aucun moyen d'être demandée).
    Paquet vérifié comme à la pose ; l'agent prend un instantané
    `pre-upgrade`, charge l'image, redémarre et revient à l'image d'avant si
    OpenBao ne se descelle pas. Une version plus ancienne est refusée."""
    if (settings().get("mode") or "local") != "b1":
        return refuse("b1-only", "OpenBao B1 is not the active mode")
    src = Path(args.bundle)
    if not ob.NAME_RE.match(src.name):
        return refuse("bundle-bad-name", "not an OpenBao bundle name (harvester-ops-openbao-<version>-<tag>.tar.gz)")
    step("bundle", "running", "checking the OpenBao bundle")
    with tempfile.TemporaryDirectory(prefix="openbao-bundle-") as tmp:
        local = Path(tmp) / src.name
        with open_input(args.bundle) as f, open(local, "wb") as o:
            shutil.copyfileobj(f, o, 1 << 20)
        try:
            info = ob.verify(local, Path(tmp) / "check", cosign_key=cosign_key())
        except ob.BundleError as e:
            return refuse(e.code, str(e))
        step("bundle", "done", f"OpenBao {info['version']} ({info['tag']}, {info['index_digest'][:19]})")
        if _eso_doc(raw_settings())["listener"] and not re.search(r"^__ESO_LISTENER__$", info.get("template") or "",
                                                                   re.M):
            # revue 8-10 I-4 : l'agent refuse aussi ; dit ici avant de déposer le paquet
            return refuse("eso-listener-template", "this OpenBao bundle was built before 2.10.0: its template has "
                          "no ESO listener while the listener is on. Build the bundle with harvester-ops 2.10.0 "
                          "or later (harvester-secrets bundle), or remove External Secrets first "
                          "(harvester-secrets eso remove --all)")
        if args.dry_run:
            out({"ok": True, "dry_run": True, "version": info["version"], "tag": info["tag"],
                 "would": ["stage the bundle", "pre-upgrade snapshot, new image, restart (agent)"]})
            return EXIT_OK
        _stage_bundle(local)
    agent_ok(run_agent({"op": "b1-upgrade", "bundle": src.name}))
    out({"ok": True, "version": info["version"], "tag": info["tag"]})
    return EXIT_OK


def tf_workspaces_dir():
    """Racine des espaces Terraform de la console : la variable, sinon celle
    que la console a écrite au démarrage (revue m12), sinon `<état>/terraform`."""
    return ss.tf_workspaces_dir()


def encrypted_states(root=None):
    """Identifiants des déclarations dont l'état est chiffré (voir
    secret_store.encrypted_states)."""
    return ss.encrypted_states(root or tf_workspaces_dir())


def cmd_disable(args):
    doc = raw_settings()
    migrated = sorted((doc.get("migrated") or {}))
    if migrated:
        return refuse("classes-still-migrated", "bring these classes back first (migrate --to local): "
                      + ", ".join(migrated), classes=migrated)
    # 2.9.0 (tâche 9) : un état chiffré deviendrait illisible sans OpenBao
    enc = encrypted_states()
    if enc:
        return refuse("tf-states-encrypted", "put these declaration states back in clear text first "
                      "(POST /api/tf-declarations/<id>/decrypt-state): " + ", ".join(enc), declarations=enc)
    was = doc.get("mode") or "local"
    if args.remove_b1 and was != "b1":
        return refuse("bad-input", "--remove-b1 only in mode b1")
    # revue I4 des tâches 9-10 : les secrets des déroulés arrêtés (gardés
    # dans OpenBao pour la reprise, décision 262) sont effacés avant : le
    # balayage ne tourne plus une fois OpenBao désactivé. Leur reprise
    # redemandera les secrets (comportement 2.4.0).
    runs, bao = [], None
    if ss.openbao_active(settings()):
        try:
            bao = admin_store()
            runs = bao.children(ss.PLAN_RUN)
        except (ss.SecretError, oc.OpenBaoError) as e:
            if not args.leave_plan_secrets:
                return refuse("plan-secrets-unchecked", "the secrets of stopped plan runs cannot be listed "
                              f"({getattr(e, 'code', '?')}): bring OpenBao back, or disable with "
                              "--leave-plan-secrets and erase them on the server")
            step("plan-secrets", "warn", "secrets of stopped plan runs left on the server (not listed)")
    if args.dry_run:
        out({"ok": True, "dry_run": True, "mode": was, "plan_runs": runs,
             "would": (["erase the secrets of stopped plan runs"] if runs else []) + ["back to local files"]
             + (["remove OpenBao B1 (agent, data kept aside)"] if args.remove_b1 else [])})
        return EXIT_OK
    erased = []
    for rid in runs:
        try:
            bao.delete_tree(ss.PLAN_RUN, rid, actor=ARGS.actor, action=ARGS.id)
            erased.append(rid)
            step(f"plan-run-{rid}", "done", "secrets of the run erased")
        except ss.SecretError as e:
            return fail(e.code, f"secrets of the plan run {rid} not erased; OpenBao stays active")
    doc = raw_settings()
    doc.update(mode="local", addr=None)
    save_settings(doc)
    step("disable", "done", "local files")
    if args.remove_b1:
        agent_ok(run_agent({"op": "b1-remove"}))
    out({"ok": True, "mode": "local", "was": was, "plan_runs_erased": erased})
    return EXIT_OK


def _sha(v):
    return hashlib.sha256(v.encode()).hexdigest()


def _drop_cache(bao, cls, path):
    with bao._lock:
        for r in [r for r in bao._cache if r.startswith(f"openbao:{cls}/{path}#")]:
            del bao._cache[r]


def _write_cas0(bao, cls, path, want, actor=None, action=None, dry_run=False, replace=False):
    """Écrit les champs `want` d'un chemin avec `cas=0` (plan, « Migration »).
    Refus de `cas` : OpenBao rend le même 400 que la valeur soit la même ou
    non (essai 5), la valeur rangée est donc relue et comparée par SHA-256 en
    mémoire, champ par champ. Rend {champ: written|resumed|conflict} ; un
    champ absent d'un chemin qui existe (reprise d'une classe à plusieurs
    champs) est ajouté par une écriture à la version courante."""
    c = bao._client(actor, action)
    kv = bao._kv(cls, path)
    if dry_run:
        data, _m = bao._read(cls, path, actor, action)
        data = data or {}
        return {f: ("write" if f not in data else "resume" if _sha(data[f]) == _sha(v) else "conflict")
                for f, v in want.items()}
    try:
        try:
            w = c.kv_put(bao.mount, kv, dict(want), cas=0,
                         custom_metadata=ss.version_metadata({}, 1, cls, actor, action))
            bao.last_metadata_error = getattr(w, "metadata_error", None)
            return {f: "written" for f in want}
        except oc.OpenBaoError as e:
            if e.code != "openbao-cas-conflict":
                raise
        try:
            data, _m = c.kv_get(bao.mount, kv)
        except oc.OpenBaoError as e:
            if e.code != "openbao-missing":
                raise
            data = {}                       # dernière version supprimée ou détruite
    except oc.OpenBaoError as e:
        raise (bao._failed(e, cls, path) or ss.SecretError(e.code, cls, path, e.detail)) from None
    out = {}
    for f, v in want.items():
        if f in data and _sha(data[f]) != _sha(v) and replace:
            # remplacement demandé par l'exploitant pour CE nom (revue M2) :
            # écrit à la version courante, l'ancienne valeur reste une version
            # précédente dans OpenBao (`versions`, `rollback`), jamais détruite
            bao.put(cls, path, f, v, actor=actor, action=action)
            out[f] = "replaced"
        elif f in data:
            out[f] = "resumed" if _sha(data[f]) == _sha(v) else "conflict"
        else:
            bao.put(cls, path, f, v, actor=actor, action=action)
            out[f] = "written"
    return out


def migrate_class(bao, fs, cls, name=None, dry_run=False, actor=None, action=None, replace=False):
    """Migration d'une classe vers OpenBao (plan, « Migration ») : pour
    chaque chemin, écriture `cas=0` ; refus de `cas` -> valeur relue et
    comparée (identique : reprise sans écriture ; différente : conflit, local
    intact) ; relecture hors cache, SHA-256 comparés, PUIS la valeur locale
    devient la référence (l'adaptateur garde l'original). Un secret trop gros,
    hors du répertoire d'état ou sans déclaration reste local. Une panne
    d'OpenBao ou une relecture différente arrête la classe : ce qui est fait
    reste fait (références), le reste est intact, une relance reprend.
    Rend (faits, erreurs)."""
    ad = sc.adapter(cls)
    done, errors = [], []
    groups = {}
    for path, field in ad.list_local(fs):
        if name and path.split("/")[0] != name:
            continue
        label = f"{cls}/{path}#{field}"
        value = ad.read_local(fs, path, field)
        if value is None or ss.is_ref(value):
            step(f"migrate-{cls}", "skipped", f"{label}: already a reference or empty")
            continue
        if len(value.encode()) > ss.VALUE_MAX:
            errors.append({"secret": label, "code": "secret-too-big"})
            step(f"migrate-{cls}", "error", f"{label}: secret-too-big, stays local")
            continue
        why = ad.eligible(fs, path, field) if ad.eligible else None
        if why:
            errors.append({"secret": label, "code": why})
            step(f"migrate-{cls}", "error", f"{label}: {why}, stays local")
            continue
        groups.setdefault(path, []).append((field, value, label))
    for path, items in groups.items():
        want = {f: v for f, v, _l in items}
        try:
            status = _write_cas0(bao, cls, path, want, actor, action, dry_run, replace)
        except ss.SecretError as e:
            for _f, _v, label in items:
                errors.append({"secret": label, "code": e.code})
            step(f"migrate-{cls}", "error", f"{cls}/{path}: {e.code}, local kept")
            if e.code in ss.DOWN_CODES:
                break                        # OpenBao ne répond plus : la classe s'arrête
            continue
        if dry_run:
            for f, _v, label in items:
                done.append({"secret": label, "would": status[f]})
            continue
        _drop_cache(bao, cls, path)
        try:
            back, _m = bao._read(cls, path, actor, action)
        except ss.SecretError as e:
            errors += [{"secret": label, "code": e.code} for _f, _v, label in items]
            step(f"migrate-{cls}", "error", f"{cls}/{path}: read back failed ({e.code}), local kept")
            break
        stop = False
        for f, v, label in items:
            if status[f] == "conflict":
                errors.append({"secret": label, "code": "openbao-cas-conflict"})
                step(f"migrate-{cls}", "error", f"{label}: another value already in OpenBao, local kept "
                     f"(see `versions`; to replace it: migrate --name {path.split('/')[0]} --replace-existing)")
                continue
            if not back or _sha(back.get(f, "")) != _sha(v):
                errors.append({"secret": label, "code": "migrate-readback-mismatch"})
                step(f"migrate-{cls}", "error", f"{label}: read back differs, local kept, class stopped")
                stop = True
                break
            ref = ss.make_ref(cls, path, f, "openbao")
            try:
                ad.write_ref(fs, path, f, ref, v, action)
            except TypeError:                # adaptateur simulé (fs, path, field, ref)
                ad.write_ref(fs, path, f, ref)
            except (ValueError, KeyError, OSError) as e:
                errors.append({"secret": label, "code": "local-reference-failed"})
                step(f"migrate-{cls}", "error", f"{label}: local value not replaced ({type(e).__name__}), "
                      "local kept")
                continue
            resumed = status[f] == "resumed"
            done.append({"secret": label, "resumed": resumed, **({"replaced": True} if status[f] == "replaced"
                                                                  else {})})
            step(f"migrate-{cls}", "running", f"{label}: " + (
                "already there" if resumed else
                "migrated, the other value is kept as the previous version" if status[f] == "replaced"
                else "migrated"))
        if stop:
            break
    return done, errors


def restore_class(bao, fs, cls, name=None, dry_run=False, actor=None, action=None):
    """Retour en local : la valeur relue dans OpenBao est réécrite en local
    (0600), relue, et seulement alors détruite dans OpenBao."""
    ad = sc.adapter(cls)
    done, errors = [], []
    for path, field in ad.list_local(fs):
        if name and path.split("/")[0] != name:
            continue
        ref = ad.read_local(fs, path, field)
        if not ss.is_openbao_ref(ref):
            continue
        if dry_run:
            done.append({"secret": ref, "would": "restore"})
            continue
        try:
            value = bao.get(ref, actor)
        except ss.SecretMissing:
            errors.append({"secret": ref, "code": "openbao-missing"})
            step(f"restore-{cls}", "error", f"{ref}: absent from OpenBao, reference kept")
            continue
        except ss.SecretError as e:
            errors.append({"secret": ref, "code": e.code})
            step(f"restore-{cls}", "error", f"{ref}: {e.code}, reference kept")
            if e.code in ss.DOWN_CODES:
                break
            continue
        try:
            ad.restore_local(fs, path, field, value)
        except NotImplementedError:
            errors.append({"secret": ref, "code": "class-adapter-pending"})
            break
        except (ValueError, KeyError, OSError) as e:
            errors.append({"secret": ref, "code": "restore-local-failed"})
            step(f"restore-{cls}", "error", f"{ref}: local write failed ({type(e).__name__}), kept in OpenBao")
            continue
        if ad.read_local(fs, path, field) != value:
            errors.append({"secret": ref, "code": "restore-readback-mismatch"})
            step(f"restore-{cls}", "error", f"{ref}: local read back differs, kept in OpenBao")
            break
        try:
            bao.delete(ref, actor=actor, action=action)
        except ss.SecretError as e:
            errors.append({"secret": ref, "code": e.code})
            step(f"restore-{cls}", "error", f"{ref}: local again, not yet removed from OpenBao ({e.code})")
            continue
        done.append({"secret": ref})
        step(f"restore-{cls}", "running", f"{ref}: back to local")
    return done, errors


def _refs_left(fs, cls):
    ad = sc.adapter(cls)
    return [f"{cls}/{p}#{f}" for p, f in ad.list_local(fs) if ss.is_openbao_ref(ad.read_local(fs, p, f))]


def _kubeconfig_gate(doc):
    """Point 255 : la classe `kubeconfig` (sans elle, plus aucun cluster) ne
    migre qu'après une autre classe migrée et une panne simulée réussie."""
    others = [c for c in (doc.get("migrated") or {}) if c != "kubeconfig"]
    if not others:
        return "migrate another class first (replication-notify, rancher-oidc, ...)"
    ot = doc.get("outage_test") or {}
    if not ot.get("ok_at"):
        return "run a simulated outage first (harvester-secrets outage-test)"
    # l'essai vaut pour le serveur et le mode d'alors (revue M7)
    if (ot.get("addr"), ot.get("mode")) != (doc.get("addr"), doc.get("mode")):
        return "the OpenBao server or mode changed since the simulated outage: run it again"
    return None


def cmd_migrate(args):
    s = settings()
    classes = args.cls or []
    if len(classes) != 1:
        return refuse("one-class-per-action", "give exactly one --class (one action per class)")
    c = classes[0]
    try:
        sc.require_migratable(c)
    except (sc.NotMigratable, ValueError):
        return refuse("class-not-migratable", f"{c} cannot move to OpenBao")
    if c == "plan-run":
        return refuse("class-not-migratable", "plan-run has nothing to migrate (new runs go to OpenBao)")
    if args.to == "openbao" and not args.dry_run and (raw_settings().get("offline_copy") or {}).get("pending"):
        return refuse("offline-copy-ack-required", "keep the offline copy of the unseal key first "
                      "(harvester-secrets offline-copy export, then offline-copy ack --key-id ID)")
    if args.replace_existing and (args.to != "openbao" or not args.name):
        return refuse("replace-needs-name", "--replace-existing replaces one named secret: "
                      "give --to openbao and --name")
    doc = raw_settings()
    if args.to == "openbao" and c == "kubeconfig" and not args.dry_run:
        why = _kubeconfig_gate(doc)
        if why:
            return refuse("kubeconfig-gate", why)
    bao = admin_store(s)
    fs = ss.FileStore(state())
    if args.to == "openbao" and not args.dry_run:
        # marque posée AVANT le premier secret : un écrivain de la console
        # qui écrit pendant la migration range sa valeur dans OpenBao au lieu
        # de réécrire le fichier local que la migration remplace (revue I2) ;
        # recalculée en fin d'action
        doc = raw_settings()
        mig = doc.setdefault("migrated", {})
        if c not in mig:
            mig[c] = {"at": int(time.time()), "by": ARGS.actor or "cli", "action": ARGS.id or "",
                      "complete": False}
            save_settings(doc)
    if args.to == "openbao":
        done, errors = migrate_class(bao, fs, c, args.name, args.dry_run, ARGS.actor, ARGS.id,
                                     replace=args.replace_existing)
    else:
        done, errors = restore_class(bao, fs, c, args.name, args.dry_run, ARGS.actor, ARGS.id)
    if not args.dry_run:
        # une classe dont un secret est une référence est migrée (même en
        # partie) : `disable` refusé, les nouveaux secrets vont dans OpenBao
        # aller sans erreur : la classe est marquée même sans aucun secret
        # local (une classe vide migrée range ses secrets nouveaux dans
        # OpenBao) ; seul le retour en local (ou `disable`) retire la marque
        left = _refs_left(fs, c)
        doc = raw_settings()
        mig = doc.setdefault("migrated", {})
        if left or (args.to == "openbao" and not errors):
            prev = mig.get(c) or {}
            mig[c] = {"at": prev.get("at") or int(time.time()), "by": prev.get("by") or ARGS.actor or "cli",
                      "action": prev.get("action") or ARGS.id or "", "complete": not errors}
        else:
            mig.pop(c, None)
        save_settings(doc)
        step("class", "done", f"{c}: {len(left)} secret(s) in OpenBao")
    out({"ok": not errors, "to": args.to, "dry_run": args.dry_run, "classes": {c: {"done": done, "errors": errors}}})
    return EXIT_OK if not errors else EXIT_FAIL


def cmd_confirm(args):
    """Efface les originaux gardés d'une classe migrée (confirmation), ou
    ceux de plus de `--older-than-days` jours (délai de garde, lancé par la
    tâche de fond de la console). Un original n'est effacé que si OpenBao
    rend encore le secret qui l'a remplacé."""
    doc = raw_settings()
    try:
        sc.require_migratable(args.cls)
    except (sc.NotMigratable, ValueError):
        return refuse("class-not-migratable", f"{args.cls} has no originals")
    fs = ss.FileStore(state())
    ad = sc.adapter(args.cls)
    originals = ad.originals(fs) if ad.originals else []
    if args.cls not in (doc.get("migrated") or {}) and not originals:
        return refuse("class-not-migrated", f"{args.cls} is not migrated")
    now = time.time()
    due = [o for o in originals
           if args.older_than_days is None or now - float(o.get("at") or 0) >= args.older_than_days * 86400]
    bao = admin_store() if due else None
    erased, errors = 0, []
    for o in due:
        label = f"{args.cls}/{o['path']}#{o['field']}"
        local = ad.read_local(fs, o["path"], o["field"])
        expected = ss.make_ref(args.cls, o["path"], o["field"], "openbao")
        if local != expected:
            # la valeur locale n'est plus la référence de cet original
            # (déclaration réécrite, fichier remplacé) : l'original n'est
            # effacé que s'il porte la valeur locale actuelle (revue I1)
            same = local is not None and not ss.is_ref(local) and ad.original_value is not None \
                and ad.original_value(fs, o["path"], o["field"]) == local
            if not same:
                errors.append({"secret": label, "code": "original-kept-local-changed"})
                step("confirm", "error", f"{label}: local value is not its reference, original kept")
                continue
        else:
            try:
                bao.get(local, ARGS.actor)
            except ss.SecretMissing:
                errors.append({"secret": label, "code": "openbao-missing"})
                step("confirm", "error", f"{label}: absent from OpenBao, original kept")
                continue
            except ss.SecretError as e:
                errors.append({"secret": label, "code": e.code})
                step("confirm", "error", f"{label}: {e.code}, original kept")
                if e.code in ss.DOWN_CODES:
                    break
                continue
        try:
            gone = ad.erase_original(fs, o["path"], o["field"])
        except ValueError:
            errors.append({"secret": label, "code": "originals-registry-unsafe"})
            step("confirm", "error", f"{label}: unsafe path in the originals registry, nothing erased")
            continue
        if gone:
            erased += 1
            step("confirm", "running", f"{label}: original erased")
    doc = raw_settings()
    if args.cls in (doc.get("migrated") or {}) and not errors and len(due) == len(originals):
        doc["migrated"][args.cls]["confirmed"] = int(now)
        save_settings(doc)
    out({"ok": not errors, "class": args.cls, "originals_erased": erased,
         "originals_kept": len(originals) - erased, "errors": errors})
    return EXIT_OK if not errors else EXIT_FAIL


def cmd_outage_test(args):
    """Panne simulée (point 255) : un secret d'une classe migrée est lu
    (cache chaud), puis la connexion est coupée le temps d'une lecture :
    la valeur doit venir du cache (état « dégradé »), et une lecture à
    froid doit être refusée avec la classe et le nom, sans repli local."""
    s = settings()
    doc = raw_settings()
    fs = ss.FileStore(state())
    ref = next((r for c in (doc.get("migrated") or {}) for r in _refs_left(fs, c)), None)
    if ref is None:
        return refuse("class-not-migrated", "migrate a class first: the test reads one of its secrets")
    bao = admin_store(s)
    ref = f"openbao:{ref}"
    cls, path, _f = ss.parse_ref(ref)
    checks = []
    warm = _sha(bao.get(ref, ARGS.actor))
    real = bao._factory

    def cut(actor=None, action=None):
        # adresse sans serveur (port 9, discard) : la requête échoue au réseau
        c = oc.Client(OUTAGE_ADDR, timeout=5, retry_delays=(), actor=actor or "service", action=action)
        c.set_token("outage-test")
        return c
    bao._factory = cut
    try:
        served = _sha(bao.get(ref, ARGS.actor))
        try:
            bao._read(cls, path)             # lecture à froid : met l'état à jour
        except ss.SecretError:
            pass
        st = bao.status()
        checks.append({"id": "cache", "ok": served == warm and st.get("state") == "degraded",
                       "reason": f"state {st.get('state')}"})
        bao.clear_cache()
        try:
            bao.get(ref, ARGS.actor)
            checks.append({"id": "cold-refused", "ok": False, "reason": "a value was served without OpenBao"})
        except ss.SecretError as e:
            checks.append({"id": "cold-refused", "ok": e.code == "openbao-unreachable" and e.cls == cls,
                           "reason": e.code})
        except ss.SecretMissing:
            checks.append({"id": "cold-refused", "ok": False, "reason": "missing instead of unreachable"})
    finally:
        bao._factory = real
    ok = all(c["ok"] for c in checks)
    for c in checks:
        step(f"outage-{c['id']}", "done" if c["ok"] else "error", c["reason"])
    if ok:
        doc = raw_settings()
        doc["outage_test"] = {"ok_at": int(time.time()), "by": ARGS.actor or "cli",
                              "addr": doc.get("addr"), "mode": doc.get("mode")}
        save_settings(doc)
    out({"ok": ok, "checks": checks})
    return EXIT_OK if ok else EXIT_FAIL


def cmd_offline_copy(args):
    """Décision 275 : copie hors ligne de la clé de descellement de B1.
    `export` la remet une fois (fichier lu par la console pour un seul
    téléchargement, ou copié par `--to` puis effacé), `done` efface la copie
    remise, `ack` acquitte la copie gardée de la clé en service (refusé
    tant qu'elle n'a pas été remise). Jamais la clé dans la sortie."""
    s = settings()
    if s.get("mode") != "b1":
        return refuse("b1-only", "the unseal key belongs to mode B1")
    if args.what == "export":
        st = agent_ok(run_agent({"op": "export-unseal-key"}))
        key_id = (st.get("info") or {}).get("key_id")
        if args.to:
            src = ss.openbao_dir() / "unseal-export.key"
            try:
                data = src.read_bytes()
                fd = OUTPUT_FDS.get(args.to)
                if fd is None:
                    fd = os.open(args.to, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                                 0o600)
                else:
                    fd = os.dup(fd)             # ouvert par root (fichier neuf de l'administrateur)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
            except OSError as e:
                agent_ok(run_agent({"op": "export-unseal-key-done"}))
                return fail("offline-copy-write", f"copy not written ({type(e).__name__}); nothing kept")
            agent_ok(run_agent({"op": "export-unseal-key-done"}))
            step("offline-copy", "done", f"key {key_id} copied; store it offline, then offline-copy ack")
        out({"ok": True, "key_id": key_id, "copied": bool(args.to)})
        return EXIT_OK
    if args.what == "done":
        agent_ok(run_agent({"op": "export-unseal-key-done"}))
        out({"ok": True})
        return EXIT_OK
    if not args.key_id:
        return refuse("bad-input", "offline-copy ack needs --key-id")
    st = agent_ok(run_agent({"op": "ack-offline-copy", "key_id": args.key_id}))
    doc = raw_settings()
    doc["offline_copy"] = {"pending": False, "key_id": args.key_id, "acked_at": int(time.time()),
                           "by": ARGS.actor or "cli"}
    save_settings(doc)
    out({"ok": True, "key_id": args.key_id, "acked": True})
    return EXIT_OK


def cmd_versions(args):
    if not ss.is_openbao_ref(args.ref):
        return refuse("bad-input", "an openbao: reference is required")
    out({"ok": True, "ref": args.ref, "versions": admin_store().versions(args.ref)})
    return EXIT_OK


def cmd_rollback(args):
    if not ss.is_openbao_ref(args.ref):
        return refuse("bad-input", "an openbao: reference is required")
    bao = admin_store()
    _b, cls, path, field = ss.parse_ref_full(args.ref)
    c = bao._client(ARGS.actor, ARGS.id)
    try:
        data, _m = c.kv_get(bao.mount, bao._kv(cls, path), version=args.version)
    except oc.OpenBaoError as e:
        return fail(e.code, f"version {args.version} unreadable: {e.detail}"[:200])
    if field not in data:
        return fail("openbao-missing", f"version {args.version} has no field {field}")
    if args.dry_run:
        out({"ok": True, "dry_run": True, "ref": args.ref, "would": f"write version {args.version} again"})
        return EXIT_OK
    bao.put(cls, path, field, data[field], actor=ARGS.actor, action=ARGS.id)
    out({"ok": True, "ref": args.ref, "from_version": args.version})
    return EXIT_OK


def _rotate_ssh_kvm(args, s):
    """Point 260 : rotation de la clé SSH d'un hôte KVM (kvm_host.rotate_key),
    sous le verrou des déclarations d'hôtes. Clé locale ou dans OpenBao ; les
    copies de travail vont sur tmpfs quand OpenBao est actif, sinon dans un
    répertoire privé de l'état ; effacées à la fin."""
    import kvm_decl
    import kvm_host
    name = args.target or ""
    try:
        kvm_decl.decl_path(state(), name)
    except kvm_decl.DeclError:
        return refuse("bad-input", "rotate ssh-kvm HOST: declared KVM host name expected")
    sd = state()
    try:
        with kvm_decl.decl_lock(sd):
            try:
                decl = kvm_decl.load(sd, name)
            except FileNotFoundError:
                return refuse("not-found", f"no KVM host {name}")
            value = decl["ssh_key"]
            in_bao = isinstance(value, str) and value.startswith("openbao:")
            if args.dry_run:
                out({"ok": True, "dry_run": True, "host": name, "store": "openbao" if in_bao else "local",
                     "would": ["new key pair", "new public key added with the current key",
                               "test login with the new key", "new key stored",
                               "old public key removed with the new key"]})
                return EXIT_OK
            bao = admin_store(s) if in_bao else None
            if in_bao:
                old_text = bao.get(value, ARGS.actor)
            else:
                old_text = kvm_decl.resolve(sd, value).read_text()
            base = ss.secret_files_dir(s) if ss.openbao_active(s) else kvm_decl.ssh_dir(sd)
            Path(base).mkdir(parents=True, exist_ok=True, mode=0o700)
            work = Path(tempfile.mkdtemp(prefix="rotate-", dir=str(base)))
            try:
                old_key, new_key = work / "old", work / "new"
                fd = os.open(old_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(old_text if old_text.endswith("\n") else old_text + "\n")
                stamp = time.strftime("%Y%m%d", time.gmtime())
                r = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                                    f"harvester-ops {name} {stamp}", "-f", str(new_key)],
                                   capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
                o = subprocess.run(["ssh-keygen", "-y", "-f", str(old_key)], capture_output=True, text=True,
                                   timeout=30, stdin=subprocess.DEVNULL)
                if r.returncode != 0 or o.returncode != 0:
                    return fail("ssh-keygen-failed", "ssh-keygen could not make or read a key")
                new_text = new_key.read_text()
                new_pub = (work / "new.pub").read_text().strip()

                def put(text):
                    if in_bao:
                        bao.put("ssh-kvm", name, "private_key", text, actor=ARGS.actor, action=ARGS.id)
                    else:
                        kvm_decl.write_key(sd, name, text)
                res = kvm_host.rotate_key(decl, sd, old_key, new_key, o.stdout.strip(), new_pub,
                                          lambda: put(new_text), lambda: put(old_text), step=step,
                                          runner=ROTATE_RUNNER or subprocess.run)
            finally:
                shutil.rmtree(work, ignore_errors=True)
    except TimeoutError as e:
        return refuse("kvm-busy", str(e))
    except kvm_host.KvmError as e:
        return fail(f"kvm-{e.kind}", f"key rotation of {name} failed, previous key kept: {e.message}"[:300])
    out({"ok": True, "rotated": "ssh-kvm", "host": name, "old_refused": res["old_refused"],
         "store": "openbao" if in_bao else "local"})
    return EXIT_OK


def cmd_rotate(args):
    s = settings()
    if args.what == "ssh-kvm":
        return _rotate_ssh_kvm(args, s)
    if not ss.openbao_active(s):
        return refuse("openbao-inactive", "OpenBao is not active")
    if args.what == "secret-id":
        if args.dry_run:
            out({"ok": True, "dry_run": True, "would": "new secret_id, test login, then old one destroyed"})
            return EXIT_OK
        st = agent_ok(run_agent({"op": "rotate-secret-id"}))
        out({"ok": True, "rotated": "secret-id", "message": st.get("message")})
        return EXIT_OK
    if args.what == "unseal-key":
        if s["mode"] != "b1":
            return refuse("b1-only", "the unseal key belongs to mode B1")
        if args.dry_run:
            out({"ok": True, "dry_run": True, "would": "new key, restart, sys/rotate/root, snapshot, old key retired"})
            return EXIT_OK
        st = agent_ok(run_agent({"op": "rotate-unseal-key"}))
        doc = raw_settings()
        doc["offline_copy"] = {"pending": True, "since": int(time.time())}
        save_settings(doc)
        out({"ok": True, "rotated": "unseal-key", "message": st.get("message"),
             "offline_copy": "pending: harvester-secrets offline-copy export, then ack"})
        return EXIT_OK
    if args.what == "transit":
        try:
            key = pol.tf_key(s["console_id"], args.target or "")
        except ValueError as e:
            return refuse("bad-input", str(e))
        if args.dry_run:
            out({"ok": True, "dry_run": True, "would": f"rotate transit key {key} (older states stay readable)"})
            return EXIT_OK
        admin_client(s=s).transit_rotate(key)
        out({"ok": True, "rotated": "transit", "key": key})
        return EXIT_OK
    return refuse("bad-input", "unknown rotation")


KEY_ID_RE = re.compile(r"^hops-[0-9]{8}-[0-9]{1,4}$")


def agent_health():
    """`health.json` de l'agent (sans valeur) : clé en service, ses
    instantanés, place du volume d'audit, âge du secret_id."""
    try:
        doc = json.loads((state() / "secrets-agent" / "health.json").read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def snapshot_files(dest):
    """Instantanés d'un répertoire : fichiers ordinaires au nom attendu, du
    plus ancien au plus récent (la date est dans le nom)."""
    out = []
    try:
        names = os.listdir(dest)
    except OSError:
        return out
    for n in sorted(names):
        if not SNAP_RE.match(n):
            continue
        try:
            st = os.lstat(os.path.join(dest, n))
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out.append({"file": n, "bytes": st.st_size, "at": int(st.st_mtime)})
    return out


def _snapshot_dest(raw, given=None):
    dest = Path(given or raw.get("snapshot_dir") or "")
    if not dest.is_absolute() or not dest.is_dir():
        raise CliError("bad-input", "give --dest (an existing absolute directory) or set snapshot_dir", EXIT_REFUSED)
    try:
        dest.resolve().relative_to(state().resolve())
        raise CliError("snapshot-in-state-dir", "never in the state directory (it is backed up with the console)",
                       EXIT_REFUSED)
    except ValueError:
        pass
    return dest


def cmd_snapshot(args):
    """Instantané raft de B1 (point 259) : `openbao-<date>-<clé>.snap` 0600
    dans le répertoire réglé (jamais sous l'état), la clé de descellement en
    service dans le nom (lue dans l'état de l'agent, sans valeur) ; les
    plus anciens au-delà de `snapshot_keep` (14) effacés. Résultat gardé
    dans les réglages (dernier réussi, dernière erreur)."""
    s, raw = settings(), raw_settings()
    if s["mode"] != "b1" or not ss.openbao_active(s):
        return refuse("b1-only", "snapshots are taken in mode B1 (in mode A the server belongs to you)")
    lo, hi = ss.SNAPSHOT_KEEP_RANGE
    if args.keep is not None and not lo <= args.keep <= hi:
        return refuse("bad-input", f"--keep: between {lo} and {hi}")

    def record(**kw):
        doc = raw_settings()
        doc["snapshots"] = dict(doc.get("snapshots") or {}, **kw)
        save_settings(doc)
    # relecture finale I8 : tout échec est rangé, refus compris (répertoire
    # disparu, erreur imprévue) ; sinon le fil de fond relance sans fin
    try:
        return _snapshot_take(args, s, raw, record)
    except CliError as e:
        if not args.dry_run:
            record(last_error=e.code, last_error_at=int(time.time()))
        raise
    except Exception as e:                       # noqa: BLE001 : rangé puis relevé
        if not args.dry_run:
            record(last_error=type(e).__name__, last_error_at=int(time.time()))
        raise


def _snapshot_take(args, s, raw, record):
    dest = _snapshot_dest(raw, args.dest)
    key = str(agent_health().get("current_key") or "")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = f"openbao-{stamp}-{key}.snap" if KEY_ID_RE.match(key) else f"openbao-{stamp}.snap"
    keep = args.keep if args.keep is not None else s["snapshot_keep"]
    if args.dry_run:
        out({"ok": True, "dry_run": True, "file": name, "keep": keep})
        return EXIT_OK
    try:
        n = admin_client(s=s).raft_snapshot(str(dest / name))
    except (oc.OpenBaoError, OSError) as e:
        code = getattr(e, "code", None) or type(e).__name__
        record(last_error=code, last_error_at=int(time.time()))
        return fail("snapshot-failed", f"snapshot not taken ({code})")
    step("snapshot", "done", f"{name}, {n} bytes")
    files = snapshot_files(dest)
    pruned = [f["file"] for f in files[:-keep]] if len(files) > keep else []
    for f in pruned:
        try:
            os.unlink(dest / f)
        except OSError:
            pass
    if pruned:
        step("retention", "done", f"{len(pruned)} older snapshot(s) removed, {keep} kept")
    record(last_ok_at=int(time.time()), last_file=name, bytes=n, last_error=None, last_error_at=None)
    out({"ok": True, "file": name, "bytes": n, "key_id": key or None, "pruned": pruned})
    return EXIT_OK


def cmd_snapshots(args):
    """Liste sans valeur : instantanés du répertoire réglé et ceux de
    l'agent (rotation, avant une mise à jour), réglages, dernier résultat."""
    s, raw = settings(), raw_settings()
    d = raw.get("snapshot_dir")
    h = agent_health()
    out({"ok": True, "mode": s["mode"], "dir": d, "time": s["snapshot_time"], "keep": s["snapshot_keep"],
         "files": snapshot_files(d) if isinstance(d, str) and os.path.isabs(d) else [],
         "agent_files": h.get("snapshots") or [], "keys": h.get("keys") or [],
         "current_key": h.get("current_key"), "last": s.get("snapshots") or None})
    return EXIT_OK


SETTABLE = {
    "cache_ttl_min": ss.CACHE_TTL_RANGE, "originals_keep_days": ss.ORIGINALS_KEEP_RANGE,
    "plan_secrets_keep_days": ss.PLAN_SECRETS_KEEP_RANGE, "snapshot_keep": ss.SNAPSHOT_KEEP_RANGE,
    "timeout": (5, 60), "snapshot_time": None, "snapshot_dir": None,
}


def cmd_settings(args):
    """Réglages sans secret, modifiables à chaud (point 269) : `--set
    CLÉ=VALEUR` (bornes vérifiées), sinon affichage."""
    doc = raw_settings()
    changed = {}
    for item in args.set or []:
        k, sep, v = item.partition("=")
        if not sep or k not in SETTABLE:
            return refuse("bad-input", f"unknown setting {k!r} (allowed: {', '.join(sorted(SETTABLE))})")
        rng = SETTABLE[k]
        if rng:
            try:
                n = int(v)
            except ValueError:
                return refuse("bad-input", f"{k}: integer expected")
            if not rng[0] <= n <= rng[1]:
                return refuse("bad-input", f"{k}: between {rng[0]} and {rng[1]}")
            changed[k] = n
        elif k == "snapshot_time":
            if not ss.SNAPSHOT_TIME_RE.match(v):
                return refuse("bad-input", "snapshot_time: HH:MM expected")
            changed[k] = v
        else:
            if v == "":
                changed[k] = None
                continue
            _snapshot_dest(doc, v)
            if not os.access(v, os.W_OK | os.X_OK):
                return refuse("snapshot-dir-not-writable", "the console account cannot write in this directory")
            changed[k] = str(Path(v))
    if changed:
        doc = raw_settings()
        doc.update(changed)
        save_settings(doc)
        step("settings", "done", ", ".join(f"{k}={v}" for k, v in sorted(changed.items())))
    s = settings()
    out({"ok": True, "changed": sorted(changed), "settings": {k: s.get(k) for k in SETTABLE}})
    return EXIT_OK


# Balayage des secrets orphelins (rapport de la tâche 8, point 2) : canal de
# notification ou action annexe retirés, espace Terraform KVM supprimé. Un
# chemin n'est effacé que si AUCUNE référence locale ne le désigne, s'il n'a
# pas été écrit depuis `min_age_days`, et si la source locale de la classe a
# été trouvée (une source absente ou vide ne vaut pas « rien n'est utilisé »).
SWEEP_CLASSES = ("replication-notify", "replication-hook", "tf-kvm")
REPORT_CLASSES = ("rancher-oidc", "ssh-kvm", "ssh-cluster", "kubeconfig")


def _last_written(versions):
    best = 0.0
    for v in versions or []:
        t = str(v.get("created") or "")
        try:
            best = max(best, calendar.timegm(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            continue
    return best or None


def orphan_scan(bao, fs, classes, min_age_days, now=None):
    now = time.time() if now is None else now
    rows = []
    for cls in classes:
        source = fs.repl_db if cls.startswith("replication-") else (fs.tf_dir if cls == "tf-kvm" else fs.state_dir)
        used = set()
        for path, field in fs.list_local(cls):
            v = fs.read_local(cls, path, field)
            if isinstance(v, str) and ss.is_openbao_ref(v):
                used.add(v)
        by_path = {}
        for top in bao.children(cls):
            for ref in bao.refs(cls, top):
                _b, c, path, _f = ss.parse_ref_full(ref)
                by_path.setdefault(path, []).append(ref)
        for path, refs in sorted(by_path.items()):
            unused = [r for r in refs if r not in used]
            if not unused:
                continue
            whole = len(unused) == len(refs)
            written = _last_written(bao.versions(refs[0]))
            age_ok = written is not None and now - written >= min_age_days * 86400
            why = None
            if not Path(source).exists():
                why = "local source not found"
            elif not used:
                why = "no local reference seen for this class"
            elif not whole:
                why = "some fields of this secret are still used"
            elif not age_ok:
                why = f"written less than {min_age_days} days ago"
            rows.append({"class": cls, "path": path, "fields": len(unused), "written": written,
                         "sweepable": why is None and cls in SWEEP_CLASSES, "kept_because": why})
    return rows


def cmd_sweep_orphans(args):
    s = settings()
    if not ss.openbao_active(s):
        return refuse("openbao-inactive", "OpenBao is not active")
    fs = ss.FileStore(state(), tf_dir=args.tf_dir, repl_db=args.repl_db)
    bao = admin_store(s)
    classes = [c for c in (args.cls or SWEEP_CLASSES + REPORT_CLASSES) if c in SWEEP_CLASSES + REPORT_CLASSES]
    rows = orphan_scan(bao, fs, classes, args.min_age_days)
    removed = []
    for r in rows:
        if not r["sweepable"]:
            continue
        if args.dry_run:
            continue
        try:
            bao.delete_tree(r["class"], r["path"], actor=ARGS.actor, action=ARGS.id)
            removed.append(f"{r['class']}/{r['path']}")
            step(f"orphan-{r['class']}", "done", f"{r['class']}/{r['path']} removed (no reference)")
        except ss.SecretError as e:
            step(f"orphan-{r['class']}", "error", f"{r['class']}/{r['path']}: {e.code}")
    out({"ok": True, "dry_run": args.dry_run, "orphans": rows, "removed": removed})
    return EXIT_OK


def cmd_restore(args):
    s = settings()
    if s["mode"] != "b1":
        return refuse("b1-only", "restore applies to mode B1")
    if not SNAP_RE.match(Path(args.file).name) or "/" in args.file:
        return refuse("snapshot-bad-name", "give the file name of a snapshot (openbao-<date>.snap)")
    if args.dry_run:
        out({"ok": True, "dry_run": True, "would": f"restore {args.file} in a fresh instance (agent)"})
        return EXIT_OK
    st = agent_ok(run_agent({"op": "restore-snapshot", "file": args.file}))
    gone = _reconcile_after_restore(st.get("info"))
    _restore_settled(st)
    out({"ok": True, "restored": args.file, "message": st.get("message"), "settings_pruned": gone})
    return EXIT_OK


def _restore_settled(st):
    """Marque la restauration `st` (état final de l'agent) comme rangée."""
    if isinstance(st.get("info"), dict) and "person_jwt" in st["info"]:
        doc = raw_settings()
        doc["restore_settled"] = st.get("started")
        save_settings(doc)


def cmd_restore_settle(args):
    """Tâche 13 (vu sur un poste client) : une restauration lancée depuis la
    console arrête la console, et l'outil qui l'a lancée avec elle, avant
    qu'il range les réglages. La console relancée appelle ceci : réglages
    rangés d'après l'état final de l'agent (`status.json`), une seule fois
    par restauration (marque `restore_settled` = son heure de début)."""
    try:
        st = json.loads((state() / "secrets-agent" / "status.json").read_text())
    except (OSError, ValueError):
        st = {}
    info = st.get("info") if isinstance(st, dict) else None
    if not (st.get("op") == "restore-snapshot" and st.get("state") == "done" and isinstance(info, dict)
            and "person_jwt" in info) or raw_settings().get("restore_settled") == st.get("started"):
        out({"ok": True, "settings_pruned": []})
        return EXIT_OK
    gone = _reconcile_after_restore(info)
    _restore_settled(st)
    out({"ok": True, "settings_pruned": gone})
    return EXIT_OK


def _reconcile_after_restore(info):
    """Revue 8-10 M-3 : un instantané plus ancien qu'une méthode jwt, qu'un
    groupe ou qu'un cluster ESO ne les porte pas ; l'agent a rangé son état
    sur l'instantané et le dit (`info`), les réglages de la console suivent
    (sinon une personne serait renvoyée vers un montage absent, sans repli,
    et l'onglet montrerait ESO posé). Rend ce qui a été retiré."""
    if not isinstance(info, dict) or "person_jwt" not in info:
        return []                                 # agent d'avant la 2.10.0 : rien à ranger
    doc = raw_settings()
    pt, eso = _pt_doc(doc), _eso_doc(doc)
    keep_jwt, keep_groups = set(info.get("person_jwt") or []), set(info.get("person_groups") or [])
    keep_eso = set(info.get("eso_clusters") or [])
    gone = []
    for k in ("servers", "pending"):
        for r in sorted(set(pt[k]) - keep_jwt):
            pt[k].pop(r, None)
            gone.append(f"jwt {r}")
    for g in sorted(set(pt["groups"]) - keep_groups):
        pt["groups"].pop(g, None)
        gone.append(f"group {g}")
    for c in sorted(set(eso["clusters"]) - keep_eso):
        eso["clusters"].pop(c, None)
        gone.append(f"eso {c}")
    if eso["listener"] and not info.get("eso_listener"):
        eso["listener"] = None
        gone.append("eso listener")
    if pt["enabled"] and not pt["servers"]:
        pt["enabled"] = False
        gone.append("person tokens off")
    if gone:
        save_settings(doc)
        step("settings", "done", "absent from the snapshot: " + ", ".join(gone))
    return gone


def _cosign_runner(key, registry, user, password):
    """Vérification cosign par l'outil s'il est présent ; les identifiants
    vont dans une configuration de registre privée (0600, effacée), jamais
    en argument."""
    exe = shutil.which("cosign")
    if not exe:
        return None
    import base64

    def run(ref):
        d = tempfile.mkdtemp(prefix="hops-cosign-", dir=os.environ.get("XDG_RUNTIME_DIR") or None)
        try:
            os.chmod(d, 0o700)
            auth = base64.b64encode(f"{user}:{password}".encode()).decode()
            fd = os.open(Path(d) / "config.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"auths": {registry: {"auth": auth}}}, f)
            r = subprocess.run([exe, "verify", "--key", str(key), ref], capture_output=True, text=True,
                               env={"PATH": os.environ.get("PATH", ""), "HOME": d, "DOCKER_CONFIG": d}, timeout=300)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        if r.returncode == 0:
            return ("verified", f"cosign verify --key {Path(key).name}")
        return ("failed", ((r.stderr or "").strip().splitlines() or ["cosign failed"])[-1][:200])
    return run


def cmd_bundle(args):
    import oci_push as op
    if not args.password_stdin:
        return refuse("bad-input", "the service account password is read from stdin only (--password-stdin)")
    password = sys.stdin.readline().rstrip("\n")
    if not password:
        return refuse("bad-input", "no password on stdin")
    o = Path(args.o)
    if o.name.endswith(".tar.gz"):
        if not ob.NAME_RE.match(o.name):
            return refuse("bundle-bad-name", "the bundle name must be harvester-ops-openbao-<version>-<tag>.tar.gz")
        out_dir, wanted = o.parent, o.name
    else:
        out_dir, wanted = o, None
    out_dir.mkdir(parents=True, exist_ok=True)
    key = Path(args.cosign_key) if args.cosign_key else cosign_key()
    cos = _cosign_runner(key, args.registry, args.user, password) if key.is_file() else None
    src = op.Registry(args.registry, {"username": args.user, "password": password}, plain_http=args.plain_http)
    step("pull", "running", f"{args.registry}/{args.repository}:{args.tag}")
    try:
        got = ob.build(src, args.registry, args.repository, args.tag, hcl_template().read_text(),
                       out_dir, cosign=cos, cosign_key=key if key.is_file() else None)
    except ob.BundleError as e:
        return fail(e.code, str(e))
    except op.RegistryError as e:
        return fail(getattr(e, "code", None) or "registry-error", ss_scrub(str(e), password))
    finally:
        password = None
    if wanted and got["name"] != wanted:
        Path(got["path"]).unlink(missing_ok=True)
        Path(got["path"] + ".sha256").unlink(missing_ok=True)
        return fail("bundle-bad-name", f"the image gives {got['name']}, not {wanted}")
    step("pull", "done", f"{got['name']} (cosign: {got['cosign']})")
    out({"ok": True, **got})
    return EXIT_OK


def ss_scrub(text, secret):
    return oc.scrub(text.replace(secret, "***") if secret else text)


def cmd_file(args):
    """Chemin d'une copie tmpfs (0600) de la valeur, pour common.sh qui
    l'efface à la sortie du script. Lancé par la console : la copie qu'elle
    a remise (jamais de connexion)."""
    st = ss.store()
    try:
        value = st.get(args.ref)
        p = ss.write_private_copy(ss.secret_files_dir(st.settings), "file", value)
    except (ss.SecretError, ss.SecretMissing, ValueError) as e:
        sys.stderr.write(f"harvester-secrets file: {e}\n")
        return EXIT_FAIL
    print(p)
    return EXIT_OK


def cmd_tf_encryption(args):
    """États OpenTofu chiffrés (point 270 B) : `status` dit si le serveur
    est vérifié (OpenBao, ou Vault 1.14 au plus) ; `ack-vault` acquitte un
    Vault plus récent, pour cette adresse et cette version majeure.mineure."""
    import tf_encryption as tfe
    s, doc = settings(), raw_settings()
    if not ss.openbao_active(s):
        return refuse("openbao-inactive", "OpenBao is not active")
    try:
        status = oc.Client(s["addr"], ca_pem=ca_of(s.get("ca_file")),
                           timeout=oc.clamp_timeout(s.get("timeout"))).seal_status()
    except oc.OpenBaoError as e:
        return fail(e.code, f"OpenBao at {s['addr']} does not answer")
    v = tfe.server_version(status)
    verdict = tfe.server_verdict(s.get("mode"), status)
    acked = tfe.ack_matches(s.get("tf_vault_ack"), s.get("addr"), status)
    info = {"mode": s.get("mode"), "addr": s.get("addr"), "version": f"{v[0]}.{v[1]}" if v else None,
            "warning": verdict, "acknowledged": acked, "encrypted_declarations": encrypted_states(),
            "entities_pending": list(s.get("tf_entities_pending") or [])}
    if args.what == "status":
        out(dict(info, ok=True))
        return EXIT_OK
    if verdict is None:
        return refuse("not-needed", "this server needs no acknowledgement", **info)
    if v is None:
        return refuse("tf-encryption-version-unknown", "the server version cannot be read: nothing to acknowledge")
    doc["tf_vault_ack"] = {"addr": s["addr"], "version": f"{v[0]}.{v[1]}", "at": int(time.time()),
                           "by": ARGS.actor or "cli"}
    save_settings(doc)
    step("ack", "done", f"OpenTofu state encryption accepted on {s['addr']} (version {v[0]}.{v[1]})")
    out(dict(info, ok=True, acknowledged=True))
    return EXIT_OK


TF_KEY_KEEP_DAYS = 30           # décision 278 : un état sauvegardé peut encore demander la clé


def _retire_tf_key(doc, decl, trial):
    """Clé transit d'une déclaration supprimée (décision 278) : gardée 30
    jours (un état dans une sauvegarde peut en avoir besoin), puis retirée
    par le balayage. Clé d'un essai (aucun état durable, revue I2 des
    tâches 9-10) : retirée tout de suite. Rend une ligne d'étape."""
    s = settings()
    key = pol.tf_key(s["console_id"], decl)
    retired = dict(doc.get("tf_keys_retired") or {})
    if trial:
        try:
            gone = admin_client(s=s).transit_delete(key)
        except oc.OpenBaoError as e:
            retired[decl] = {"at": int(time.time()), "trial": True, "error": e.code}
            doc["tf_keys_retired"] = retired
            save_settings(doc)
            return f"transit key {key} kept for the sweep ({e.code})"
        retired.pop(decl, None)
        doc["tf_keys_retired"] = retired
        save_settings(doc)
        return f"transit key {key} " + ("removed" if gone else "already absent")
    if decl not in retired:
        retired[decl] = {"at": int(time.time()), "trial": False}
        doc["tf_keys_retired"] = retired
        save_settings(doc)
    return f"transit key {key} kept {TF_KEY_KEEP_DAYS} days, then removed"


def cmd_tf_entity_remove(args):
    """Entité d'identité `tf-<décl>` d'une déclaration supprimée : retirée
    par l'agent en B1 ; en mode A, notée à retirer par l'administrateur
    (commandes `bao` rendues), `--done` la retire de la liste. Idempotent
    (déclaration jamais chiffrée : « already absent »). La clé transit de la
    déclaration suit la décision 278 (`--trial` : retirée tout de suite)."""
    try:
        alias = pol.tf_alias(args.decl)
    except ValueError as e:
        return refuse("bad-input", str(e))
    s, doc = settings(), raw_settings()
    if not ss.openbao_active(s):
        return refuse("openbao-inactive", "OpenBao is not active")
    pending = [d for d in (doc.get("tf_entities_pending") or []) if isinstance(d, str)]
    if args.done:
        doc["tf_entities_pending"] = [d for d in pending if d != args.decl]
        save_settings(doc)
        out({"ok": True, "pending": doc["tf_entities_pending"]})
        return EXIT_OK
    key_msg = _retire_tf_key(doc, args.decl, args.trial)
    step("transit-key", "done", key_msg)
    if s.get("mode") == "b1":
        st = agent_ok(run_agent({"op": "tf-entity-remove", "decl": args.decl}))
        out({"ok": True, "mode": "b1", "alias": alias, "agent": st.get("message"), "transit_key": key_msg})
        return EXIT_OK
    doc = raw_settings()
    if args.decl not in pending:
        doc["tf_entities_pending"] = pending + [args.decl]
        save_settings(doc)
    step("pending", "done", f"identity entity {alias} to be removed by the administrator of {s['addr']}")
    out({"ok": True, "mode": "a", "alias": alias, "pending": doc.get("tf_entities_pending", pending),
         "transit_key": key_msg, "commands": tf_entity_commands(args.decl)})
    return EXIT_OK


def tf_entity_commands(decl):
    alias = pol.tf_alias(decl)
    return [f"ACCESSOR=$(bao auth list -format=json | jq -r '.\"token/\".accessor')",
            f"ID=$(bao write -field=id identity/lookup/entity alias_name={alias} alias_mount_accessor=$ACCESSOR)",
            "bao delete identity/entity/id/$ID",
            f"harvester-secrets tf-entity-remove {decl} --done"]


def tf_keys_view(doc=None, now=None):
    """Clés transit gardées des déclarations supprimées, avec leur date de
    retrait (décision 278) ; jamais de valeur."""
    doc = raw_settings() if doc is None else doc
    now = time.time() if now is None else now
    cid = doc.get("console_id") or ""
    rows = []
    for decl, e in sorted((doc.get("tf_keys_retired") or {}).items()):
        if not isinstance(e, dict):
            continue
        at = int(e.get("at") or 0)
        due = at if e.get("trial") else at + TF_KEY_KEEP_DAYS * 86400
        try:
            key = pol.tf_key(cid, decl)
        except ValueError:
            continue
        rows.append({"decl": decl, "key": key, "retired_at": at, "delete_after": due,
                     "due": now >= due, "trial": bool(e.get("trial")), "error": e.get("error")})
    return rows


def _tf_decl_alive(decl):
    """Relecture finale I5 : la déclaration existe (recréée avec le même
    identifiant) : un espace de travail avec un état, ou une ligne dans la
    base des déclarations. Sa clé transit est alors en service."""
    root = tf_workspaces_dir()
    for ws in list(root.glob(f"*/decls/{decl}")) + list(root.glob(f".kvm/*/decls/{decl}")):
        if (ws / "terraform.tfstate").exists() or (ws / "terraform.tfstate.backup").exists():
            return True
    db = Path(os.environ.get("HARVESTER_OPS_TF_DB") or state() / "tf-declarations.db")
    if db.is_file():
        import sqlite3
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
            try:
                return c.execute("SELECT 1 FROM tf_declarations WHERE id = ?", (decl,)).fetchone() is not None
            finally:
                c.close()
        except sqlite3.Error:
            return True                  # base illisible : jamais de retrait sur un doute
    return False


def cmd_tf_keys(args):
    """`list` : clés gardées et leur date de retrait ; `delete DECL --confirm
    DECL` : retrait avant le délai (l'administrateur tape l'identifiant) ;
    `sweep` : retrait des clés dont le délai est passé (tâche de fond)."""
    s, doc = settings(), raw_settings()
    if args.what == "list":
        out({"ok": True, "keep_days": TF_KEY_KEEP_DAYS, "keys": tf_keys_view(doc)})
        return EXIT_OK
    if not ss.openbao_active(s):
        return refuse("openbao-inactive", "OpenBao is not active")
    rows = tf_keys_view(doc)
    if args.what == "delete":
        if not args.decl or args.confirm != args.decl:
            return refuse("confirmation-required", "type the declaration identifier again (--confirm)")
        targets = [r for r in rows if r["decl"] == args.decl]
        if not targets:
            return refuse("tf-key-not-retired", "no kept transit key for this declaration")
    else:
        targets = [r for r in rows if r["due"]]
    # une déclaration recréée avec le même identifiant chiffre de nouveau avec
    # cette clé : jamais retirée, et plus en attente de retrait
    alive = [r["decl"] for r in targets if _tf_decl_alive(r["decl"])]
    for d in alive:
        step(f"key-{d}", "done", f"{pol.tf_key(s['console_id'], d)} kept: the declaration exists again")
    targets = [r for r in targets if r["decl"] not in alive]
    c = admin_client(s=s) if targets else None
    done, failed = [], []
    for r in targets:
        try:
            gone = c.transit_delete(r["key"])
            done.append(r["decl"])
            step(f"key-{r['decl']}", "done", f"{r['key']} " + ("removed" if gone else "already absent"))
        except oc.OpenBaoError as e:
            failed.append(r["decl"])
            step(f"key-{r['decl']}", "error", f"{r['key']}: {e.code}")
    doc = raw_settings()
    kept = dict(doc.get("tf_keys_retired") or {})
    for d in done + alive:
        kept.pop(d, None)
    doc["tf_keys_retired"] = kept
    save_settings(doc)
    out({"ok": not failed, "removed": done, "failed": failed, "alive": alive})
    return EXIT_OK if not failed else EXIT_FAIL


# ---------------------------------------------------------------------------
# 2.10.0 : jeton OpenBao par personne (plan 2.10.0, tâches 6 et 7)
# ---------------------------------------------------------------------------
PERSON_SETTABLE = ("rancher", "client_id", "issuer")


def _pt_doc(doc):
    pt = doc.get("person_token") if isinstance(doc.get("person_token"), dict) else {}
    pt.setdefault("enabled", False)
    pt.setdefault("servers", {})
    pt.setdefault("pending", {})
    pt.setdefault("groups", {})
    pt.setdefault("groups_only", False)
    doc["person_token"] = pt
    return pt


def _pt_target(s):
    """(adresse, CA, montage KV, préfixe) du serveur actif ; refus sinon."""
    if not ss.openbao_active(s):
        raise CliError("openbao-inactive", "OpenBao is not active (harvester-secrets enable first)", EXIT_REFUSED)
    if s["mode"] == "b1":
        return pol.B1_ADDR, ca_of(), pol.DEFAULT_MOUNT, s["prefix"] or f"consoles/{s['console_id']}"
    return s["addr"], ca_of(s.get("ca_file")), s["mount"], s["prefix"] or f"consoles/{s['console_id']}"


def _pt_identity_token(args):
    """Jeton d'identité de l'administrateur qui lance la vérification : par
    le fichier de spécification de la console (0600), ou sur l'entrée
    standard ; jamais en argument. Un jeton d'accès de Rancher est refusé
    avant tout envoi (point 280)."""
    jwt = SPEC.get("id_token") or (sys.stdin.readline().strip() if getattr(args, "id_token_stdin", False) else None)
    if not jwt:
        raise CliError("openbao-person-no-token", "connect through Rancher to run the checks (the identity "
                       "token of your session is needed)", EXIT_REFUSED)
    try:
        body = jwt.split(".")[1]
        claims = json.loads(__import__("base64").urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        raise CliError("bad-input", "not a JWT", EXIT_REFUSED) from None
    if oj.is_access_token(claims):
        raise CliError("bad-input", "an access token was given, not the identity token", EXIT_REFUSED)
    return jwt


def _pt_rancher_ca(args):
    """CA de Rancher (publique) : fichier de l'administrateur, ou fichier de
    spécification de la console ; None quand Rancher a un certificat public
    (essai 2 : `oidc_discovery_ca_pem` facultatif)."""
    if getattr(args, "ca", None):
        return read_input_text(args.ca)
    return SPEC.get("rancher_ca") or None


def _pt_entry(pt, rancher, pending_first=True):
    order = ("pending", "servers") if pending_first else ("servers", "pending")
    for k in order:
        e = pt[k].get(rancher)
        if isinstance(e, dict) and e.get("mount"):
            return e
    raise CliError("person-token-unconfigured", f"no jwt auth method configured for the Rancher {rancher!r}: "
                   "run `person-token assistant` first", EXIT_REFUSED)


def run_person_checks(addr, ca, kv, prefix, cid, entry, jwt, groups_only=False):
    """Vérifications avant activation (plan 2.10.0, tâche 6), chacune son
    résultat et sa raison. La politique de la console n'est pas élargie :
    tout se prouve par une connexion réelle avec le jeton d'identité de
    l'administrateur qui les lance, révoquée à la fin."""
    res = []

    def put(cid_, ok, reason=""):
        res.append({"id": cid_, "ok": ok, "reason": reason})
        step(f"check-{cid_}", "done" if ok else ("skipped" if ok is None else "error"), reason)
        return ok

    issuer, mount = entry["issuer"], entry["mount"]
    try:
        doc = oj.fetch_json(oj.discovery_url(issuer), entry.get("ca_pem"))
        found = oj.check_discovery(doc, issuer)
        put("discovery", all(ok for _r, ok in found), "; ".join(f"{r}: {'ok' if ok else 'no'}" for r, ok in found))
    except ValueError as e:
        put("discovery", False, f"Rancher discovery document unreadable ({ss_scrub(str(e), jwt)[:160]})")
    base = oc.Client(addr, ca_pem=ca, timeout=10, actor=ARGS.actor or "service", action=ARGS.id)
    c = base.for_token(None)
    try:
        info = c.login_jwt(mount, oj.PERSON_ROLE, jwt)
    except oc.OpenBaoError as e:
        put("login", False, f"{e.code}: {e.detail}"[:240])
        return res
    except ValueError:
        put("login", False, "invalid mount name")
        return res
    put("login", True, f"{mount}: identity token accepted (entity {info.get('entity_id')})")
    token = c._tok.value
    try:
        look = c.lookup_self()
        pname = pol.person_policy_name(cid)
        pols = set(look["policies"])
        want_net = {str(n) for n in _pt_networks([entry.get("console_cidr") or pol.B1_CIDR])}
        got_net = {str(n) for n in _pt_networks(look["bound_cidrs"])}
        ttl = look.get("ttl")
        bad = []
        if pols != {"default", pname}:
            bad.append("policies " + ", ".join(sorted(pols)))
        if got_net != want_net:
            bad.append("bound to " + (", ".join(sorted(got_net)) or "any address"))
        if not isinstance(ttl, int) or not 0 < ttl <= 900:
            bad.append(f"ttl {ttl}")
        groups = ", ".join(look["identity_policies"]) or "none"
        put("token", not bad, "; ".join(bad) if bad else
            f"policies default and {pname}, bound to the console, {ttl} s; group policies: {groups}")
        checks = pol.person_capability_checks(kv, prefix, cid, groups_only)
        got = c.capabilities(list(checks))
        wrong = [f"{p} ({','.join(got.get(p) or []) or 'none'}, want {want})" for p, want in checks.items()
                 if not pol.capability_verdict(want, got.get(p))]
        put("capabilities", not wrong, "personal classes readable, eso write-only, other classes and "
            "consoles refused" if not wrong else "unexpected: " + "; ".join(wrong)[:300])
    except oc.OpenBaoError as e:
        put("token", False, f"{e.code}: {e.detail}"[:240])
    finally:
        try:
            c.revoke_self()
        except oc.OpenBaoError:
            pass
    try:
        refused = not base.for_token(token).token_valid()
        put("revoke", refused, "token revoked, then refused" if refused else "the revoked token is still accepted")
    except oc.OpenBaoError as e:
        put("revoke", False, f"{e.code}: {e.detail}"[:240])
    return res


def _pt_networks(values):
    import ipaddress
    out = set()
    for v in values or []:
        try:
            out.add(ipaddress.ip_network(str(v), strict=False))
        except ValueError:
            out.add(str(v))
    return out


def _pt_apply_jwt(s, cid, rancher, entry, pubkeys, groups_only):
    """Pose (ou met à jour) la méthode jwt d'un Rancher : agent en B1,
    commandes rendues en mode A (décision 287)."""
    addr, _ca, kv, prefix = _pt_target(s)
    if s["mode"] == "b1":
        if pubkeys:
            raise CliError("person-token-static-mode-a", "in mode b1 the keys of Rancher are read by discovery",
                           EXIT_REFUSED)
        req = {"op": "b1-jwt", "rancher": rancher, "client_id": entry["client_id"], "issuer": entry["issuer"],
               "groups_only": bool(groups_only)}
        if entry.get("ca_pem"):
            req["ca_pem"] = entry["ca_pem"]
        agent_ok(run_agent(req))
        return None
    return pol.person_token_commands(addr, cid, rancher, entry["client_id"], entry["issuer"], entry.get("ca_pem"),
                                     entry["console_cidr"], pubkeys or None, mount=kv, prefix=prefix,
                                     groups_only=groups_only, jwks_sha256=entry.get("keys_sha256"))


def cmd_person_token(args):
    return {"status": _pt_status, "assistant": _pt_assistant, "check": _pt_check, "enable": _pt_enable,
            "disable": _pt_disable, "groups": _pt_groups, "keys": _pt_keys}[args.what](args)


def _pt_status(args):
    doc = raw_settings()
    pt = _pt_doc(doc)
    view = {k: {f: e.get(f) for f in ("mount", "client_id", "issuer", "keys", "keys_sha256", "keys_pending_confirm",
                                      "configured_at", "configured_by", "checked_at")}
            for k, e in pt["servers"].items() if isinstance(e, dict)}
    out({"ok": True, "enabled": pt["enabled"], "groups_only": pt["groups_only"], "servers": view,
         "pending": sorted(pt["pending"]), "groups": pt["groups"]})
    return EXIT_OK


def _pt_assistant(args):
    s = settings()
    doc = raw_settings()
    cid = ensure_console_id(doc)
    _pt_target(s)
    if not args.rancher or not args.issuer or not args.client_id:
        return refuse("bad-input", "--rancher, --issuer and --client-id are needed")
    if s["mode"] == "b1" and args.keys == "static":
        # revue 6-7 I-1 (décision 313 B) : en B1, découverte seulement ; la
        # confiance dans des clés statiques appartient à l'administrateur
        # d'OpenBao du mode A
        return refuse("person-token-static-mode-a", "in mode b1 the keys of Rancher are read by discovery; "
                      "static keys are for mode a")
    cidr = pol.B1_CIDR if s["mode"] == "b1" else args.console_cidr
    if s["mode"] != "b1" and not cidr:
        return refuse("bad-input", "mode a needs --console-cidr (the address OpenBao sees for the console)")
    if s["mode"] != "b1":
        try:
            cidr = oj.console_cidr(cidr)
        except ValueError as e:
            return refuse("bad-input", str(e))
    rancher_ca = _pt_rancher_ca(args)
    try:
        mount = oj.person_mount(cid, args.rancher)
        oj.person_role_params(args.client_id, cidr, cid)
        oj.mount_config(args.issuer)
    except ValueError as e:
        return refuse("bad-input", str(e))
    issuer = args.issuer.rstrip("/")
    pubkeys, sha = None, None
    try:
        jwks = oj.fetch_json(oj.jwks_url(issuer), rancher_ca)
        sha = oj.keys_sha256(jwks)
        if args.keys == "static":
            pubkeys = oj.pubkeys_of(jwks)
    except ValueError as e:
        if args.keys == "static":
            return fail("openbao-jwt-keys-unreadable", f"Rancher JWKS unreadable: {str(e)[:200]}")
    entry = {"mount": mount, "client_id": args.client_id, "issuer": issuer, "keys": args.keys,
             "keys_sha256": sha, "pubkeys": pubkeys, "ca_pem": None if pubkeys else rancher_ca,
             "console_cidr": cidr, "configured_at": time.time(),
             "configured_by": ARGS.actor or os.environ.get("SUDO_USER") or os.environ.get("USER") or "cli"}
    pt = _pt_doc(raw_settings())
    if args.rancher not in pt["servers"] and args.rancher not in pt["pending"] \
            and len(set(pt["servers"]) | set(pt["pending"])) >= pol.MAX_PERSON_MOUNTS:
        return refuse("limit-jwt-mounts", f"at most {pol.MAX_PERSON_MOUNTS} Rancher jwt auth methods")
    step("person-token", "running", f"{mount} ({args.keys})")
    cmds = _pt_apply_jwt(s, cid, args.rancher, entry, pubkeys, pt["groups_only"])
    doc = raw_settings()
    pt = _pt_doc(doc)
    pt["pending"][args.rancher] = entry
    save_settings(doc)
    step("person-token", "done", "set by the agent" if cmds is None else "commands for the OpenBao administrator")
    _a, _c, kv, prefix = _pt_target(s)
    out({"ok": True, "mount": mount, "keys": args.keys, "keys_sha256": sha, "applied": cmds is None,
         "commands": cmds, "policy": pol.person_policy(kv, prefix, cid, pt["groups_only"]),
         "next": "person-token check, then person-token enable (connected through Rancher)"})
    return EXIT_OK


def _pt_run_checks(args):
    s = settings()
    addr, ca, kv, prefix = _pt_target(s)
    pt = _pt_doc(raw_settings())
    if not args.rancher:
        raise CliError("bad-input", "--rancher is needed", EXIT_REFUSED)
    entry = _pt_entry(pt, args.rancher)
    jwt = _pt_identity_token(args)
    return pt, entry, run_person_checks(addr, ca, kv, prefix, s["console_id"], entry, jwt, pt["groups_only"])


def _pt_check(args):
    _pt, _entry, res = _pt_run_checks(args)
    ok = all_green(res)
    out({"ok": ok, "checks": res})
    return EXIT_OK if ok else EXIT_FAIL


def _pt_enable(args):
    """Rien n'est activé tant qu'une vérification est rouge (plan 2.10.0) :
    les cinq sont rejouées, puis la méthode du Rancher passe des réglages
    en attente aux réglages actifs et le réglage est allumé, à chaud."""
    _pt, entry, res = _pt_run_checks(args)
    if not all_green(res):
        out({"ok": False, "code": "person-token-checks-failed", "checks": res})
        return EXIT_FAIL
    doc = raw_settings()
    pt = _pt_doc(doc)
    pt["servers"][args.rancher] = dict(entry, checked_at=time.time())
    pt["pending"].pop(args.rancher, None)
    pt["enabled"] = True
    save_settings(doc)
    step("enable", "done", f"person tokens on for the Rancher {args.rancher}")
    out({"ok": True, "checks": res, "enabled": True})
    return EXIT_OK


def _pt_disable(args):
    """Sans `--rancher` : réglage éteint (tout repasse au service, à chaud).
    Avec : la méthode de ce Rancher retirée des réglages ; `--remove` la
    retire aussi d'OpenBao (agent en B1, commandes en A)."""
    s = settings()
    doc = raw_settings()
    pt = _pt_doc(doc)
    cmds = None
    if not args.rancher:
        pt["enabled"] = False
        save_settings(doc)
        step("disable", "done", "person tokens off")
        if not args.remove:
            out({"ok": True, "enabled": False})
            return EXIT_OK
        # tâche 12 (point 291) : tout retirer, avant un retour sous la 2.10.0
        ranchers = sorted(set(pt["servers"]) | set(pt["pending"]))
        groups = sorted(pt["groups"])
        cmds = []
        addr, _ca, _kv, _prefix = _pt_target(s) if (ranchers or groups) else (None, None, None, None)
        for name in groups:
            if s["mode"] == "b1":
                agent_ok(run_agent({"op": "b1-groups", "name": name, "remove": True}))
            else:
                c = pol.group_remove_commands(addr, s["console_id"], name)
                cmds += c if not cmds else c[1:]           # une seule ligne d'adresse
            doc = raw_settings()
            _pt_doc(doc)["groups"].pop(name, None)
            save_settings(doc)
        for i, r in enumerate(ranchers):
            if s["mode"] == "b1":
                agent_ok(run_agent({"op": "b1-jwt-remove", "rancher": r}))
            else:
                try:
                    c = pol.person_remove_commands(addr, s["console_id"], r, last=i == len(ranchers) - 1)
                    cmds += c if not cmds else c[1:]
                except ValueError as e:
                    return refuse("bad-input", str(e))
            doc = raw_settings()
            pt2 = _pt_doc(doc)
            pt2["servers"].pop(r, None)
            pt2["pending"].pop(r, None)
            save_settings(doc)
        step("remove", "done", f"{len(ranchers)} Rancher method(s) and {len(groups)} group(s) removed")
        out({"ok": True, "enabled": False, "removed": ranchers, "groups_removed": groups,
             "commands": cmds or None})
        return EXIT_OK
    known = args.rancher in pt["servers"] or args.rancher in pt["pending"]
    if not known and not args.remove:
        return refuse("person-token-unconfigured", f"no jwt auth method for the Rancher {args.rancher!r}")
    pt["servers"].pop(args.rancher, None)
    pt["pending"].pop(args.rancher, None)
    save_settings(doc)
    if args.remove:
        addr, _ca, _kv, _prefix = _pt_target(s)
        if s["mode"] == "b1":
            agent_ok(run_agent({"op": "b1-jwt-remove", "rancher": args.rancher}))
        else:
            try:
                cmds = pol.person_remove_commands(addr, s["console_id"], args.rancher,
                                                  last=not (pt["servers"] or pt["pending"]))
            except ValueError as e:
                return refuse("bad-input", str(e))
    step("disable", "done", f"Rancher {args.rancher} removed from the person token settings")
    out({"ok": True, "rancher": args.rancher, "removed": bool(args.remove), "commands": cmds})
    return EXIT_OK


def _pt_groups(args):
    """Groupes internes (décision 303 A) : `list`, `set NOM --class C
    --cluster X [--member ENTITÉ]`, `remove NOM`, `only on|off` (réglage
    « lecture seulement par groupe »)."""
    s = settings()
    doc = raw_settings()
    pt = _pt_doc(doc)
    if args.action == "list":
        out({"ok": True, "groups": pt["groups"], "groups_only": pt["groups_only"]})
        return EXIT_OK
    addr, _ca, kv, prefix = _pt_target(s)
    cid = s["console_id"]
    if args.action == "only":
        if args.name not in ("on", "off"):
            return refuse("bad-input", "groups only on|off")
        on = args.name == "on"
        cmds = None
        if s["mode"] == "b1":
            agent_ok(run_agent({"op": "b1-groups", "groups_only": on}))
        else:
            cmds = pol.person_policy_commands(addr, kv, prefix, cid, on)
        doc = raw_settings()
        _pt_doc(doc)["groups_only"] = on
        save_settings(doc)
        out({"ok": True, "groups_only": on, "commands": cmds})
        return EXIT_OK
    if not args.name:
        return refuse("bad-input", "a group name is needed")
    cmds = None
    try:
        if args.action == "remove":
            pol.group_name(cid, args.name)
            if s["mode"] == "b1":
                agent_ok(run_agent({"op": "b1-groups", "name": args.name, "remove": True}))
            else:
                cmds = pol.group_remove_commands(addr, cid, args.name)
            doc = raw_settings()
            _pt_doc(doc)["groups"].pop(args.name, None)
        else:
            classes, clusters, members = args.cls or [], args.cluster or [], args.member or []
            if args.name not in pt["groups"] and len(pt["groups"]) >= pol.MAX_GROUPS:
                return refuse("limit-groups", f"at most {pol.MAX_GROUPS} groups")
            pol.group_rules(kv, prefix, cid, args.name, classes, clusters)
            pol.group_body(cid, args.name, members)
            if s["mode"] == "b1":
                agent_ok(run_agent({"op": "b1-groups", "name": args.name, "classes": classes, "clusters": clusters,
                                    "members": members}))
            else:
                cmds = pol.group_commands(addr, kv, prefix, cid, args.name, classes, clusters, members)
            doc = raw_settings()
            _pt_doc(doc)["groups"][args.name] = {"classes": classes, "clusters": clusters, "members": members,
                                                 "at": time.time(), "by": ARGS.actor or os.environ.get("USER")}
    except ValueError as e:
        return refuse("bad-input", str(e))
    save_settings(doc)
    out({"ok": True, "group": pol.group_name(cid, args.name), "removed": args.action == "remove",
         "commands": cmds})
    return EXIT_OK


def _pt_keys(args):
    """Tâche 7 : clés statiques de Rancher. Sans option, l'empreinte du JWKS
    est comparée à celle des réglages (`openbao-jwt-keys-changed`) ;
    `--refresh` pose l'ancienne et la nouvelle clé ensemble (aucune session
    coupée pendant la rotation) ; `--confirm` ne garde que les clés
    publiées. Mode `discovery` : rien à faire, OpenBao relit le JWKS."""
    s = settings()
    if not args.rancher:
        return refuse("bad-input", "--rancher is needed")
    pt = _pt_doc(raw_settings())
    entry = _pt_entry(pt, args.rancher, pending_first=False)
    if entry.get("keys") != "static":
        out({"ok": True, "keys": "discovery", "changed": False,
             "message": "OpenBao reads the JWKS of Rancher itself (discovery)"})
        return EXIT_OK
    try:
        jwks = oj.fetch_json(oj.jwks_url(entry["issuer"]), entry.get("ca_pem"))
        sha, now_keys = oj.keys_sha256(jwks), oj.pubkeys_of(jwks)
    except ValueError as e:
        return fail("openbao-jwt-keys-unreadable", f"Rancher JWKS unreadable: {str(e)[:200]}")
    changed = sha != entry.get("keys_sha256") or entry.get("keys_pending_confirm")
    if not args.refresh and not args.confirm:
        out({"ok": True, "keys": "static", "changed": bool(sha != entry.get("keys_sha256")),
             "pending_confirm": bool(entry.get("keys_pending_confirm")),
             **({"code": "openbao-jwt-keys-changed"} if sha != entry.get("keys_sha256") else {})})
        return EXIT_OK
    if not changed and not args.confirm:
        out({"ok": True, "keys": "static", "changed": False, "commands": None})
        return EXIT_OK
    # revue 6-7 I-1 : seulement les clés que Rancher publie (pendant une
    # rotation, son JWKS porte l'ancienne et la nouvelle) ; jamais une clé lue
    # dans les réglages, que la console écrit. `--confirm` reste accepté.
    keys = now_keys
    cid = s["console_id"]
    if s["mode"] == "b1":
        return refuse("person-token-static-mode-a", "in mode b1 the keys of Rancher are read by discovery")
    addr, _ca, _kv, _prefix = _pt_target(s)
    cmds = pol.person_keys_commands(addr, cid, args.rancher, entry["issuer"], keys, jwks_sha256=sha)
    doc = raw_settings()
    pt = _pt_doc(doc)
    for k in ("servers", "pending"):
        if args.rancher in pt[k]:
            pt[k][args.rancher].update(pubkeys=keys, keys_sha256=sha, keys_pending_confirm=keys != now_keys)
    save_settings(doc)
    step("keys", "done", f"{len(keys)} key(s) set" + (" (old and new until confirm)" if keys != now_keys else ""))
    out({"ok": True, "keys": "static", "count": len(keys), "pending_confirm": keys != now_keys, "commands": cmds})
    return EXIT_OK


# ---------------------------------------------------------------------------
# 2.10.0 (tâche 9) : External Secrets Operator des clusters enfants
# ---------------------------------------------------------------------------
ESO_CLUSTER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]{0,62})/([a-z0-9][-a-z0-9]{0,62})/([a-z0-9][-a-z0-9]{0,62})$")


def _eso_doc(doc):
    e = doc.get("eso") if isinstance(doc.get("eso"), dict) else {}
    for k, v in (("listener", None), ("address", None), ("ca_pem", None), ("clusters", {})):
        e.setdefault(k, v)
    if not isinstance(e["clusters"], dict):
        e["clusters"] = {}
    doc["eso"] = e
    return e


def _eso_ref(args):
    m = ESO_CLUSTER_RE.match(getattr(args, "cluster", None) or "")
    if not m:
        raise CliError("bad-input", "--cluster <harvester>/<namespace>/<cluster> is needed", EXIT_REFUSED)
    h, ns, c = m.groups()
    import child_eso as ce
    return h, ns, c, ce.cluster_key(h, ns, c)


def _eso_namespaces(args):
    import child_eso as ce
    try:
        nss = ce.normalize_namespaces(list(getattr(args, "namespace", None) or []))
    except ce.EsoError as e:
        raise CliError(e.code, str(e), EXIT_REFUSED) from None
    except ValueError as e:
        raise CliError("bad-input", str(e), EXIT_REFUSED) from None
    if not nss:
        raise CliError("eso-no-namespace", "at least one --namespace (a team namespace) is needed", EXIT_REFUSED)
    return nss


def _eso_child_keys(args, h, ns, c):
    """(émetteur, JWKS) des comptes de service du cluster enfant : par le
    fichier de spécification de l'appelant (`harvester-capi` les a lus avec
    le kubeconfig du cluster), sinon lus ici par `kubectl get --raw` avec le
    kubeconfig du cluster Harvester (`--kubeconfig`, identité de qui lance) ;
    l'accès anonyme est refusé par RKE2 (essai 7)."""
    if SPEC.get("eso_jwks") and SPEC.get("eso_issuer"):
        try:
            return SPEC["eso_issuer"], json.loads(SPEC["eso_jwks"])
        except ValueError:
            raise CliError("bad-input", "the JWKS of the spec file is not JSON", EXIT_REFUSED) from None
    kc = getattr(args, "kubeconfig", None)
    if not kc:
        from kube import cluster_config
        kc = (cluster_config(h) or {}).get("kubeconfig")
    if not kc:
        raise CliError("bad-input", "--kubeconfig of the Harvester cluster is needed to read the child cluster",
                       EXIT_REFUSED)
    import child_access as ca
    from kube import Kube, KubeError
    try:
        with ca.session(Kube(kc), ns, c) as path:
            child = Kube(path)
            disc = json.loads(child.run("get", "--raw", "/.well-known/openid-configuration"))
            jwks = json.loads(child.run("get", "--raw", "/openid/v1/jwks"))
    except ca.ChildAccessError as e:
        raise CliError(e.code, str(e), EXIT_REFUSED) from None
    except (KubeError, ValueError) as e:
        raise CliError("eso-child-keys-unreadable", f"service account keys of {ns}/{c} unreadable: "
                       f"{str(e)[:200]}", EXIT_FAIL) from None
    return str(disc.get("issuer") or ""), jwks


def _eso_store_params(s, e, cid, key):
    """Ce que le magasin d'un namespace porte (aucune valeur secrète) :
    adresse d'OpenBao vue du cluster enfant, montage KV, préfixe, CA
    publique, montage jwt du cluster, audience."""
    _addr, _ca, kv, prefix = _pt_target(s)
    if s["mode"] == "b1":
        server, ca = (f"https://{e['listener']}" if e.get("listener") else None), e.get("ca_pem")
    else:
        server, ca = s["addr"], ca_of(s.get("ca_file"))
    return {"server": server, "ca_pem": ca, "kv_mount": kv, "prefix": prefix,
            "jwt_mount": oj.eso_mount(cid, key), "audience": oj.eso_audience(cid)}


def _eso_listener_on(s, address):
    """B1 : second écouteur posé par l'agent ; adresse et CA publique
    rangées dans les réglages."""
    st = agent_ok(run_agent({"op": "b1-eso-listener", "address": address}))
    info = st.get("info") or {}
    doc = raw_settings()
    e = _eso_doc(doc)
    e["listener"] = info.get("eso_listener")
    if address:
        e["address"] = address
    e["ca_pem"] = info.get("eso_ca_pem") if info.get("eso_listener") else None
    save_settings(doc)
    return e


def cmd_eso(args):
    return {"status": _eso_status, "listener": _eso_listener, "assistant": _eso_assistant, "add": _eso_add,
            "keys": _eso_keys, "remove": _eso_remove}[args.what](args)


def _eso_status(args):
    e = _eso_doc(raw_settings())
    view = {k: {f: v.get(f) for f in ("harvester", "namespace", "cluster", "mount", "issuer", "keys_sha256",
                                      "namespaces", "node_cidr", "applied", "at", "by")}
            for k, v in e["clusters"].items() if isinstance(v, dict)}
    out({"ok": True, "mode": settings().get("mode"), "listener": e["listener"], "address": e["address"],
         "clusters": view})
    return EXIT_OK


def _eso_listener(args):
    s = settings()
    _pt_target(s)
    if s["mode"] != "b1":
        return refuse("eso-listener-b1-only", "the ESO listener belongs to mode b1; in mode a, child clusters "
                      "reach the OpenBao of the settings")
    if args.off == bool(args.addr):
        return refuse("bad-input", "--addr <address of the host>:<port>, or --off")
    if args.addr:
        try:
            pol.check_eso_listen(args.addr)
        except ValueError as e:
            return refuse("bad-input", str(e))
    e = _eso_doc(raw_settings())
    if e["clusters"] and (args.off or (e["listener"] and e["listener"] != args.addr)):
        # les magasins des clusters enfants visent l'adresse actuelle
        return refuse("eso-listener-in-use", "child clusters still use the ESO listener: remove them first")
    if args.addr and not e["listener"] and not e["clusters"]:
        # point 298 : éteint tant qu'aucun cluster n'a ESO ; l'adresse est
        # gardée, l'écouteur s'allume au premier `eso add`
        doc = raw_settings()
        _eso_doc(doc)["address"] = args.addr
        save_settings(doc)
        step("listener", "done", f"ESO listener address {args.addr} kept; on with the first child cluster")
        out({"ok": True, "listener": None, "address": args.addr, "port": pol.ESO_PORT})
        return EXIT_OK
    step("listener", "running", args.addr or "off")
    e = _eso_listener_on(s, None if args.off else args.addr)
    step("listener", "done", f"ESO listener on {e['listener']}" if e["listener"] else "ESO listener off")
    out({"ok": True, "listener": e["listener"], "port": pol.ESO_PORT,
         "firewall": f"open {e['listener']} (TCP) to the node network of the child clusters"
         if e["listener"] else None})
    return EXIT_OK


def _eso_prepare(args):
    s = settings()
    _pt_target(s)
    cid = s["console_id"]
    h, ns, c, key = _eso_ref(args)
    nss = _eso_namespaces(args)
    try:
        uids = oj.eso_sa_uids(_eso_sa_uids_arg(args), nss)
    except ValueError as e:
        raise CliError("bad-input", str(e), EXIT_REFUSED) from None
    args.sa_uids_doc = uids
    issuer, jwks = _eso_child_keys(args, h, ns, c)
    try:
        pubkeys = oj.pubkeys_of(jwks)
        sha = oj.keys_sha256(jwks)
        oj.eso_mount_config(issuer, pubkeys)
        oj.eso_role_params(cid, key, nss, args.node_cidr, uids)
    except ValueError as e:
        raise CliError("eso-child-keys-unreadable", str(e)[:200], EXIT_FAIL) from None
    return s, cid, (h, ns, c, key), nss, issuer, pubkeys, sha


def _eso_sa_uids_arg(args):
    """`--sa-uid NAMESPACE=UID` (revue 8-10 I-3), ou le dict déjà rangé."""
    raw = getattr(args, "sa_uid", None)
    if isinstance(raw, dict):
        return raw
    out = {}
    for item in raw or []:
        n, sep, u = str(item).partition("=")
        if not sep:
            raise CliError("bad-input", "--sa-uid NAMESPACE=UID", EXIT_REFUSED)
        out[n] = u
    return out


def _eso_assistant(args):
    """Rendu sans rien écrire : commandes du mode A (ou ce que l'agent posera
    en B1) et paramètres du magasin."""
    s, cid, (h, ns, c, key), nss, issuer, pubkeys, sha = _eso_prepare(args)
    addr, _ca, kv, prefix = _pt_target(s)
    cmds = pol.eso_cluster_commands(addr, kv, prefix, cid, key, issuer, pubkeys, nss, args.node_cidr,
                                    args.sa_uids_doc)
    out({"ok": True, "key": key, "mount": oj.eso_mount(cid, key), "keys_sha256": sha, "namespaces": nss,
         "commands": cmds if s["mode"] != "b1" else None,
         "store": _eso_store_params(s, _eso_doc(raw_settings()), cid, key)})
    return EXIT_OK


def _eso_add(args):
    """Pose (ou met à jour) l'authentification d'un cluster enfant : agent en
    B1 (écouteur allumé au premier cluster), commandes en A ; réglages
    tenus ; rend les paramètres du magasin (aucune valeur secrète)."""
    s, cid, (h, ns, c, key), nss, issuer, pubkeys, sha = _eso_prepare(args)
    e = _eso_doc(raw_settings())
    cmds = None
    step("eso", "running", f"{h}/{ns}/{c} ({key}), {len(nss)} namespace(s)")
    if s["mode"] == "b1":
        if not e["listener"]:
            address = args.listen or e["address"]
            if not address:
                return refuse("eso-listener-needed", "the ESO listener has no address: harvester-secrets eso "
                              "listener --addr <address of the host>:8212 (or --listen here)")
            try:
                pol.check_eso_listen(address)
            except ValueError as err:
                return refuse("bad-input", str(err))
            e = _eso_listener_on(s, address)
        agent_ok(run_agent({"op": "b1-eso-cluster", "key": key, "harvester": h, "namespace": ns, "cluster": c,
                            "issuer": issuer, "pubkeys": pubkeys, "namespaces": nss,
                            **({"node_cidr": args.node_cidr} if args.node_cidr else {}),
                            **({"sa_uids": args.sa_uids_doc} if args.sa_uids_doc else {})}))
    else:
        addr, _ca, kv, prefix = _pt_target(s)
        cmds = pol.eso_cluster_commands(addr, kv, prefix, cid, key, issuer, pubkeys, nss, args.node_cidr,
                                        args.sa_uids_doc)
    doc = raw_settings()
    e = _eso_doc(doc)
    e["clusters"][key] = {"harvester": h, "namespace": ns, "cluster": c, "mount": oj.eso_mount(cid, key),
                          "issuer": issuer.rstrip("/"), "keys_sha256": sha, "namespaces": nss,
                          "node_cidr": args.node_cidr, "sa_uids": args.sa_uids_doc,
                          "applied": cmds is None, "at": time.time(),
                          "by": ARGS.actor or os.environ.get("SUDO_USER") or os.environ.get("USER") or "cli"}
    save_settings(doc)
    step("eso", "done", "set by the agent" if cmds is None else "commands for the OpenBao administrator")
    out({"ok": True, "key": key, "mount": oj.eso_mount(cid, key), "keys_sha256": sha, "namespaces": nss,
         "applied": cmds is None, "commands": cmds, "store": _eso_store_params(s, e, cid, key)})
    return EXIT_OK


def _eso_keys(args):
    """Clés des comptes de service d'un cluster enfant : empreinte comparée
    (`eso-keys-changed`) ; `--refresh` repose l'authentification avec les
    clés publiées (mêmes namespaces)."""
    s = settings()
    _pt_target(s)
    h, ns, c, key = _eso_ref(args)
    have = _eso_doc(raw_settings())["clusters"].get(key)
    if not have:
        return refuse("eso-cluster-unknown", f"ESO is not set on {h}/{ns}/{c}")
    issuer, jwks = _eso_child_keys(args, h, ns, c)
    try:
        sha = oj.keys_sha256(jwks)
    except ValueError as e:
        return fail("eso-child-keys-unreadable", str(e)[:200])
    changed = sha != have.get("keys_sha256") or issuer.rstrip("/") != have.get("issuer")
    if not args.refresh:
        out({"ok": True, "key": key, "changed": changed, **({"code": "eso-keys-changed"} if changed else {})})
        return EXIT_OK
    args.namespace = list(have.get("namespaces") or [])
    args.node_cidr = have.get("node_cidr")
    args.sa_uid = dict(have.get("sa_uids") or {})
    args.listen = None
    return _eso_add(args)


def _eso_remove(args):
    """Authentification d'un cluster enfant retirée (agent en B1, commandes
    en A) ; au dernier cluster, l'écouteur de B1 est éteint (point 298)."""
    s = settings()
    addr, _ca, _kv, _prefix = _pt_target(s)
    cid = s["console_id"]
    e = _eso_doc(raw_settings())
    if args.all:
        keys = sorted(e["clusters"])
    else:
        h, ns, c, key = _eso_ref(args)
        keys = [key]
    cmds = []
    for key in keys:
        step("eso", "running", f"remove {key}")
        if s["mode"] == "b1":
            agent_ok(run_agent({"op": "b1-eso-cluster-remove", "key": key}))
        else:
            cmds += pol.eso_remove_commands(addr, cid, key)[0 if not cmds else 1:]
        doc = raw_settings()
        _eso_doc(doc)["clusters"].pop(key, None)
        save_settings(doc)
    left = _eso_doc(raw_settings())["clusters"]
    if s["mode"] == "b1" and not left and _eso_doc(raw_settings())["listener"]:
        _eso_listener_on(s, None)
        step("listener", "done", "ESO listener off (no child cluster left)")
    step("eso", "done", f"{len(keys)} child cluster(s) removed")
    out({"ok": True, "removed": keys, "left": sorted(left), "commands": cmds or None})
    return EXIT_OK


# ---------------------------------------------------------------------------
def parser():
    p = argparse.ArgumentParser(prog="harvester-secrets", description="Console secret store (OpenBao).")
    p.add_argument("--id", help="action id of the console (X-Hops-Action)")
    p.add_argument("--actor", help="person of the console (X-Hops-Actor)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("assistant")
    s.add_argument("--addr", required=True)
    s.add_argument("--console-cidr", required=True)
    s.add_argument("--mount", default=pol.DEFAULT_MOUNT)
    s.add_argument("--prefix")
    s = sub.add_parser("check")
    s.add_argument("--mode", choices=("a", "b1"), required=True)
    for o in ("--addr", "--ca", "--mount", "--prefix"):
        s.add_argument(o)
    s.add_argument("--wrapped-stdin", action="store_true")
    s.add_argument("--transit", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--spec", help=argparse.SUPPRESS)       # console : jeton d'enveloppe et CA par fichier privé
    s = sub.add_parser("enable")
    s.add_argument("--mode", choices=("a", "b1"), required=True)
    for o in ("--addr", "--role-id", "--ca", "--mount", "--prefix", "--bundle"):
        s.add_argument(o)
    s.add_argument("--wrapped-stdin", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--spec", help=argparse.SUPPRESS)
    s = sub.add_parser("upgrade-b1", help="new OpenBao B1 image from a bundle (pre-upgrade snapshot first)")
    s.add_argument("--bundle", required=True)
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("disable")
    s.add_argument("--remove-b1", action="store_true")
    s.add_argument("--leave-plan-secrets", action="store_true",
                   help="OpenBao unreachable: disable anyway, the secrets of stopped plan runs stay on the server")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("migrate")
    s.add_argument("--to", choices=("openbao", "local"), required=True)
    s.add_argument("--class", dest="cls", action="append")
    s.add_argument("--name")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--replace-existing", action="store_true",
                   help="with --name: replace another value already in OpenBao (kept as the previous version)")
    s = sub.add_parser("confirm")
    s.add_argument("--class", dest="cls", required=True)
    s.add_argument("--older-than-days", type=int, help="only originals kept longer (background task)")
    sub.add_parser("outage-test")
    s = sub.add_parser("versions")
    s.add_argument("ref")
    s = sub.add_parser("rollback")
    s.add_argument("ref")
    s.add_argument("--version", type=int, required=True)
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("rotate")
    s.add_argument("what", choices=("secret-id", "unseal-key", "transit", "ssh-kvm"))
    s.add_argument("target", nargs="?")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("offline-copy", help="offline copy of the B1 unseal key (one download, then ack)")
    s.add_argument("what", choices=("export", "done", "ack"))
    s.add_argument("--to", help="export: write the key to this new file (0600), then erase the download copy")
    s.add_argument("--key-id")
    s = sub.add_parser("snapshot")
    s.add_argument("--dest")
    s.add_argument("--keep", type=int, help="snapshots kept in the directory (default: snapshot_keep, 14)")
    s.add_argument("--dry-run", action="store_true")
    sub.add_parser("snapshots", help="snapshots of the set directory and of the agent, no value")
    s = sub.add_parser("settings", help="settings without secret, changed at once")
    s.add_argument("--set", action="append", metavar="KEY=VALUE")
    s = sub.add_parser("sweep-orphans", help="OpenBao secrets no local reference points to")
    s.add_argument("--class", dest="cls", action="append")
    s.add_argument("--min-age-days", type=int, default=7)
    s.add_argument("--tf-dir")
    s.add_argument("--repl-db")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("restore")
    s.add_argument("file")
    s.add_argument("--dry-run", action="store_true")
    sub.add_parser("restore-settle", help="settings pruned to the last restored snapshot (console restart)")
    s = sub.add_parser("bundle")
    s.add_argument("--registry", default=ob.DEFAULT_REGISTRY)
    s.add_argument("--repository", default=ob.DEFAULT_REPOSITORY)
    s.add_argument("--user", required=True)
    s.add_argument("--password-stdin", action="store_true")
    s.add_argument("--tag", default=ob.DEFAULT_TAG)
    s.add_argument("--cosign-key")
    s.add_argument("-o", required=True)
    s.add_argument("--plain-http", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("file")
    s.add_argument("ref")
    s = sub.add_parser("tf-encryption", help="OpenTofu state encryption: server check, Vault acknowledgement")
    s.add_argument("what", choices=("status", "ack-vault"))
    s = sub.add_parser("tf-entity-remove", help="identity entity of a removed encrypted declaration")
    s.add_argument("decl")
    s.add_argument("--done", action="store_true", help="mode a: the administrator removed it")
    s.add_argument("--trial", action="store_true", help="declaration of a dry run: its transit key goes now")
    s = sub.add_parser("person-token", help="per-person OpenBao tokens of the Rancher sign-in (2.10.0)")
    pt = s.add_subparsers(dest="what", required=True)
    pt.add_parser("status")
    x = pt.add_parser("assistant", help="jwt auth method of a Rancher: agent (b1) or commands (a)")
    for o in ("--rancher", "--issuer", "--client-id", "--ca", "--console-cidr"):
        x.add_argument(o)
    x.add_argument("--keys", choices=("discovery", "static"), default="discovery")
    x.add_argument("--spec", help=argparse.SUPPRESS)
    for name in ("check", "enable"):
        x = pt.add_parser(name)
        x.add_argument("--rancher")
        x.add_argument("--id-token-stdin", action="store_true",
                       help="the identity token of the administrator, on stdin (never as an argument)")
        x.add_argument("--spec", help=argparse.SUPPRESS)
    x = pt.add_parser("disable")
    x.add_argument("--rancher")
    x.add_argument("--remove", action="store_true",
                   help="remove the jwt auth method of --rancher, or of every Rancher and every group")
    x = pt.add_parser("groups", help="internal OpenBao groups: list | set NAME | remove NAME | only on|off")
    x.add_argument("action", choices=("list", "set", "remove", "only"))
    x.add_argument("name", nargs="?")
    x.add_argument("--class", dest="cls", action="append")
    x.add_argument("--cluster", action="append")
    x.add_argument("--member", action="append", help="identity entity id")
    x = pt.add_parser("keys", help="static keys of a Rancher: compare, --refresh (old and new), --confirm")
    x.add_argument("--rancher")
    g = x.add_mutually_exclusive_group()
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--confirm", action="store_true")
    s = sub.add_parser("eso", help="External Secrets Operator of the child clusters (2.10.0)")
    es = s.add_subparsers(dest="what", required=True)
    es.add_parser("status")
    x = es.add_parser("listener", help="mode b1: second OpenBao listener for ESO on an address of the host")
    x.add_argument("--addr")
    x.add_argument("--off", action="store_true")
    for name in ("assistant", "add"):
        x = es.add_parser(name)
        x.add_argument("--cluster", help="<harvester>/<namespace>/<cluster>")
        x.add_argument("--namespace", action="append", help="enabled team namespace (the full list)")
        x.add_argument("--kubeconfig", help="kubeconfig of the Harvester cluster (reads the child cluster)")
        x.add_argument("--node-cidr", help="node network of the child cluster (token_bound_cidrs)")
        x.add_argument("--listen", help="mode b1: listener address if it is not set yet")
        x.add_argument("--sa-uid", action="append", metavar="NAMESPACE=UID",
                       help="uid of the hops-eso service account of an enabled namespace (binds the role to it)")
        x.add_argument("--spec", help=argparse.SUPPRESS)
    x = es.add_parser("keys", help="service account keys of a child cluster: compare, --refresh")
    x.add_argument("--cluster")
    x.add_argument("--kubeconfig")
    x.add_argument("--refresh", action="store_true")
    x.add_argument("--spec", help=argparse.SUPPRESS)
    x = es.add_parser("remove")
    x.add_argument("--cluster")
    x.add_argument("--all", action="store_true")
    s = sub.add_parser("tf-keys", help="transit keys of removed declarations (kept 30 days)")
    s.add_argument("what", choices=("list", "delete", "sweep"))
    s.add_argument("decl", nargs="?")
    s.add_argument("--confirm", help="delete: the declaration identifier typed again")
    return p


COMMANDS = {"status": cmd_status, "assistant": cmd_assistant, "check": cmd_check, "enable": cmd_enable,
            "upgrade-b1": cmd_upgrade_b1,
            "disable": cmd_disable, "migrate": cmd_migrate, "confirm": cmd_confirm, "versions": cmd_versions,
            "rollback": cmd_rollback, "outage-test": cmd_outage_test, "rotate": cmd_rotate, "snapshot": cmd_snapshot, "restore": cmd_restore, "restore-settle": cmd_restore_settle,
            "bundle": cmd_bundle, "file": cmd_file, "offline-copy": cmd_offline_copy,
            "tf-encryption": cmd_tf_encryption, "tf-entity-remove": cmd_tf_entity_remove,
            "tf-keys": cmd_tf_keys, "snapshots": cmd_snapshots, "settings": cmd_settings,
            "sweep-orphans": cmd_sweep_orphans, "person-token": cmd_person_token, "eso": cmd_eso}


def _load_spec(path):
    """Fichier de spécification de `_cli_action` (0600, même propriétaire, pas
    de lien) : le jeton d'enveloppe et la CA tapés dans l'interface ne passent
    jamais par la ligne de commande."""
    SPEC.clear()
    if not path:
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd) as f:
        st = os.fstat(f.fileno())
        if st.st_mode & 0o077 or st.st_uid != os.geteuid():
            raise CliError("bad-input", "the spec file must be private (0600, same owner)", EXIT_REFUSED)
        doc = json.loads(f.read(1 << 20) or "{}")
    if isinstance(doc, dict):
        SPEC.update({k: v for k, v in doc.items() if k in ("wrap_token", "ca_pem", "id_token", "rancher_ca",
                                                            "eso_jwks", "eso_issuer")
                     and isinstance(v, str)})


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # `_cli_action(id_arg=True)` de la console ajoute `--id=<action>` en fin
    # de ligne, après la sous-commande : remis devant (option globale)
    ids = [a for a in argv if a.startswith("--id=")]
    if ids:
        argv = ids[-1:] + [a for a in argv if not a.startswith("--id=")]
    args = parser().parse_args(argv)
    ARGS.id, ARGS.actor = args.id, args.actor
    try:
        _load_spec(getattr(args, "spec", None))
    except (OSError, ValueError, CliError) as e:
        return refuse("bad-input", f"spec file unreadable ({type(e).__name__})")
    for k in [k for k in os.environ if k.startswith(("VAULT_", "BAO_"))]:
        os.environ.pop(k, None)
    if _is_root() and AGENT_CHANNEL is None:
        try:
            return _main_as_root(args)
        except CliError as e:
            return (refuse if e.exit_code == EXIT_REFUSED else fail)(e.code, str(e))
    return _dispatch(args)


def _dispatch(args):
    try:
        return COMMANDS[args.cmd](args)
    except CliError as e:
        return (refuse if e.exit_code == EXIT_REFUSED else fail)(e.code, str(e))
    except ss.SecretError as e:
        return fail(e.code, str(e))
    except oc.OpenBaoError as e:
        return fail(e.code, e.detail[:300])


if __name__ == "__main__":
    sys.exit(main())
