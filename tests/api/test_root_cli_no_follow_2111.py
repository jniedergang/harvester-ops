"""2.11.1 : root, running the shutdown or startup on the host, never writes,
reads, removes or hands over a file by following an entry planted by the
console account.

`sudo harvester-shutdown.sh` / `harvester-startup.sh` run as root and work in
directories that belong to the console account (its container mounts them
read-write): the Longhorn marker in `<state>/longhorn-maintenance/`, the
cluster lock and the logs in `/var/log/harvester-ops`. Each case below plants
a link, a FIFO or a hard link (or swaps an entry at the worst moment) and
checks that the file or directory outside stays untouched and is never
handed over. Everything runs unprivileged, in temporary directories: a
chown or a chmod is recorded (which inode it would change), not done.
Same approach as the 2.8.3 tests (test_root_writes_no_follow_283.py).
"""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "bin" / "lib"
COMMON = LIB / "common.sh"
sys.path.insert(0, str(LIB))
import longhorn_maint as lm  # noqa: E402


def ino(p):
    st = os.stat(p, follow_symlinks=False)
    return st.st_dev, st.st_ino


@pytest.fixture
def root(monkeypatch):
    """geteuid() says root; every chown/fchown/chmod/fchmod is recorded as
    (inode, uid, gid) or (inode, mode) and not done (chmod is still done:
    the files are ours)."""
    seen = {"chown": [], "chmod": []}
    real_chmod, real_fchmod = os.chmod, os.fchmod

    def rec_chown(path, uid, gid, *, dir_fd=None, follow_symlinks=True):
        st = os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        seen["chown"].append(((st.st_dev, st.st_ino), uid, gid))

    def rec_fchown(fd, uid, gid):
        st = os.fstat(fd)
        seen["chown"].append(((st.st_dev, st.st_ino), uid, gid))

    def rec_chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
        st = os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        seen["chmod"].append(((st.st_dev, st.st_ino), mode))
        real_chmod(path, mode, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def rec_fchmod(fd, mode):
        st = os.fstat(fd)
        seen["chmod"].append(((st.st_dev, st.st_ino), mode))
        real_fchmod(fd, mode)

    monkeypatch.setattr(os, "chown", rec_chown)
    monkeypatch.setattr(os, "fchown", rec_fchown)
    monkeypatch.setattr(os, "lchown", lambda *a, **k: None)
    monkeypatch.setattr(os, "chmod", rec_chmod)
    monkeypatch.setattr(os, "fchmod", rec_fchmod)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    seen["inodes"] = lambda kind: [x[0] for x in seen[kind]]
    return seen


@pytest.fixture
def state(tmp_path):
    s = tmp_path / "state"
    s.mkdir()
    return s


@pytest.fixture
def victim(tmp_path):
    v = tmp_path / "outside"
    v.mkdir(mode=0o755)
    f = v / "c1.json"
    f.write_text(json.dumps({"previous_value": "9", "set_maintenance": True}))
    return v


def _cli(state, *args, timeout=10):
    return subprocess.run([sys.executable, str(LIB / "longhorn_maint.py"), *args,
                           "--state-dir", str(state), "--cluster", "c1"],
                          capture_output=True, text=True, timeout=timeout)


# ---------------------------------------------------------------------------
# Marqueur Longhorn
# ---------------------------------------------------------------------------
def test_marker_dir_planted_as_a_link_is_not_followed(state, victim, root):
    (state / "longhorn-maintenance").symlink_to(victim)
    lm.write(state, "c1", "3")
    # rien n'a bougé dehors : ni mode, ni contenu, ni propriétaire
    assert stat.S_IMODE(victim.stat().st_mode) == 0o755
    assert json.loads((victim / "c1.json").read_text())["previous_value"] == "9"
    assert sorted(p.name for p in victim.iterdir()) == ["c1.json"]
    assert ino(victim) not in root["inodes"]("chown") + root["inodes"]("chmod")
    assert ino(victim / "c1.json") not in root["inodes"]("chown")
    # le lien a été remplacé par un vrai répertoire, où le marqueur est écrit
    d = state / "longhorn-maintenance"
    assert d.is_dir() and not d.is_symlink()
    assert lm.read(state, "c1")["previous_value"] == "3"


def test_marker_planted_as_a_link_is_replaced_never_followed(state, victim, root):
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    (d / "c1.json").symlink_to(victim / "c1.json")
    lm.write(state, "c1", "3")
    assert json.loads((victim / "c1.json").read_text())["previous_value"] == "9"
    assert ino(victim / "c1.json") not in root["inodes"]("chown") + root["inodes"]("chmod")
    assert not (d / "c1.json").is_symlink()


def test_marker_temp_file_swapped_for_a_link_is_not_handed_over(state, victim, root, monkeypatch):
    """The console replaces the temporary file by a link right after it was
    written: nothing may follow it (owner, mode, content)."""
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    real_fsync = os.fsync

    def fsync_then_swap(fd):
        real_fsync(fd)
        for p in d.iterdir():
            if p.name.startswith(".c1.") and not p.is_symlink():
                p.unlink()
                p.symlink_to(victim / "c1.json")
    monkeypatch.setattr(os, "fsync", fsync_then_swap)
    try:
        lm.write(state, "c1", "3")
    except OSError:
        pass
    assert json.loads((victim / "c1.json").read_text())["previous_value"] == "9"
    assert ino(victim / "c1.json") not in root["inodes"]("chown") + root["inodes"]("chmod")


def test_marker_temp_name_already_planted_is_never_opened(state, victim, root, monkeypatch):
    """A link planted under every temporary name root may pick: root fails
    cleanly, the target stays untouched."""
    import safe_fs
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(safe_fs.secrets, "token_hex", lambda n=6: "ab" * n)
    (d / f".c1.json.{'ab' * 6}").symlink_to(victim / "c1.json")
    with pytest.raises(OSError):
        lm.write(state, "c1", "3")
    assert json.loads((victim / "c1.json").read_text())["previous_value"] == "9"
    assert ino(victim / "c1.json") not in root["inodes"]("chown") + root["inodes"]("chmod")


def test_marker_written_by_root_is_given_only_what_it_created(state, root):
    st = os.stat(state)
    lm.write(state, "c1", "3")
    d = state / "longhorn-maintenance"
    marker = d / "c1.json"
    owned = {(i, u, g) for i, u, g in root["chown"]}
    # le répertoire créé et le marqueur, au propriétaire du répertoire d'état
    assert (ino(d), st.st_uid, st.st_gid) in owned
    assert (ino(marker), st.st_uid, st.st_gid) in owned
    assert {i for i, _u, _g in owned} <= {ino(d), ino(marker)}
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    # un second passage ne redonne pas le répertoire existant
    root["chown"].clear()
    lm.write(state, "c1", "4")
    assert ino(d) not in root["inodes"]("chown")


def test_marker_not_root_hands_nothing_over(state, root, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    lm.write(state, "c1", "3")
    assert root["chown"] == []


def test_marker_fifo_does_not_block_and_counts_as_damaged(state):
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    os.mkfifo(d / "c1.json")
    r = _cli(state, "state", timeout=10)               # bloquait pour toujours avant
    assert r.returncode == 0 and r.stdout.strip() == "maintenance"
    # un nouvel arrêt remplace le tube, le rétablissement l'efface
    lm.write(state, "c1", "3")
    assert (d / "c1.json").is_file() and lm.read(state, "c1")["previous_value"] == "3"
    os.unlink(d / "c1.json")
    os.mkfifo(d / "c1.json")
    assert lm.clear(state, "c1") is True and not os.path.lexists(d / "c1.json")


@pytest.mark.parametrize("plant", ["symlink", "hardlink"])
def test_marker_read_refuses_a_link(state, victim, plant):
    """A marker that is a link to a file root can read is not read: its
    value would be root's choice of the console."""
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    if plant == "symlink":
        (d / "c1.json").symlink_to(victim / "c1.json")
    else:
        os.link(victim / "c1.json", d / "c1.json")
    m = lm.read(state, "c1")
    assert m["corrupt"] is True and m["previous_value"] is None
    assert lm.target(m) == "5"


def test_marker_read_refuses_an_oversized_file(state):
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    (d / "c1.json").write_text(json.dumps({"previous_value": "3", "pad": "x" * (1 << 17)}))
    assert lm.read(state, "c1")["corrupt"] is True


def test_marker_dir_planted_as_a_link_is_not_read_nor_cleared_through(state, victim):
    (state / "longhorn-maintenance").symlink_to(victim)
    m = lm.read(state, "c1")
    assert m is not None and m["previous_value"] is None          # jamais le 9 du dehors
    lm.clear(state, "c1")
    assert (victim / "c1.json").exists()                           # pas effacé au travers
    assert not os.path.lexists(state / "longhorn-maintenance")     # le lien, lui, est retiré


def test_marker_clear_never_follows_a_link(state, victim):
    d = state / "longhorn-maintenance"
    d.mkdir(mode=0o700)
    (d / "c1.json").symlink_to(victim / "c1.json")
    assert lm.clear(state, "c1") is True
    assert (victim / "c1.json").exists() and not os.path.lexists(d / "c1.json")


def test_marker_module_uses_safe_fs_only():
    src = (LIB / "longhorn_maint.py").read_text()
    for banned in ("os.replace(", ".read_text(", "os.unlink(", "unlink(missing_ok", "os.chown(", "os.chmod(",
                   "tempfile.", ".mkdir(", "open("):
        assert banned not in src, banned
    assert "SafeDir.open_base(" in src


# ---------------------------------------------------------------------------
# Verrou du cluster et journaux (common.sh)
# ---------------------------------------------------------------------------
def _bash(log_dir, script, timeout=20, extra_env=None):
    env = dict(os.environ, NO_COLOR="1", HARVESTER_OPS_LOG_DIR=str(log_dir), **(extra_env or {}))
    return subprocess.run(["bash", "-c", f'source "{COMMON}"\nCLUSTER_NAME=c1\n{script}'],
                          capture_output=True, text=True, env=env, timeout=timeout)


@pytest.fixture
def logdir(tmp_path):
    d = tmp_path / "log"
    d.mkdir()
    return d


@pytest.fixture
def precious(tmp_path):
    f = tmp_path / "authorized_keys"
    f.write_text("root key\n")
    return f


def test_lock_planted_as_a_link_is_neither_written_nor_truncated(logdir, precious):
    (logdir / ".lock-c1").symlink_to(precious)
    r = _bash(logdir, "acquire_cluster_lock shutdown\necho ACQUIRED")
    assert "ACQUIRED" in r.stdout, r.stderr
    assert precious.read_text() == "root key\n"
    lock = logdir / ".lock-c1"
    assert lock.is_file() and not lock.is_symlink()
    assert "shutdown pid" in lock.read_text()


def test_lock_planted_as_a_fifo_does_not_block(logdir):
    os.mkfifo(logdir / ".lock-c1")
    r = _bash(logdir, "acquire_cluster_lock shutdown\necho ACQUIRED", timeout=20)   # bloquait avant
    assert "ACQUIRED" in r.stdout, r.stderr
    assert (logdir / ".lock-c1").is_file()


def test_lock_planted_as_a_hard_link_is_not_written(logdir, precious):
    os.link(precious, logdir / ".lock-c1")
    r = _bash(logdir, "acquire_cluster_lock shutdown\necho ACQUIRED")
    assert "ACQUIRED" in r.stdout, r.stderr
    assert precious.read_text() == "root key\n"


def test_busy_lock_note_is_never_read_through_a_link(logdir, tmp_path):
    """The holder's note is shown when the lock is busy; a link to a file
    someone else holds locked must not make root print that file."""
    secret = tmp_path / "shadow"
    secret.write_text("SECRET-LINE\n")
    holder = subprocess.Popen(["flock", str(secret), "sleep", "20"])
    try:
        time.sleep(0.5)
        (logdir / ".lock-c1").symlink_to(secret)
        r = _bash(logdir, "acquire_cluster_lock shutdown\necho ACQUIRED")
        assert "SECRET-LINE" not in r.stdout + r.stderr
    finally:
        holder.kill()
        holder.wait()


def test_busy_lock_shows_the_note_of_the_holder(logdir):
    lock = logdir / ".lock-c1"
    lock.write_text("startup pid 42 since 2026-12-01 10:00:00\n")
    holder = subprocess.Popen(["flock", str(lock), "sleep", "20"])
    try:
        time.sleep(0.5)
        r = _bash(logdir, "acquire_cluster_lock shutdown\necho ACQUIRED")
        assert r.returncode == 3 and "ACQUIRED" not in r.stdout
        assert "startup pid 42" in r.stderr
    finally:
        holder.kill()
        holder.wait()


def _upcoming_log_names(action, seconds=8):
    now = time.time()
    return [f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now + i))}-c1-{action}.log"
            for i in range(-1, seconds)]


