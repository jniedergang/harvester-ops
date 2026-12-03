"""2.11.1 : la reconstruction des répliques Longhorn, coupée par l'arrêt,
est rétablie à SA valeur d'avant, après une attente bornée de Longhorn, et
un échec laisse un marqueur pour que le rétablissement se termine plus tard.

Vécu sur harv1 (Harvester 1.9.1) le 01/12/2026 : le démarrage ne réessayait
que 6 fois en 60 s ; après le démarrage à froid, le webhook de Longhorn a mis
plus de 20 minutes à répondre. Le démarrage a abandonné (« Rebuild Longhorn
NON réactivé ») et le cluster a tourné sans reconstruction jusqu'à ce
qu'une personne la rétablisse. Même panne le 09/09/2026. Et la valeur remise
était un 5 écrit en dur, pas celle d'avant l'arrêt.

Les tests exécutent les fonctions de common.sh et le script de démarrage
contre un faux kubectl à états (Longhorn qui devient prêt au bout de N
lectures, webhook qui refuse N patchs, patch accepté sans effet).
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
COMMON = ROOT / "bin" / "lib" / "common.sh"
STARTUP = ROOT / "bin" / "harvester-startup.sh"
SHUTDOWN = ROOT / "bin" / "harvester-shutdown.sh"
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import longhorn_maint as lm  # noqa: E402

FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
st_path = os.environ["FAKE_STATE"]
st = json.load(open(st_path))
args = [a for a in sys.argv[1:] if not a.startswith(("--kubeconfig", "--request-timeout"))]
with open(st_path + ".log", "a") as f:
    f.write(" ".join(args) + "\n")
def save():
    json.dump(st, open(st_path, "w"))
def count(key):
    st[key] = st.get(key, 0) + 1
    save()
    return st[key]
if "crd" in args:
    # 2.11.2 : absent = réponse NotFound du serveur ; "error" = autre échec
    crd = st.get("crd", True)
    if crd is True:
        sys.exit(0)
    if crd == "error":
        print("Unable to connect to the server: dial tcp 10.0.0.1:6443: i/o timeout", file=sys.stderr)
        sys.exit(1)
    print('Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io '
          '"settings.longhorn.io" not found', file=sys.stderr)
    sys.exit(1)
if "daemonset" in args:
    n = count("manager_reads")
    print(1 if n >= st.get("manager_ready_after", 1) else 0, end="")
    sys.exit(0)
if "get" in args and "settings.longhorn.io" in args:
    n = count("setting_reads")
    if n < st.get("readable_after", 1):
        sys.exit(1)
    print(st["value"], end="")
    sys.exit(0)
if "patch" in args and "settings.longhorn.io" in args:
    n = count("patches")
    if n <= st.get("patch_fail", 0):
        print("Internal error occurred: failed calling webhook", file=sys.stderr)
        sys.exit(1)
    body = json.loads(args[args.index("-p") + 1])
    st.setdefault("patched", []).append(body["value"])
    if st.get("patch_sets"):
        st["value"] = st["patch_sets"]             # relu autrement (réglage réécrit par Longhorn)
    elif not st.get("patch_noop"):
        st["value"] = body["value"]
    save()
    sys.exit(0)
sys.exit(0)
'''


@pytest.fixture
def lh(tmp_path):
    """Un faux cluster : `lh.state` (dict) écrit avant chaque appel,
    `lh.run(script)` source common.sh et exécute `script`."""
    fake_dir = tmp_path / "fakebin"
    fake_dir.mkdir()
    kubectl = fake_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IXUSR)
    state_dir = tmp_path / "state"
    state_file = tmp_path / "cluster.json"

    class Lab:
        state = {"value": "5"}
        state_path = state_file
        state_dir_path = state_dir

        def env(self):
            return dict(os.environ, PATH=f"{fake_dir}:{os.environ['PATH']}", FAKE_STATE=str(state_file),
                        HARVESTER_OPS_STATE_DIR=str(state_dir), HARVESTER_OPS_LOG_DIR=str(tmp_path / "log"),
                        LH_RESTORE_INTERVAL="0", NO_COLOR="1")

        def write(self):
            state_file.write_text(json.dumps(self.state))

        def read(self):
            return json.loads(state_file.read_text())

        def run(self, script):
            self.write()
            return subprocess.run(
                ["bash", "-c", f'source "{COMMON}" >/dev/null 2>&1; CLUSTER_NAME=c1 KUBECONFIG_PATH=/k; {script}'],
                capture_output=True, text=True, env=self.env(), timeout=60)

        def marker(self):
            return lm.read(state_dir, "c1")

        def calls(self):
            p = Path(str(state_file) + ".log")
            return p.read_text().splitlines() if p.exists() else []

    return Lab()


# ---------------------------------------------------------------------------
# Le module du marqueur
# ---------------------------------------------------------------------------

def test_marker_is_written_atomically_private_and_per_cluster(tmp_path):
    lm.write(tmp_path, "c1", "3", now=0)
    lm.write(tmp_path, "c2", None, now=0)
    p = lm.marker_path(tmp_path, "c1")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert lm.read(tmp_path, "c1")["previous_value"] == "3"
    assert lm.read(tmp_path, "c2")["previous_value"] is None
    assert lm.read(tmp_path, "c1")["set_at"] == "1970-01-01T00:00:00Z"
    # aucun fichier temporaire laissé derrière
    assert sorted(x.name for x in p.parent.iterdir()) == ["c1.json", "c2.json"]


# Propriétaire du marqueur écrit par root, liens, tubes, liens physiques :
# test_root_cli_no_follow_2111.py (revue C1).


@pytest.mark.parametrize("name", ["../x", "", "a/b", ".hidden", "x" * 70])
def test_marker_refuses_names_that_leave_the_directory(tmp_path, name):
    with pytest.raises(ValueError):
        lm.marker_path(tmp_path, name)


@pytest.mark.parametrize("marker, expected", [
    (None, "5"),
    ({"previous_value": None}, "5"),
    ({"previous_value": ""}, "5"),
    ({"previous_value": "3"}, "3"),
    ({"previous_value": '{"v1":"2","v2":"2"}'}, '{"v1":"2","v2":"2"}'),
])
def test_target_is_the_recorded_value_else_5(marker, expected):
    assert lm.target(marker) == expected


def test_a_damaged_marker_is_not_forgotten(tmp_path):
    p = lm.marker_path(tmp_path, "c1")
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    m = lm.read(tmp_path, "c1")
    assert m["corrupt"] and m["previous_value"] is None and lm.target(m) == "5"


@pytest.mark.parametrize("a, b, same", [
    ("5", "5", True), ("5", " 5", True), ("5", "3", False),
    ('{"v1":"5","v2":"5"}', '{"v2": "5", "v1": "5"}', True),
    ('{"v1":"5"}', '{"v1":"0"}', False),
])
def test_same_value_reads_per_engine_settings(a, b, same):
    assert lm.same(a, b) is same


@pytest.mark.parametrize("value, zero", [
    ("0", True), (" 0", True), ("5", False), ("", False), (None, False),
    ('{"v1":"0","v2":"0"}', True), ('{"v1":"5","v2":"0"}', False),
])
def test_is_zero(value, zero):
    assert lm.is_zero(value) is zero


@pytest.mark.parametrize("marker, current, code", [
    ({"set_maintenance": True, "set_at": "T", "previous_value": "3"}, "0", "maintenance-left"),
    ({"set_maintenance": True, "set_at": "T", "previous_value": "3"}, None, "maintenance-left"),
    ({"set_maintenance": True, "set_at": "T", "previous_value": "3"}, "3", None),   # périmé
    ({"set_maintenance": False, "set_at": "T", "previous_value": "0"}, "0", "disabled"),
    (None, "0", "disabled"),
    (None, "5", None),
    (None, None, None),
])
def test_finding(marker, current, code):
    f = lm.finding(marker, current)
    assert (f or {}).get("code") == code
    if code == "maintenance-left":
        assert f["since"] == "T" and f["target"] == "3"
    if code == "disabled":
        assert f["target"] == "5" and f["since"] is None


# ---------------------------------------------------------------------------
# L'arrêt garde la valeur d'avant
# ---------------------------------------------------------------------------

def test_shutdown_records_the_previous_value_then_sets_0(lh):
    lh.state = {"value": "3"}
    r = lh.run("lh_rebuild_enter_maintenance")
    assert r.returncode == 0, r.stderr
    assert lh.read()["value"] == "0"
    m = lh.marker()
    assert m["previous_value"] == "3" and m["set_maintenance"] is True and m["origin"] == "shutdown"


def test_shutdown_keeps_the_original_value_of_an_unfinished_restore(lh):
    """Arrêt, démarrage qui n'a pas rétabli (0 + marqueur), nouvel arrêt :
    la valeur d'avant reste celle du premier arrêt, pas 0."""
    lm.write(lh.state_dir_path, "c1", "4")
    lh.state = {"value": "0"}
    assert lh.run("lh_rebuild_enter_maintenance").returncode == 0
    assert lh.marker()["previous_value"] == "4"


