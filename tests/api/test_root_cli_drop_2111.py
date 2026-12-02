"""2.11.1 : run as root on the host, the harvester-ops tools never execute what
a console-written declaration asks for.

The declarations (`<state>/clusters.d`, the kubeconfigs and SSH keys the
console stores, its SSH settings) are written by the `harvester-ops`
account. Read by root, a kubeconfig's `exec` credential plugin or an SSH
option smuggled in a port, key or user ran as root. Since 2.11.1 every tool
re-runs itself under the console account before reading anything (same
rule as `harvester-secrets`, 2.9.0), and the SSH options are validated and
passed as an array.

Everything runs unprivileged. "Root" is simulated: a fake `id` that answers
0 for the bash scripts, `os.geteuid` stubbed for the Python tools. The
reproduction asserts that what the declaration asks for (a marker file
written by the exec plugin, a `ProxyCommand` reaching ssh) never happens in
the process that believes it is root.
"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "bin"
LIB = BIN / "lib"
COMMON = LIB / "common.sh"
sys.path.insert(0, str(LIB))

DROPPING_TOOLS = ["harvester-kvm.py", "harvester-resources.py", "harvester-capi.py", "harvester-replication.py",
                  "harvester-folders.py", "harvester-registry.py", "harvester-containers.py", "harvester-audit.py",
                  "harvester-artefacts.py", "harvester-vm-transfer.py", "harvester-forklift.py",
                  "harvester-network.py", "harvester-baremetal.py", "harvester-plans.py", "harvester-bookings.py",
                  "harvester-gpus.py"]
DROPPING_SCRIPTS = ["harvester-shutdown.sh", "harvester-startup.sh", "harvester-status.sh"]


@pytest.fixture
def sandbox(tmp_path):
    """A console state with one declared cluster whose kubeconfig carries an
    exec plugin, a fake `id` answering 0, and a fake `ssh` recording argv."""
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "id").write_text('#!/bin/sh\ncase "$1" in -u) echo 0 ;; -un) echo root ;; *) echo "uid=0(root)" ;; esac\n')
    ran = tmp_path / "plugin-ran"
    plugin = tmp_path / "plugin.sh"
    plugin.write_text(f"#!/bin/sh\necho ran >> {ran}\n"
                      'echo \'{"apiVersion":"client.authentication.k8s.io/v1","kind":"ExecCredential",'
                      '"status":{"token":"x"}}\'\n')
    ssh_calls = tmp_path / "ssh-argv"
    (fake / "ssh").write_text(f"#!/bin/sh\nfor a in \"$@\"; do printf '%s\\n' \"$a\"; done >> {ssh_calls}\n"
                              f"echo --- >> {ssh_calls}\n")
    for f in (fake / "id", plugin, fake / "ssh"):
        f.chmod(0o755)
    state = tmp_path / "state"
    (state / "clusters.d").mkdir(parents=True)
    (state / "kubeconfigs").mkdir()
    (state / "kubeconfigs" / "c1.yaml").write_text(json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": "c",
        "clusters": [{"name": "c", "cluster": {"server": "https://127.0.0.1:9", "insecure-skip-tls-verify": True}}],
        "contexts": [{"name": "c", "context": {"cluster": "c", "user": "u"}}],
        "users": [{"name": "u", "user": {"exec": {"apiVersion": "client.authentication.k8s.io/v1",
                                                   "command": str(plugin), "interactiveMode": "Never"}}}]}))

    def declare(**ssh):
        doc = {"name": "c1", "kubeconfig": "kubeconfigs/c1.yaml",
               "ssh": dict({"user": "rancher", "port": 22, "key": ""}, **ssh),
               "nodes": [{"hostname": "n1", "ip": "10.0.0.1", "role": "control-plane"}]}
        (state / "clusters.d" / "c1.yaml").write_text(json.dumps(doc))
    declare()
    cfg = tmp_path / "config.yaml"
    cfg.write_text("clusters: []\n")

    class S:
        pass
    s = S()
    s.ran, s.ssh_calls, s.state, s.declare = ran, ssh_calls, state, declare
    s.env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", NO_COLOR="1",
                 HARVESTER_OPS_STATE_DIR=str(state), HARVESTER_OPS_LOG_DIR=str(tmp_path / "log"),
                 HARVESTER_OPS_CONFIG=str(cfg))
    s.env.pop("KUBECONFIG", None)
    return s


@pytest.mark.parametrize("script, args", [
    ("harvester-status.sh", []),
    ("harvester-startup.sh", ["--restore-only", "--longhorn-timeout", "1"]),
    ("harvester-shutdown.sh", ["--dry-run", "--yes"]),
])
def test_root_never_runs_the_exec_plugin_of_a_console_kubeconfig(sandbox, script, args):
    r = subprocess.run(["bash", str(BIN / script), "--cluster", "c1", *args], capture_output=True, text=True,
                       env=sandbox.env, timeout=90, stdin=subprocess.DEVNULL)
    assert not sandbox.ran.exists(), f"exec plugin ran as 'root': {r.stderr[-800:]}"
    # pas root pour de vrai : la relance sous le compte de la console est refusée, rien n'est lu
    assert r.returncode == 77, r.stderr[-800:]
    assert "Cluster chargé" not in r.stderr


def _ssh(sandbox, **ssh):
    """load_cluster then ssh_exec, root check switched off: only the
    building of the ssh command line is under test."""
    sandbox.declare(**ssh)
    script = (f'source "{COMMON}"\n_hops_is_root() {{ return 1; }}\n'
              'load_cluster c1 >/dev/null || { echo LOAD_REFUSED; exit 0; }\nDRY_RUN=0\n'
              'ssh_exec 10.0.0.1 true\necho DONE')
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=sandbox.env, timeout=60)


@pytest.mark.parametrize("field, value", [
    ("port", "22 -oProxyCommand=/tmp/evil"),
    ("port", "0"),
    ("port", "65536"),
    ("port", "-p22"),
    ("key", "x -oProxyCommand=/tmp/evil"),
    ("key", "/tmp/k -oProxyCommand=/tmp/evil"),
    ("key", "-oProxyCommand=/tmp/evil"),
    ("user", "-oProxyCommand=/tmp/evil"),
    ("user", "a b"),
])
def test_ssh_settings_cannot_add_options(sandbox, field, value):
    r = _ssh(sandbox, **{field: value})
    argv = sandbox.ssh_calls.read_text().splitlines() if sandbox.ssh_calls.exists() else []
    # jamais une option en plus : au mieux un chemin de clé (un seul argument, après -i)
    assert not [a for a in argv if a.startswith("-oProxyCommand")], (argv, r.stderr)
    if field in ("port", "user") or value.startswith("-"):
        assert "LOAD_REFUSED" in r.stdout, (argv, r.stderr)


def test_valid_ssh_settings_reach_ssh_as_separate_arguments(sandbox, tmp_path):
    key = tmp_path / "my key"
    key.write_text("k")
    r = _ssh(sandbox, port=2222, key=str(key), user="rancher")
    assert "DONE" in r.stdout, r.stderr
    argv = sandbox.ssh_calls.read_text().splitlines()
    i = argv.index("-p")
    assert argv[i + 1] == "2222"
    assert argv[argv.index("-i") + 1] == str(key)          # un chemin avec espace reste un argument
    assert argv[argv.index("--") + 1] == "rancher@10.0.0.1"


def test_common_sh_expands_ssh_options_as_an_array():
    src = COMMON.read_text()
    assert "$SSH_OPTS " not in src and '"${SSH_OPTS[@]}"' in src


# ---------------------------------------------------------------------------
# Outils Python : relancés sous le compte de la console avant tout
# ---------------------------------------------------------------------------
_HARNESS = r'''
import os, runpy, sys
sys.path.insert(0, sys.argv[1])
os.geteuid = lambda: 0
import root_drop
def fake(cmd, env=None, fork=None):
    print("DROP " + " ".join(cmd[1:]), flush=True)
    return 0
root_drop.run_unprivileged = fake
sys.argv = [sys.argv[2], "--help"]
runpy.run_path(sys.argv[0], run_name="__main__")
'''


@pytest.mark.parametrize("tool", DROPPING_TOOLS)
def test_python_tool_run_as_root_reruns_under_the_console_account_first(tool, tmp_path):
    r = subprocess.run([sys.executable, "-c", _HARNESS, str(LIB), str(BIN / tool)], capture_output=True,
                       text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.startswith(f"DROP {BIN / tool} --help"), r.stdout[:400]
    assert "usage" not in r.stdout.lower()                # rien d'autre n'a tourné en « root »


@pytest.mark.parametrize("tool", DROPPING_TOOLS)
def test_python_tool_drops_before_importing_its_libraries(tool):
    src = (BIN / tool).read_text()
    i = src.index("root_drop.ensure_unprivileged(")
    head = src[:i]
    # aucune bibliothèque du projet importée avant la relance
    libs = {p.stem for p in LIB.glob("*.py")} - {"root_drop"}
    imported = [line for line in head.splitlines()
                if line.startswith(("import ", "from ")) and line.split()[1].split(".")[0] in libs]
    assert not imported, imported


@pytest.mark.parametrize("script", DROPPING_SCRIPTS)
def test_bash_script_drops_before_reading_a_declaration(script):
    src = (BIN / script).read_text()
    i = src.index('hops_drop_root "$0" "$@"')
    assert src.index('source "$SCRIPT_DIR/lib/common.sh"') < i
    for reader in ("load_cluster", "parse_common_args", "init_logging", "lh_restore_timeout"):
        assert reader not in src[:i], reader


# ---------------------------------------------------------------------------
# bin/lib/root_drop.py
# ---------------------------------------------------------------------------
import root_drop  # noqa: E402


class _Ids:
    def __init__(self, monkeypatch, regain=False):
        self.calls = []
        self.r, self.g, self.groups = [0, 0, 0], [0, 0, 0], [0]
        monkeypatch.setattr(os, "setgroups", lambda g: (self.calls.append(("setgroups", g)),
                                                        setattr(self, "groups", list(g))))
        monkeypatch.setattr(os, "setresgid", lambda *g: (self.calls.append(("setresgid", g)),
                                                         setattr(self, "g", list(g))))
        monkeypatch.setattr(os, "setresuid", lambda *u: (self.calls.append(("setresuid", u)),
                                                         setattr(self, "r", list(u))))
        monkeypatch.setattr(os, "getresuid", lambda: tuple(self.r))
        monkeypatch.setattr(os, "getresgid", lambda: tuple(self.g))
        monkeypatch.setattr(os, "getgroups", lambda: list(self.groups))

        def setuid(u):
            if not regain:
                raise PermissionError(1, "Operation not permitted")
        monkeypatch.setattr(os, "setuid", setuid)


def test_drop_sets_groups_then_gid_then_uid_and_checks(monkeypatch):
    ids = _Ids(monkeypatch)
    root_drop.drop(990, 991)
    assert [c[0] for c in ids.calls] == ["setgroups", "setresgid", "setresuid"]
    assert ids.calls[0][1] == [991] and ids.calls[1][1] == (991,) * 3 and ids.calls[2][1] == (990,) * 3


def test_drop_refuses_when_root_can_be_regained(monkeypatch):
    _Ids(monkeypatch, regain=True)
    with pytest.raises(root_drop.DropError):
        root_drop.drop(990, 991)


def test_drop_refuses_a_partial_drop(monkeypatch):
    ids = _Ids(monkeypatch)
    monkeypatch.setattr(os, "setresuid", lambda *u: ids.calls.append(("setresuid", u)))   # sans effet
    with pytest.raises(root_drop.DropError):
        root_drop.drop(990, 991)


def test_missing_account_is_refused(monkeypatch):
    import pwd
    monkeypatch.setattr(pwd, "getpwnam", lambda n: (_ for _ in ()).throw(KeyError(n)))
    with pytest.raises(root_drop.DropError):
        root_drop.account()


def test_an_account_that_is_root_is_refused(monkeypatch):
    import pwd
    monkeypatch.setattr(pwd, "getpwnam", lambda n: pwd.struct_passwd(("harvester-ops", "x", 0, 0, "", "/", "/bin/sh")))
    with pytest.raises(root_drop.DropError):
        root_drop.account()


def test_clean_env_keeps_only_the_minimum():
    env = {"PATH": "/root/bin:/usr/bin", "HOME": "/root", "LD_PRELOAD": "/x.so", "PYTHONPATH": "/x",
           "KUBECONFIG": "/root/.kube/config", "SSH_AUTH_SOCK": "/run/a", "BASH_ENV": "/x",
           "LANG": "fr_FR.UTF-8", "LC_ALL": "C", "TERM": "xterm", "HARVESTER_OPS_CONFIG": "/etc/c.yaml",
           "https_proxy": "http://p:3128", "SUDO_USER": "ju"}
    out = root_drop.clean_env(env, "/var/lib/harvester-ops", "ju")
    assert out == {"PATH": root_drop.SAFE_PATH, "HOME": "/var/lib/harvester-ops", "USER": "harvester-ops",
                   "LOGNAME": "harvester-ops", "SHELL": "/bin/sh", "HARVESTER_OPS_INVOKED_BY": "ju",
                   "LANG": "fr_FR.UTF-8", "LC_ALL": "C", "TERM": "xterm",
                   "HARVESTER_OPS_CONFIG": "/etc/c.yaml", "https_proxy": "http://p:3128"}


def test_run_unprivileged_is_for_root_only():
    if os.geteuid() == 0:
        pytest.skip("runs unprivileged only")
    with pytest.raises(root_drop.DropError):
        root_drop.run_unprivileged(["/bin/true"])


def test_parent_waits_relays_signals_and_returns_the_code(monkeypatch):
    """The root parent only waits: exit code of the child, Ctrl-C relayed to
    the child's session (it has no terminal of its own)."""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(root_drop, "account", lambda: (990, 991, "/var/lib/harvester-ops"))
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda s, h: handlers.__setitem__(s, h))
    child = subprocess.Popen(["sh", "-c", "exit 5"], start_new_session=True)
    assert root_drop.run_unprivileged(["/bin/true"], env={}, fork=lambda: child.pid) == 5
    assert set(handlers) == set(root_drop._FORWARD) | {signal.SIGTSTP}
    assert handlers[signal.SIGTSTP] is signal.SIG_IGN
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    handlers.clear()

    def fork():
        return child.pid
    real_waitpid = os.waitpid

    def waitpid(pid, opts):
        handlers[signal.SIGINT](signal.SIGINT, None)          # Ctrl-C au parent
        return real_waitpid(pid, opts)
    monkeypatch.setattr(os, "waitpid", waitpid)
    assert root_drop._code(root_drop.run_unprivileged(["/bin/true"], env={}, fork=fork)) == 130