def test_log_name_planted_as_a_link_is_not_truncated(logdir, precious):
    for name in _upcoming_log_names("shutdown"):
        (logdir / name).symlink_to(precious)
    r = _bash(logdir, "init_logging shutdown\nlog_info hello-log\necho LOG=$_log_file")
    assert precious.read_text() == "root key\n", r.stderr
    log = Path(r.stdout.split("LOG=", 1)[1].strip())
    assert log.parent == logdir and log.is_file() and not log.is_symlink()
    assert "hello-log" in log.read_text()


def test_log_swapped_for_a_link_during_the_run_is_not_written(logdir, precious):
    r = _bash(logdir, 'init_logging shutdown\nkeep="$_log_file.kept"\nln "$_log_file" "$keep"\n'
                      'rm -f "$_log_file"\nln -s "' + str(precious) + '" "$_log_file"\n'
                      'log_info after-swap\nemit_event x done after-swap-event\necho KEEP=$keep')
    assert precious.read_text() == "root key\n", r.stderr
    kept = Path(r.stdout.split("KEEP=", 1)[1].strip())
    text = kept.read_text()
    assert "after-swap" in text and "after-swap-event" in text


def test_log_is_listed_by_the_console(logdir):
    """Same name as before: the Activity tab lists CLI logs by their name."""
    sys.path.insert(0, str(ROOT / "web"))
    os.environ.setdefault("HARVESTER_OPS_DISABLE_RATELIMIT", "1")
    import app as wapp
    for action in ("startup", "rebuild-restore"):
        r = _bash(logdir, f"init_logging {action}\nlog_info x\necho LOG=$_log_file")
        name = Path(r.stdout.split("LOG=", 1)[1].strip()).name
        m = wapp._LOG_NAME_RE.match(name)
        assert m and m.group("cluster") == "c1" and m.group("action") == action, name


