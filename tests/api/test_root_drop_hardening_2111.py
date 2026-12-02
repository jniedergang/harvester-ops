"""2.11.1 : hardening of the re-run under the console account
(bin/lib/root_drop.py, review of the root drop).

- runs on the host `python3`, which is 3.6 on SLES 15 and RHEL 8 (no
  os.waitstatus_to_exitcode): exit code computed by hand;
- signals blocked from the fork until the relays are set (parent) or until
  the exec (child, dispositions back to default); Ctrl-Z ignored by the
  parent, whose child cannot be stopped with it;
- every inherited descriptor closed, up to the real descriptor limit;
- no capability left after the drop (CapEff, CapPrm, CapAmb);
- stdin from /dev/null when the tool asks nothing;
- relative paths given to file options made absolute before the re-run;
- every tool of bin/ drops, or is exempt with its reason;
- install.sh closes cron, at and lingering for the console account.

The real path (a true root, a true drop) runs in a Python 3.6 container
when HOPS_PY36_PODMAN names podman and the image is present (never pulled).
"""
import ast
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "bin"
LIB = BIN / "lib"
COMMON = LIB / "common.sh"
INSTALL = ROOT / "install.sh"
sys.path.insert(0, str(LIB))
import root_drop  # noqa: E402

PY36_IMAGE = os.environ.get("HOPS_PY36_IMAGE", "docker.io/library/python:3.6-slim")