def test_shutdown_of_a_cluster_already_at_0_leaves_it_to_its_owner(lh):
    lh.state = {"value": "0"}
    assert lh.run("lh_rebuild_enter_maintenance").returncode == 0
    m = lh.marker()
    # 0 n'est jamais une valeur à remettre (revue M1) : gardée comme inconnue
    assert m["previous_value"] is None and m["set_maintenance"] is False
    assert not [c for c in lh.calls() if c.startswith("-n longhorn-system patch")]


def test_shutdown_with_an_unreadable_value_records_unknown(lh):
    lh.state = {"value": "3", "readable_after": 2}
    assert lh.run("lh_rebuild_enter_maintenance").returncode == 0
    assert lh.marker()["previous_value"] is None
    assert lh.read()["value"] == "0"


def test_a_failed_maintenance_patch_leaves_no_marker(lh):
    lh.state = {"value": "5", "patch_fail": 1}
    r = lh.run("lh_rebuild_enter_maintenance")
    assert r.returncode == 1
    assert lh.marker() is None and lh.read()["value"] == "5"


def test_shutdown_dry_run_writes_nothing(lh):
    lh.state = {"value": "5"}
    r = lh.run("DRY_RUN=1 lh_rebuild_enter_maintenance")
    assert r.returncode == 0 and lh.marker() is None and lh.read()["value"] == "5"