# ---------------------------------------------------------------------------
# L'aide qui ouvre verrou et journaux (bin/lib/cli_files.py), lancée par root
# ---------------------------------------------------------------------------
import cli_files  # noqa: E402
import safe_fs  # noqa: E402


def test_lock_created_by_root_goes_to_the_owner_of_the_directory(logdir, root):
    st = os.stat(logdir)
    with safe_fs.SafeDir.open_base(logdir) as d:
        fd = cli_files.open_lock(d, ".lock-c1")
        os.close(fd)
    lock = logdir / ".lock-c1"
    assert root["chown"] == [(ino(lock), st.st_uid, st.st_gid)]
    assert stat.S_IMODE(lock.stat().st_mode) == 0o640


def test_lock_existing_file_is_kept_and_never_handed_over(logdir, root):
    lock = logdir / ".lock-c1"
    lock.write_text("startup pid 1\n")
    before = ino(lock)
    with safe_fs.SafeDir.open_base(logdir) as d:
        os.close(cli_files.open_lock(d, ".lock-c1"))
    assert ino(lock) == before and root["chown"] == [] and root["chmod"] == []


@pytest.mark.parametrize("plant", ["symlink", "fifo", "hardlink", "dir"])
def test_lock_entry_that_is_not_a_plain_file_is_replaced(logdir, precious, root, plant):
    lock = logdir / ".lock-c1"
    if plant == "symlink":
        lock.symlink_to(precious)
    elif plant == "fifo":
        os.mkfifo(lock)
    elif plant == "hardlink":
        os.link(precious, lock)
    else:
        lock.mkdir()
        (lock / "inside").write_text("x")
    with safe_fs.SafeDir.open_base(logdir) as d:
        os.close(cli_files.open_lock(d, ".lock-c1"))
    assert lock.is_file() and not lock.is_symlink() and lock.stat().st_nlink == 1
    assert precious.read_text() == "root key\n"
    assert ino(precious) not in root["inodes"]("chown") + root["inodes"]("chmod")
    assert [i for i, _u, _g in root["chown"]] == [ino(lock)]
    if plant == "dir":                    # écarté sous un nom caché, pas parcouru
        aside = [p for p in logdir.iterdir() if p.name.startswith("..lock-c1.set-aside.")]
        assert len(aside) == 1 and (aside[0] / "inside").read_text() == "x"