# ---------------------------------------------------------------------------
# I-1 : Python 3.6
# ---------------------------------------------------------------------------
def _fake_root(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(root_drop, "account", lambda: (990, 991, "/var/lib/harvester-ops"))
    monkeypatch.setattr(signal, "signal", lambda s, h: None)
    monkeypatch.setattr(signal, "pthread_sigmask", lambda how, sigs: set())


@pytest.mark.parametrize("child, code, shell_code", [
    (["sh", "-c", "exit 0"], 0, 0),
    (["sh", "-c", "exit 5"], 5, 5),
    (["sh", "-c", "kill -TERM $$"], -signal.SIGTERM, 128 + signal.SIGTERM),
    (["sh", "-c", "kill -KILL $$"], -signal.SIGKILL, 128 + signal.SIGKILL),
])
def test_exit_code_without_waitstatus_to_exitcode(monkeypatch, child, code, shell_code):
    """Python 3.6 has no os.waitstatus_to_exitcode: the root parent used to
    exit 1 with a traceback after its child had succeeded."""
    monkeypatch.delattr(os, "waitstatus_to_exitcode", raising=False)
    _fake_root(monkeypatch)
    proc = subprocess.Popen(child, start_new_session=True)
    rc = root_drop.run_unprivileged(["/bin/true"], env={}, fork=lambda: proc.pid)
    assert rc == code
    assert root_drop._code(rc) == shell_code


def test_exit_code_of_a_stopped_status_is_refused():
    # WIFSTOPPED (0x7f) : jamais rendu par waitpid sans WUNTRACED, mais jamais 0
    assert root_drop.exit_code(0x137f) == root_drop.EXIT_REFUSED


# API ajoutées après 3.6 qu'un retouche pourrait réintroduire
_POST_36 = {"waitstatus_to_exitcode", "removeprefix", "removesuffix", "pidfd_open", "isqrt",
            "time_ns", "monotonic_ns", "shlex_join", "copy_file_range", "splice", "close_range",
            "eventfd", "memfd_create", "get_terminal_size_ex", "process_time_ns", "fromisoformat"}


def test_root_drop_uses_nothing_newer_than_python_36():
    tree = ast.parse((LIB / "root_drop.py").read_text())
    for node in ast.walk(tree):
        assert not isinstance(node, getattr(ast, "NamedExpr", ())), "walrus (3.8)"
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            assert not getattr(node.args, "posonlyargs", []), "positional-only parameters (3.8)"
        if isinstance(node, ast.Attribute):
            assert node.attr not in _POST_36, node.attr
        if isinstance(node, ast.ImportFrom):
            assert node.module != "__future__", "from __future__ (annotations: 3.7)"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
            assert all(k.arg not in ("capture_output", "text") for k in node.keywords), "subprocess 3.7"


def _podman():
    """The test suite never reaches the host's podman (tests/conftest.py
    guard): the real-root check runs only when HOPS_PY36_PODMAN names the
    podman binary explicitly (release check), and the image is present."""
    podman = os.environ.get("HOPS_PY36_PODMAN", "")
    if not podman or not os.path.isabs(podman) or not os.access(podman, os.X_OK):
        return None
    try:
        ok = subprocess.run([podman, "image", "exists", PY36_IMAGE], timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    return podman if ok else None


_PROBE = ("id -u; grep -E '^(CapEff|CapPrm|SigIgn|SigBlk)' /proc/$$/status; readlink /proc/$$/fd/0; "
          "echo fds:; ls /proc/$$/fd; echo end; echo \"args=$*\"; pwd; exit 7")

_RUN = r'''
set -e
useradd -r -M -d /nonexistent -s /bin/false harvester-ops
mkdir -p /tmp/work && chmod 755 /tmp/work && cd /tmp/work
ulimit -n 100000 2>/dev/null || true
exec 9</etc/hostname
exec 70000</etc/hostname 2>/dev/null || echo "nohighfd"
printf 'import os, sys\nsys.path.insert(0, "/src")\nimport root_drop\n' > tool.py
printf 'root_drop.ensure_unprivileged(paths=("--spec",))\n' >> tool.py
printf 'print("TOOL", os.getuid(), " ".join(sys.argv[1:]))\nsys.exit(4)\n' >> tool.py
set +e
python3 -I /src/root_drop.py exec --stdin-null --path-opt --config -- /bin/sh -c "$PROBE" x --config rel/c.yaml --other rel/o </etc/hostname
echo "rc=$?"
python3 -I /src/root_drop.py exec -- /bin/sh -c 'echo "STDIN=$(readlink /proc/$$/fd/0)"' </etc/hostname
python3 -I /src/root_drop.py exec -- /bin/sh -c 'kill -TERM $$'
echo "rc=$?"
python3 tool.py --spec s.json --name n
echo "rc=$?"
python3 -c 'import sys; print("PY", sys.version_info[0], sys.version_info[1])'
'''


def test_real_drop_under_python_36(tmp_path):
    """True root in a Python 3.6 container: the parent path runs, the code
    is the child's, the child has no capability, default signals, stdin
    from /dev/null, no inherited descriptor (even above 65536), absolute
    --config."""
    podman = _podman()
    if not podman:
        pytest.skip(f"set HOPS_PY36_PODMAN=/usr/bin/podman with the {PY36_IMAGE} image present")
    src = tmp_path / "src"
    src.mkdir()
    shutil.copy(LIB / "root_drop.py", src / "root_drop.py")
    (tmp_path / "run.sh").write_text(_RUN)
    r = subprocess.run([podman, "run", "--rm", "--network=none", "-e", f"PROBE={_PROBE}",
                        "-v", f"{src}:/src:ro,Z", "-v", f"{tmp_path / 'run.sh'}:/run.sh:ro,Z",
                        PY36_IMAGE, "bash", "/run.sh"], capture_output=True, text=True, timeout=180)
    out = r.stdout
    assert "PY 3 6" in out, (out, r.stderr[-1500:])
    assert "Traceback" not in r.stderr, r.stderr[-1500:]
    lines = out.splitlines()
    assert lines[0].strip() not in ("", "0"), out              # uid du compte, pas root
    status = dict(re.findall(r"^(CapEff|CapPrm|SigIgn|SigBlk):\s*([0-9a-f]+)$", out, re.M))
    assert status == {"CapEff": "0" * 16, "CapPrm": "0" * 16, "SigIgn": "0" * 16, "SigBlk": "0" * 16}, out
    assert "/dev/null" in lines                              # --stdin-null
    assert "STDIN=/etc/hostname" in lines                    # sans : l'entrée de root
    fds = lines[lines.index("fds:") + 1:lines.index("end")]
    assert "nohighfd" not in out
    assert fds == ["0", "1", "2"], out
    assert "args=--config /tmp/work/rel/c.yaml --other rel/o" in lines
    assert "/tmp/work" in lines
    assert re.findall(r"^rc=(\d+)$", out, re.M) == ["7", str(128 + signal.SIGTERM), "4"], out
    tool = [ln for ln in lines if ln.startswith("TOOL ")]
    assert len(tool) == 1 and tool[0].split()[1] != "0", out
    assert tool[0].endswith("--spec /tmp/work/s.json --name n"), out


# ---------------------------------------------------------------------------
# M-c : signaux
# ---------------------------------------------------------------------------
def test_parent_blocks_signals_from_fork_until_relays_are_set(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(root_drop, "account", lambda: (990, 991, "/var/lib/harvester-ops"))
    seq = []
    monkeypatch.setattr(signal, "pthread_sigmask", lambda how, sigs: seq.append(("mask", how, set(sigs))))
    monkeypatch.setattr(signal, "signal", lambda s, h: seq.append(("signal", s, h)))
    proc = subprocess.Popen(["sh", "-c", "exit 0"], start_new_session=True)

    def fork():
        seq.append(("fork",))
        return proc.pid
    root_drop.run_unprivileged(["/bin/true"], env={}, fork=fork)
    blocked = set(root_drop._FORWARD) | {signal.SIGTSTP}
    assert seq[0] == ("mask", signal.SIG_BLOCK, blocked)
    assert seq[1] == ("fork",)
    assert seq[-1] == ("mask", signal.SIG_UNBLOCK, blocked)
    relays = [e for e in seq if e[0] == "signal"]
    assert {e[1] for e in relays} == blocked
    assert [e for e in relays if e[1] == signal.SIGTSTP][0][2] is signal.SIG_IGN
    assert all(callable(e[2]) for e in relays if e[1] != signal.SIGTSTP)


def test_parent_unblocks_signals_when_fork_fails(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(root_drop, "account", lambda: (990, 991, "/var/lib/harvester-ops"))
    seq = []
    monkeypatch.setattr(signal, "pthread_sigmask", lambda how, sigs: seq.append(how))

    def fork():
        raise OSError(11, "Resource temporarily unavailable")
    with pytest.raises(OSError):
        root_drop.run_unprivileged(["/bin/true"], env={}, fork=fork)
    assert seq == [signal.SIG_BLOCK, signal.SIG_UNBLOCK]


def test_child_resets_signals_after_the_drop_and_just_before_exec():
    import inspect
    src = inspect.getsource(root_drop._child)
    assert src.index("drop(") < src.index("signal.SIG_DFL") < src.index("SIG_UNBLOCK") < src.index("os.execve(")
    assert {signal.SIGPIPE, signal.SIGXFSZ, signal.SIGTSTP} <= set(root_drop._RESET)
    assert set(root_drop._BLOCKED) <= set(root_drop._RESET)


# ---------------------------------------------------------------------------
# M-d : descripteurs, capacités, python -I
# ---------------------------------------------------------------------------
def _limits(monkeypatch, open_max, nofile):
    import resource
    monkeypatch.setattr(os, "sysconf", lambda name: open_max)
    monkeypatch.setattr(resource, "getrlimit", lambda what: nofile)


@pytest.mark.parametrize("open_max, nofile, expected", [
    (1024, (1024, 524288), 524288),          # limite dure au-dessus de 65536
    (1024, (1024, 4096), 4096),
    (200000, (1024, 4096), 200000),          # SC_OPEN_MAX plus grand
])
def test_fd_ceiling_is_the_real_limit(monkeypatch, open_max, nofile, expected):
    _limits(monkeypatch, open_max, nofile)
    assert root_drop._fd_ceiling() == expected


def test_fd_ceiling_lists_open_descriptors_when_the_limit_is_unbounded(monkeypatch):
    import resource
    _limits(monkeypatch, -1, (1024, resource.RLIM_INFINITY))
    monkeypatch.setattr(os, "listdir", lambda p: ["0", "1", "2", "7", "123456"] if p == "/proc/self/fd" else [])
    assert root_drop._fd_ceiling() == 123457
    _limits(monkeypatch, 1 << 30, (1 << 30, 1 << 30))
    assert root_drop._fd_ceiling() == 123457


def test_child_closes_up_to_the_ceiling():
    import inspect
    src = inspect.getsource(root_drop._child)
    assert "os.closerange(3, _fd_ceiling())" in src


@pytest.mark.parametrize("status, expected", [
    ("CapInh:\t0000000000000000\nCapPrm:\t0000000000000000\nCapEff:\t0000000000000000\n"
     "CapAmb:\t0000000000000000\n", {"CapPrm": 0, "CapEff": 0, "CapAmb": 0}),
    ("CapPrm:\t0000000000000000\nCapEff:\t0000000000000000\n", {"CapPrm": 0, "CapEff": 0}),   # noyau < 4.3
    ("CapPrm:\t0000000000000400\nCapEff:\t0000000000000400\n", {"CapPrm": 0x400, "CapEff": 0x400}),
    ("CapPrm:\t0000000000000000\n", None),                    # CapEff absent
    ("CapEff:\tzz\nCapPrm:\t0\n", None),                     # illisible
])
def test_capabilities_are_read_from_proc_status(tmp_path, status, expected):
    f = tmp_path / "status"
    f.write_text(status)
    assert root_drop.capabilities(str(f)) == expected


def test_capabilities_missing_file(tmp_path):
    assert root_drop.capabilities(str(tmp_path / "absent")) is None


class _Ids:
    def __init__(self, monkeypatch):
        self.r, self.g, self.groups = [0, 0, 0], [0, 0, 0], [0]
        monkeypatch.setattr(os, "setgroups", lambda g: setattr(self, "groups", list(g)))
        monkeypatch.setattr(os, "setresgid", lambda *g: setattr(self, "g", list(g)))
        monkeypatch.setattr(os, "setresuid", lambda *u: setattr(self, "r", list(u)))
        monkeypatch.setattr(os, "getresuid", lambda: tuple(self.r))
        monkeypatch.setattr(os, "getresgid", lambda: tuple(self.g))
        monkeypatch.setattr(os, "getgroups", lambda: list(self.groups))
        monkeypatch.setattr(os, "setuid", lambda u: (_ for _ in ()).throw(PermissionError(1, "denied")))


@pytest.mark.parametrize("caps, refused", [
    ({"CapEff": 0, "CapPrm": 0, "CapAmb": 0}, False),
    ({"CapEff": 0, "CapPrm": 0}, False),
    ({"CapEff": 1 << 21, "CapPrm": 1 << 21}, True),          # CAP_SYS_ADMIN gardé
    ({"CapEff": 0, "CapPrm": 1 << 7}, True),                 # relevable
    ({"CapEff": 0, "CapPrm": 0, "CapAmb": 1 << 12}, True),   # ambiante
    (None, True),                                            # illisible : refus
])
def test_drop_refuses_when_capabilities_remain(monkeypatch, caps, refused):
    _Ids(monkeypatch)
    monkeypatch.setattr(root_drop, "capabilities", lambda path="/proc/self/status": caps)
    if refused:
        with pytest.raises(root_drop.DropError):
            root_drop.drop(990, 991)
    else:
        root_drop.drop(990, 991)


def test_bash_scripts_start_root_drop_isolated():
    src = COMMON.read_text()
    assert 'exec python3 -I "$_HOPS_LIB_DIR/root_drop.py" exec' in src


# ---------------------------------------------------------------------------
# M-a : entrée standard
# ---------------------------------------------------------------------------
def _may_prompt(args, by_default, tty):
    script = (f'source "{COMMON}"\n' + (f"HOPS_PROMPTS_BY_DEFAULT={by_default}\n" if by_default else "")
              + '_hops_may_prompt "$@" && echo ASK || echo NOASK')
    cmd = ["bash", "-c", script, "x", *args]
    if not tty:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout
    master, slave = pty.openpty()
    try:
        r = subprocess.run(cmd, stdin=slave, capture_output=True, text=True, timeout=30)
    finally:
        os.close(master)
        os.close(slave)
    return r.stdout


@pytest.mark.parametrize("args, by_default, tty, asks", [
    ([], "", True, False),                                  # shutdown/status sans -i
    (["--interactive"], "", True, True),
    (["-i", "--cluster", "c"], "", True, True),
    (["-i", "--yes"], "", True, False),
    (["-i", "-y"], "", True, False),
    (["-i"], "", False, False),                             # entrée qui n'est pas un terminal
    ([], "1", True, True),                                  # startup : questions par défaut
    (["--yes"], "1", True, False),
    (["--restore-only"], "1", True, False),
    (["-i", "--restore-only"], "1", True, False),
    ([], "1", False, False),
    (["--", "--interactive"], "", True, False),             # après -- : pas une option
])
def test_tool_may_prompt_only_from_a_terminal_without_yes(args, by_default, tty, asks):
    assert _may_prompt(args, by_default, tty).strip() == ("ASK" if asks else "NOASK")


def _drop_argv(tmp_path, script, args, tty):
    """hops_drop_root with a fake `id` (root) and a fake `python3` that
    prints its argv: what root_drop.py is given."""
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / "id").write_text('#!/bin/sh\necho 0\n')
    (fake / "python3").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    for f in fake.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", NO_COLOR="1")
    cmd = ["bash", str(BIN / script), *args]
    if tty:
        master, slave = pty.openpty()
        try:
            r = subprocess.run(cmd, stdin=slave, capture_output=True, text=True, timeout=30, env=env)
        finally:
            os.close(master)
            os.close(slave)
    else:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, env=env)
    return r.stdout.splitlines()


@pytest.mark.parametrize("script, args, tty, null", [
    ("harvester-startup.sh", ["--cluster", "c"], True, False),
    ("harvester-startup.sh", ["--cluster", "c", "--yes"], True, True),
    ("harvester-startup.sh", ["--cluster", "c"], False, True),
    ("harvester-shutdown.sh", ["--cluster", "c", "--dry-run"], True, True),
    ("harvester-shutdown.sh", ["--cluster", "c", "-i"], True, False),
    ("harvester-status.sh", ["--cluster", "c"], True, True),
])
def test_scripts_give_dev_null_when_no_question_is_asked(tmp_path, script, args, tty, null):
    argv = _drop_argv(tmp_path, script, args, tty)
    head = argv[:argv.index("--")]
    assert head[:3] == ["-I", str(LIB / "root_drop.py"), "exec"], argv
    assert ("--stdin-null" in head) is null, argv
    assert head[head.index("--path-opt") + 1] == "--config", argv
    assert argv[argv.index("--") + 2] == str(BIN / script)


def test_python_tools_keep_stdin_for_their_data():
    import inspect
    src = inspect.getsource(root_drop.ensure_unprivileged)
    assert "stdin_null" not in src


# ---------------------------------------------------------------------------
# M-e : chemins relatifs rendus absolus avant la relance
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("args, expected", [
    (["--config", "c.yaml"], ["--config", "/w/c.yaml"]),
    (["--config=c.yaml"], ["--config=/w/c.yaml"]),
    (["--config", "../etc/c.yaml"], ["--config", "/etc/c.yaml"]),
    (["--config", "/abs/c.yaml"], ["--config", "/abs/c.yaml"]),
    (["--spec", "-"], ["--spec", "-"]),
    (["--spec="], ["--spec="]),
    (["--spec", "https://x/y"], ["--spec", "https://x/y"]),
    (["--name", "c.yaml"], ["--name", "c.yaml"]),                       # pas une option de fichier
    (["c.yaml", "--config"], ["c.yaml", "--config"]),                   # valeur manquante
    (["--config", "a", "--spec", "b"], ["--config", "/w/a", "--spec", "/w/b"]),
    (["--", "--config", "a"], ["--", "--config", "a"]),                 # après -- : rien
    (["--kubeconfig-for", "c1=k.yaml"], ["--kubeconfig-for", "c1=k.yaml"]),    # pas déclarée
])
def test_absolute_paths(args, expected):
    assert root_drop.absolute_paths(args, ("--config", "--spec"), "/w") == expected


@pytest.mark.parametrize("args, expected", [
    (["--kubeconfig-for", "c1=k.yaml"], ["--kubeconfig-for", "c1=/w/k.yaml"]),
    (["--kubeconfig-for=c1=../k.yaml"], ["--kubeconfig-for=c1=/k.yaml"]),
    (["--kubeconfig-for", "c1=/k.yaml"], ["--kubeconfig-for", "c1=/k.yaml"]),
    (["--kubeconfig-for", "noequal"], ["--kubeconfig-for", "noequal"]),
])
def test_absolute_paths_keyed(args, expected):
    assert root_drop.absolute_paths(args, ("--kubeconfig-for",), "/w") == expected


def test_cli_makes_path_options_absolute(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(root_drop, "run_unprivileged",
                        lambda cmd, stdin_null=False: seen.update(cmd=cmd, null=stdin_null) or 0)
    rc = root_drop.main(["exec", "--stdin-null", "--path-opt", "--config", "--", "/bin/bash", "/s.sh",
                         "--config", "c.yaml", "--cluster", "c.yaml"])
    assert rc == 0 and seen["null"] is True
    assert seen["cmd"] == ["/bin/bash", "/s.sh", "--config", str(tmp_path / "c.yaml"), "--cluster", "c.yaml"]


@pytest.mark.parametrize("argv", [
    ["exec"], ["exec", "--"], ["exec", "--bogus", "--", "true"], ["exec", "--path-opt"], ["run", "--", "true"],
])
def test_cli_usage_errors(argv):
    assert root_drop.main(argv) == 2


# Options de fichier local déclarées par chaque outil (complétude vérifiée
# ci-dessous contre ses add_argument)
_NOT_LOCAL = {
    ("harvester-kvm.py", "--source-dir"): "directory on the KVM host",
    ("harvester-kvm.py", "--remove-dir"): "flag",
    ("harvester-audit.py", "--file"): "choice among the report files",
    ("harvester-baremetal.py", "--iso"): "profile apply: an ISO of the console store",
    ("harvester-plans.py", "--iso"): "an ISO of the console store",
    ("harvester-plans.py", "--profile"): "profile name",
    ("harvester-kvm.py", "--expect-config"): "digest",
}
_TOOL_HARNESS = r'''
import os, runpy, sys
sys.path.insert(0, sys.argv[1])
os.geteuid = lambda: 0
import root_drop
def fake(cmd, env=None, fork=None, stdin_null=False):
    print("DROP\0" + "\0".join(cmd[1:]), flush=True)
    return 0
root_drop.run_unprivileged = fake
tool = sys.argv[2]
sys.argv = [tool] + sys.argv[3:]
runpy.run_path(tool, run_name="__main__")
'''


def _declared(tool):
    src = (BIN / tool).read_text()
    m = re.search(r"root_drop\.ensure_unprivileged\(paths=\((.*?)\)\)", src, re.S)
    assert m, tool
    return re.findall(r'"(--[a-z0-9-]+)"', m.group(1))


def _dropping_tools():
    return sorted(p.name for p in BIN.glob("*.py") if "root_drop.ensure_unprivileged(" in p.read_text())


@pytest.mark.parametrize("tool", _dropping_tools())
def test_tool_declares_every_local_file_option(tool):
    src = (BIN / tool).read_text()
    declared = set(_declared(tool))
    options = {}
    for m in re.finditer(r'add_argument\("(--[a-z0-9-]+)"([^)]*)', src):
        options.setdefault(m.group(1), []).append(m.group(2))
    assert declared <= set(options), declared - set(options)          # rien de périmé
    pathlike = {o for o, rest in options.items()
                if re.search(r"(file|dir|kubeconfig|kubeconfig-for|-in|-out|config|spec|db|iso|key|cert|ca)$", o)
                and not any("store_true" in r or "store_false" in r for r in rest)}
    missing = {o for o in pathlike - declared if (tool, o) not in _NOT_LOCAL
               and not all("choices=" in r for r in options[o])}
    assert not missing, missing


@pytest.mark.parametrize("tool", _dropping_tools())
def test_tool_makes_its_file_options_absolute_before_the_rerun(tool, tmp_path):
    opts = _declared(tool)
    args = []
    for o in opts:
        args += [o, f"rel/{o[2:]}"] if o not in root_drop.KEYED_PATH_OPTIONS else [o, f"c1=rel/{o[2:]}"]
    args += ["--name", "rel/keep"]
    r = subprocess.run([sys.executable, "-c", _TOOL_HARNESS, str(LIB), str(BIN / tool), *args],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stderr[-800:]
    line = r.stdout.splitlines()[0].split("\0")
    assert line[0] == "DROP" and line[1] == str(BIN / tool), line
    got = line[2:]
    for o in opts:
        v = got[got.index(o) + 1]
        want = f"{tmp_path}/rel/{o[2:]}"
        assert v == (f"c1={want}" if o in root_drop.KEYED_PATH_OPTIONS else want), (o, v)
    assert got[-2:] == ["--name", "rel/keep"]


# ---------------------------------------------------------------------------
# M-g : inventaire des outils de bin/
# ---------------------------------------------------------------------------
EXEMPT = {
    "harvester-secrets.py": "drops by itself to the console account since 2.9.0",
    "harvester-secrets-agent.py": "root agent of a systemd unit, reads a closed request, no declaration",
    "harvester-ops-update.py": "root update agent of a systemd unit, checks a signed archive",
    "harvester-provider-install.py": "installs a provider from a path or URL typed by the admin",
    "harvester-iso-remaster.sh": "rebuilds an ISO from files given by the admin, reads no declaration",
    "harvester-container-user.sh": "root ExecStartPre, writes a root-owned runtime directory only",
}


def test_every_tool_drops_or_is_exempt_with_a_reason():
    tools = sorted(p.name for p in BIN.iterdir() if p.suffix in (".py", ".sh") and p.is_file())
    assert tools, "no tool found"
    for name in tools:
        src = (BIN / name).read_text()
        drops = ("root_drop.ensure_unprivileged(" in src if name.endswith(".py")
                 else 'hops_drop_root "$0" "$@"' in src)
        if name in EXEMPT:
            assert not drops, f"{name} drops: remove it from EXEMPT"
            assert len(EXEMPT[name]) > 20
        else:
            assert drops, f"{name} neither drops privileges nor is exempt with a reason"
    assert set(EXEMPT) <= set(tools), set(EXEMPT) - set(tools)


# ---------------------------------------------------------------------------
# M-b : install.sh ferme cron, at et linger au compte de la console
# ---------------------------------------------------------------------------
def _harden(tmp_path, files, linger=False, loginctl_rc=0):
    etc = tmp_path / "etc"
    etc.mkdir()
    for name, text in files.items():
        (etc / name).write_text(text)
    lingerdir = tmp_path / "linger"
    lingerdir.mkdir()
    if linger:
        (lingerdir / "harvester-ops").write_text("")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    calls = tmp_path / "loginctl-calls"
    (fake / "loginctl").write_text(f'#!/bin/sh\necho "$@" >> {calls}\nexit {loginctl_rc}\n')
    (fake / "loginctl").chmod(0o755)
    src = INSTALL.read_text()
    m = re.search(r"^harden_service_account\(\) \{.*?^\}", src, re.S | re.M)
    assert m
    script = ("set -eo pipefail\nok() { echo \"OK $*\"; }\nwarn() { echo \"WARN $*\"; }\n"
              + m.group(0) + "\nharden_service_account\necho RC=$?\n")
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", HOPS_HARDEN_ETC=str(etc),
               HOPS_HARDEN_LINGER=str(lingerdir))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    return r, etc, (calls.read_text() if calls.exists() else "")


@pytest.mark.parametrize("files, expect", [
    ({"cron.deny": "guest\n", "at.deny": "nobody\n"},
     {"cron.deny": "guest\nharvester-ops\n", "at.deny": "nobody\nharvester-ops\n"}),
    ({"cron.deny": "guest"}, {"cron.deny": "guest\nharvester-ops\n"}),               # sans fin de ligne
    ({"cron.deny": ""}, {"cron.deny": "harvester-ops\n"}),
    ({"cron.deny": "harvester-ops\n"}, {"cron.deny": "harvester-ops\n"}),          # idempotent
    ({}, {}),                                                                      # rien créé
    ({"cron.allow": "ju\n"}, {"cron.allow": "ju\n"}),                              # allow : intact
])
def test_install_adds_the_account_to_existing_deny_files(tmp_path, files, expect):
    r, etc, _ = _harden(tmp_path, files)
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert {p.name: p.read_text() for p in etc.iterdir()} == expect


def test_install_warns_when_an_allow_file_lists_the_account(tmp_path):
    r, etc, _ = _harden(tmp_path, {"at.allow": "harvester-ops\n"})
    assert "WARN" in r.stdout and "at.allow" in r.stdout and "RC=0" in r.stdout


@pytest.mark.parametrize("linger, rc, called, word", [
    (True, 0, True, "OK"), (True, 1, True, "WARN"), (False, 0, False, None),
])
def test_install_disables_lingering(tmp_path, linger, rc, called, word):
    r, _, calls = _harden(tmp_path, {}, linger=linger, loginctl_rc=rc)
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert (calls.strip() == "disable-linger harvester-ops") is called
    if word:
        assert f"{word} " in r.stdout and "inger" in r.stdout


def test_install_hardens_at_install_and_upgrade():
    src = INSTALL.read_text()
    for fn in ("upgrade() {", "main() {"):
        body = src[src.index(fn):]
        body = body[:body.index("\n}\n")]
        assert "setup_service_account\n    harden_service_account" in body, fn


# ---------------------------------------------------------------------------
# M-e : DRY_RUN de root n'est pas transmis ; une simulation demandée par lui
# ne doit jamais devenir un vrai arrêt
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("dry_env, args, refused", [
    ("1", ["--cluster", "c", "--yes"], True),
    ("yes", ["--cluster", "c", "--yes"], True),
    ("1", ["--cluster", "c", "--yes", "--dry-run"], False),
    ("1", ["--cluster", "c", "-n", "--yes"], False),
    ("0", ["--cluster", "c", "--yes"], False),
    ("", ["--cluster", "c", "--yes"], False),
    ("1", ["--cluster", "c", "--yes", "--", "--dry-run"], True),
])
def test_dry_run_from_the_environment_is_refused_when_run_as_root(tmp_path, dry_env, args, refused):
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "id").write_text('#!/bin/sh\necho 0\n')
    (fake / "python3").write_text('#!/bin/sh\necho REEXEC\n')
    for f in fake.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", NO_COLOR="1", DRY_RUN=dry_env)
    r = subprocess.run(["bash", str(BIN / "harvester-shutdown.sh"), *args], capture_output=True, text=True,
                       timeout=30, env=env, stdin=subprocess.DEVNULL)
    if refused:
        assert r.returncode == 2 and "use --dry-run" in r.stderr and "REEXEC" not in r.stdout, r
    else:
        assert "REEXEC" in r.stdout, r