def test_the_shutdown_step_uses_it():
    s = SHUTDOWN.read_text()
    step = s[s.index("step_longhorn_maintenance()"):].split("\n}", 1)[0]
    assert "lh_rebuild_enter_maintenance" in step
    assert '\'{"value":"0"}\'' not in step


# ---------------------------------------------------------------------------
# Le démarrage rétablit CETTE valeur, et attend Longhorn
# ---------------------------------------------------------------------------

def test_restore_puts_back_the_recorded_value_and_clears_the_marker(lh):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0"}
    r = lh.run('lh_rebuild_restore 30 restore')
    assert r.returncode == 0, r.stderr
    assert lh.read()["value"] == "3" and lh.marker() is None


def test_restore_without_a_marker_puts_back_5_like_before(lh):
    """Arrêt fait par une version d'avant (aucun marqueur) : comportement
    d'avant, 5."""
    lh.state = {"value": "0"}
    assert lh.run('lh_rebuild_restore 30 restore').returncode == 0
    assert lh.read()["value"] == "5"


def test_restore_waits_for_a_late_longhorn(lh):
    """Le cas du 01/12/2026 : longhorn-manager prêt tard, puis réglage
    illisible, puis webhook qui refuse ; l'ancien code abandonnait à 6."""
    lm.write(lh.state_dir_path, "c1", "5")
    lh.state = {"value": "0", "manager_ready_after": 4, "readable_after": 3, "patch_fail": 8}
    r = lh.run('lh_rebuild_restore 60 restore')
    assert r.returncode == 0, r.stderr + r.stdout
    st = lh.read()
    assert st["value"] == "5" and st["patches"] == 9 and lh.marker() is None
    assert "STEP_EVENT|restore|progress|waiting for Longhorn: longhorn-manager not ready" in r.stderr
    assert "STEP_EVENT|restore|progress|waiting for Longhorn: setting not readable" in r.stderr
    assert "STEP_EVENT|restore|progress|waiting for Longhorn: patch refused" in r.stderr