def test_lock_left_to_root_by_an_older_version_is_still_usable_read_only(logdir, monkeypatch):
    """The console account cannot open a root-owned 0644 lock for writing:
    it still gets a descriptor to flock (the note is just not refreshed)."""
    lock = logdir / ".lock-c1"
    lock.write_text("old\n")
    real_open = os.open

    def deny_write(path, flags, *a, **k):
        if path == ".lock-c1" and flags & os.O_RDWR:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", deny_write)
    before = ino(lock)
    with safe_fs.SafeDir.open_base(logdir) as d:
        fd = cli_files.open_lock(d, ".lock-c1")
    try:
        assert os.fstat(fd).st_ino == before[1]
        assert os.get_blocking(fd)
    finally:
        os.close(fd)


def test_log_created_by_root_stays_root_and_is_readable_by_the_group(logdir, root):
    st = os.stat(logdir)
    with safe_fs.SafeDir.open_base(logdir) as d:
        fd, name = cli_files.open_log(d, 1_800_000_000, "-c1-shutdown.log")
        os.close(fd)
    log = logdir / name
    assert root["chown"] == [(ino(log), 0, st.st_gid)]
    assert stat.S_IMODE(log.stat().st_mode) == 0o640


def test_log_name_taken_moves_to_the_next_second(logdir, precious):
    stamp = 1_800_000_000
    first = time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp)) + "-c1-shutdown.log"
    (logdir / first).symlink_to(precious)
    with safe_fs.SafeDir.open_base(logdir) as d:
        fd, name = cli_files.open_log(d, stamp, "-c1-shutdown.log")
        os.write(fd, b"line\n")
        os.close(fd)
    assert name == time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp + 1)) + "-c1-shutdown.log"
    assert precious.read_text() == "root key\n"