def test_child_without_privileges_refuses_cleanly(tmp_path):
    """A real fork, unprivileged: the drop fails and nothing is executed."""
    if os.geteuid() == 0:
        pytest.skip("runs unprivileged only")
    marker = tmp_path / "ran"
    pid = os.fork()
    if pid == 0:
        root_drop._child(["/bin/sh", "-c", f"touch {marker}"], {}, (os.getuid() + 1, os.getgid() + 1), "/")
    _, status = os.waitpid(pid, 0)
    assert root_drop.exit_code(status) == root_drop.EXIT_REFUSED and not marker.exists()


def test_cli_refuses_when_not_root():
    if os.geteuid() == 0:
        pytest.skip("runs unprivileged only")
    r = subprocess.run([sys.executable, str(LIB / "root_drop.py"), "exec", "--", "true"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == root_drop.EXIT_REFUSED and "only root" in r.stderr


def test_child_leaves_the_terminal_before_dropping_and_closes_inherited_fds():
    """The child runs in a new session (no controlling terminal: no TIOCSTI
    into the root shell) and keeps no descriptor of the root parent beyond
    0, 1 and 2 (source check: this code only runs in a real root fork)."""
    import inspect
    src = inspect.getsource(root_drop._child)
    assert src.index("os.setsid()") < src.index("drop(") < src.index("os.closerange(3") < src.index("os.execve(")