def test_restore_gives_up_after_the_window_and_keeps_the_marker(lh):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "patch_fail": 10 ** 6}
    r = lh.run('lh_rebuild_restore 1 restore')
    assert r.returncode == 1
    assert lh.marker()["previous_value"] == "3"
    assert "--restore-only" in r.stderr


def test_a_patch_accepted_without_effect_is_not_success(lh):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "patch_noop": True}
    r = lh.run('lh_rebuild_restore 1 restore')
    assert r.returncode == 1 and lh.marker() is not None
    assert "patch not applied (read back: 0)" in r.stderr


def test_a_failure_without_marker_leaves_one_for_the_console(lh):
    lh.state = {"value": "0", "patch_fail": 10 ** 6}
    assert lh.run('lh_rebuild_restore 1 restore').returncode == 1
    m = lh.marker()
    assert m["previous_value"] is None and m["origin"] == "startup"


def test_restore_never_overwrites_a_value_someone_set_meanwhile(lh):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "7"}
    assert lh.run('lh_rebuild_restore 30 restore').returncode == 0
    assert lh.read()["value"] == "7" and "patched" not in lh.read() and lh.marker() is None


def test_restore_leaves_a_cluster_that_was_at_0_before_the_shutdown(lh):
    lm.write(lh.state_dir_path, "c1", "0", set_maintenance=False)
    lh.state = {"value": "0"}
    assert lh.run('lh_rebuild_restore 30 restore').returncode == 0
    assert lh.read()["value"] == "0" and lh.marker() is None and "patched" not in lh.read()


def test_restore_leaves_an_operator_value_alone_without_marker(lh):
    """Avant, 5 écrasait toute valeur (un 3 choisi par l'exploitant)."""
    lh.state = {"value": "3"}
    assert lh.run('lh_rebuild_restore 30 restore').returncode == 0
    assert lh.read()["value"] == "3" and "patched" not in lh.read()


def test_restore_puts_back_a_per_engine_value(lh):
    lm.write(lh.state_dir_path, "c1", '{"v1":"2","v2":"2"}')
    lh.state = {"value": '{"v1":"0","v2":"0"}'}
    assert lh.run('lh_rebuild_restore 30 restore').returncode == 0
    assert lh.read()["value"] == '{"v1":"2","v2":"2"}' and lh.marker() is None


@pytest.mark.parametrize("arg, config, expected", [
    ("", None, "1200"),
    ("90", "longhorn: {restore_timeout: 600}", "90"),
    ("", "longhorn: {restore_timeout: 600}", "600"),
    ("", "longhorn: {restore_timeout: abc}", "1200"),
    ("-3", None, "1200"),
    ("0", None, "1200"),
])
def test_restore_timeout_resolution(lh, tmp_path, arg, config, expected):
    cfg = tmp_path / "config.yaml"
    if config:
        cfg.write_text(config + "\n")
    r = lh.run(f'HARVESTER_OPS_CONFIG="{cfg}" lh_restore_timeout "{arg}"')
    assert r.stdout.strip() == expected, r.stderr


# ---------------------------------------------------------------------------
# Le script : --restore-only et l'étape 4
# ---------------------------------------------------------------------------

def _config(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("clusters:\n  - name: c1\n    kubeconfig: /dev/null\n"
                   "    nodes:\n      - {hostname: n1, ip: 10.0.0.1, role: control-plane}\n")
    return cfg


def _startup(lh, tmp_path, *args):
    lh.write()
    env = dict(lh.env(), HARVESTER_OPS_CONFIG=str(_config(tmp_path)))
    return subprocess.run(["bash", str(STARTUP), "--cluster", "c1", *args], capture_output=True, text=True,
                          env=env, timeout=60, stdin=subprocess.DEVNULL)


def test_restore_only_restores_and_does_nothing_else(lh, tmp_path):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0"}
    r = _startup(lh, tmp_path, "--restore-only", "--longhorn-timeout", "30")
    assert r.returncode == 0, r.stderr
    assert lh.read()["value"] == "3" and lh.marker() is None
    assert "STEP_EVENT|rebuild-restore|done|" in r.stderr
    assert not [c for c in lh.calls() if "uncordon" in c or "readyz" in c or c.startswith("get vm")]


def test_restore_only_failure_exits_non_zero_and_keeps_the_marker(lh, tmp_path):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "patch_fail": 10 ** 6}
    r = _startup(lh, tmp_path, "--restore-only", "--longhorn-timeout", "1")
    assert r.returncode == 1
    assert "STEP_EVENT|rebuild-restore|error|" in r.stderr
    assert lh.marker() is not None