def test_lock_note_cannot_forge_lines(logdir):
    lock = logdir / ".lock-c1"
    lock.write_text("")
    fd = os.open(lock, os.O_RDWR)
    try:
        cli_files._note(fd, "startup pid 1\n2026 [ERROR] forged\x1b[31m")
        assert lock.read_text().count("\n") == 1 and "\\x0a" in lock.read_text()
        assert cli_files._show(fd).startswith("startup pid 1")
    finally:
        os.close(fd)


def test_common_sh_never_opens_the_log_dir_by_path():
    """Every redirection to the lock and the logs goes through a descriptor
    opened by cli_files.py (source check: a new `>> "$_log_file"` would
    reopen by name and follow a link)."""
    src = COMMON.read_text()
    for banned in ('>> "$_log_file"', '> "$_log_file"', '> "$lock"', '>>"$lock"', 'cat "$lock"',
                   '9>>', ': > "$_log_file"'):
        assert banned not in src, banned
    assert src.count('>&"$_log_fd"') >= 3


def test_marker_read_without_a_usable_state_dir_knows_nothing(tmp_path):
    """A state directory that is missing or is itself a link (the
    administrator's choice, its parent belongs to root) is not read through,
    and does not turn every cluster into a damaged marker."""
    real = tmp_path / "real"
    (real / lm.MARKER_DIR).mkdir(parents=True)
    (real / lm.MARKER_DIR / "c1.json").write_text(json.dumps({"previous_value": "3"}))
    (tmp_path / "state").symlink_to(real)
    assert lm.read(tmp_path / "state", "c1") is None
    assert lm.read(tmp_path / "missing", "c1") is None
    with pytest.raises(OSError):
        lm.write(tmp_path / "state", "c1", "4")