def test_restore_only_takes_the_cluster_lock(lh, tmp_path):
    """Jamais en même temps qu'un arrêt ou un démarrage (verrou de common.sh)."""
    lock_dir = tmp_path / "log"
    lock_dir.mkdir(exist_ok=True)
    lock = lock_dir / ".lock-c1"
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        import time
        for _ in range(50):
            if lock.exists():
                break
            time.sleep(0.05)
        time.sleep(0.2)
        lh.state = {"value": "0"}
        r = _startup(lh, tmp_path, "--restore-only")
        assert r.returncode == 3, r.stderr
        assert lh.read()["value"] == "0"
    finally:
        holder.kill()
        holder.wait()


def test_the_startup_step_waits_with_the_configurable_window():
    s = STARTUP.read_text()
    step = s[s.index("step_restore_cluster_state()"):].split("\n}", 1)[0]
    assert 'lh_rebuild_restore "$LH_RESTORE_TIMEOUT" "restore"' in step
    assert "for attempt in 1 2 3 4 5 6" not in step
    assert '{"value":"5"}' not in step
    assert 'emit_event "restore" "warn"' in step


def test_the_help_documents_the_new_flags():
    r = subprocess.run(["bash", str(STARTUP), "--help"], capture_output=True, text=True)
    assert "--restore-only" in r.stdout and "--longhorn-timeout" in r.stdout



# ---------------------------------------------------------------------------
# Revue de la 2.11.1
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, kept", [
    ("5", "5"), ("12", "12"), (" 3 ", "3"), (7, "7"),
    ("0", None), ("00", None), ("05", None), ("-1", None), ("abc", None), ("", None), (None, None),
    (True, None), ("1e3", None), ("9999999", None),
    ('{"v1":"2","v2":"2"}', '{"v1":"2","v2":"2"}'),
    ('{"v2": 3, "v1": 2}', '{"v1":"2","v2":"3"}'),
    ('{"v1":"0","v2":"5"}', None),                 # v1 (Harvester) coupé
    ('{"v1":"0","v2":"0"}', None),
    ('{"v1":"2","v2":"x"}', None), ('{"v1":true}', None), ('{}', None), ('["5"]', None),
    ('{"../x":"5"}', None), ('{"v1":"5' + '"' * 600 + '}', None),
])
def test_previous_value_is_validated(value, kept):
    """Revue M1 : seule une valeur sûre à remettre est gardée ; jamais 0."""
    assert lm.valid_previous(value) == kept


@pytest.mark.parametrize("prev", ["0", '{"v1":"0","v2":"0"}', "x; rm", "-3"])
def test_target_is_never_zero_nor_garbage(tmp_path, prev):
    d = tmp_path / lm.MARKER_DIR
    d.mkdir(mode=0o700)
    (d / "c1.json").write_text(json.dumps({"previous_value": prev, "set_maintenance": True}))
    m = lm.read(tmp_path, "c1")
    assert m["previous_value"] is None and lm.target(m) == "5"
    assert lm.target({"previous_value": prev}) == "5"


@pytest.mark.parametrize("value, want, ok", [
    ("5", "5", True),
    ('{"v1":"5","v2":"5"}', "5", True),            # Longhorn 1.8+ réécrit le réglage par moteur
    ('{"v1":"5","v2":"3"}', "5", True),
    ('{"v1":"0","v2":"5"}', "5", False),
    ('{"v1":"3","v2":"3"}', "5", False),
    ('{"v1":"2","v2":"2"}', '{"v2":"2","v1":"2"}', True),
    ("0", "5", False), ("", "5", False),
])
def test_restored_reads_per_engine_values(value, want, ok):
    assert lm.restored(value, want) is ok


def test_default_target_read_back_per_engine_is_a_success(lh):
    """Revue M4 : un 5 posé (valeur d'avant inconnue) se relit
    `{"v1":"5","v2":"5"}` : c'est un succès, pas une attente jusqu'au délai."""
    lm.write(lh.state_dir_path, "c1", None)
    lh.state = {"value": "0", "patch_sets": '{"v1":"5","v2":"5"}'}
    r = lh.run("lh_rebuild_restore 2 restore; echo RC=$?")
    assert "RC=0" in r.stdout, r.stderr
    assert lh.marker() is None and lh.read()["patched"] == ["5"]


def test_read_back_with_another_non_zero_value_keeps_it(lh):
    """Relu non nul mais autre (réglé entre-temps) : reconstruction active,
    succès tout de suite, même si la fenêtre se ferme à ce tour."""
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "patch_sets": "7"}
    r = lh.run("lh_rebuild_restore 0 restore; echo RC=$?")
    assert "RC=0" in r.stdout and lh.marker() is None and lh.read()["value"] == "7"


def test_read_back_still_zero_is_a_failure(lh):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "patch_sets": '{"v1":"0","v2":"5"}'}
    r = lh.run("lh_rebuild_restore 1 restore; echo RC=$?")
    assert "RC=1" in r.stdout and lh.marker() is not None


def test_a_new_shutdown_dates_the_pending_marker_again(lh):
    """Revue I1 : la console attend un redémarrage postérieur au marqueur ;
    un nouvel arrêt sur un marqueur en attente le redate (même valeur)."""
    lm.write(lh.state_dir_path, "c1", "4", origin="startup", now=1_000_000_000)
    lh.state = {"value": "0"}
    assert lh.run("lh_rebuild_enter_maintenance").returncode == 0
    m = lh.marker()
    assert m["previous_value"] == "4" and m["origin"] == "shutdown"
    assert lm.parse_time(m["set_at"]) > 1_000_000_000


def test_a_marker_left_by_a_startup_is_dated_before_the_power_on(lh):
    lh.state = {"value": "0", "patch_fail": 10 ** 6}
    r = lh.run("_HOPS_STARTED_AT=1800000000; lh_rebuild_restore 1 restore")
    m = lh.marker()
    assert m["origin"] == "startup" and m["set_at"] == "2027-01-15T08:00:00Z", r.stderr


def test_common_sh_records_when_the_script_started():
    src = COMMON.read_text()
    assert ': "${_HOPS_STARTED_AT:=$(date +%s)}"' in src
    assert '--set-at "$_HOPS_STARTED_AT"' in src


def test_restore_only_if_free_steps_aside_quietly(lh, tmp_path):
    """Revue I2 : lancé par la garde (`--if-free`), un verrou tenu par une
    commande de l'hôte n'est pas un échec : étape `lock` « skipped », sortie 0,
    rien changé."""
    lock_dir = tmp_path / "log"
    lock_dir.mkdir(exist_ok=True)
    lock = lock_dir / ".lock-c1"
    lock.write_text("startup pid 1\n")
    lm.write(lh.state_dir_path, "c1", "3")
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        import time
        time.sleep(0.4)
        lh.state = {"value": "0"}
        r = _startup(lh, tmp_path, "--restore-only", "--if-free")
        assert r.returncode == 0, r.stderr
        assert "STEP_EVENT|lock|skipped|" in r.stderr
        assert "STEP_EVENT|lock|error|" not in r.stderr
        assert lh.read()["value"] == "0" and lh.marker()["previous_value"] == "3"
    finally:
        holder.kill()
        holder.wait()


def test_restore_only_if_free_restores_when_free(lh, tmp_path):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0"}
    r = _startup(lh, tmp_path, "--restore-only", "--if-free", "--longhorn-timeout", "30")
    assert r.returncode == 0 and lh.read()["value"] == "3" and lh.marker() is None
