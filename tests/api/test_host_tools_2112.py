"""2.11.2 : outils de l'hôte (points 364, 370).

364 : sur un hôte client sans kubectl (hops-upd, 02/12/2026),
`sudo harvester-status.sh` rendait 0 en disant « Longhorn non installé » et
l'arrêt disait « API injoignable ». Les scripts disent maintenant que kubectl
manque et comment poser celui de l'image (install.sh --install-kubectl, sur
demande) ; « Longhorn non installé » ne se dit plus que sur une réponse
NotFound du serveur, et une lecture en échec ne fait plus effacer le
marqueur Longhorn au démarrage.

370 : les scripts et les outils Python lisent `settings.state_dir` et
`settings.log_dir` de la configuration (--config) quand l'environnement ne
dit rien : hors du paquet, le marqueur, le verrou et les journaux allaient
dans les répertoires par défaut.

Mutations rapportées (rapport 2.11.2) : require_kubectl retiré de
load_cluster -> test_kubectl_missing échoue pour les trois scripts ; erreur
de lecture rendue « absent » -> test_crd_probe[error] et
test_restore_only_keeps_the_marker_on_a_read_error échouent ; ordre env /
configuration inversé -> test_bash_dirs[env wins] et test_python_dirs[env
wins] échouent ; question de install.sh à « oui » par défaut ->
test_offer_packaged_kubectl[ask without terminal] échoue.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
COMMON = ROOT / "bin" / "lib" / "common.sh"
INSTALL = ROOT / "install.sh"
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))
import cluster_decl  # noqa: E402
from test_longhorn_rebuild_restore_2111 import SHUTDOWN, STARTUP, _config, _startup, lh, lm  # noqa: E402,F401

SCRIPTS = ("harvester-status.sh", "harvester-shutdown.sh", "harvester-startup.sh")
pytestmark = pytest.mark.skipif(shutil.which("yq") is None, reason="yq needed by the bash tools")


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARVESTER_OPS_")}
    env.update(NO_COLOR="1", **extra)
    return env


@pytest.fixture(scope="module")
def no_kubectl_path(tmp_path_factory):
    """Un PATH où tout est là sauf kubectl (liens vers les outils de
    l'hôte)."""
    d = tmp_path_factory.mktemp("nokubectl")
    for p in os.environ["PATH"].split(":"):
        if not os.path.isdir(p):
            continue
        for name in os.listdir(p):
            if name == "kubectl" or (d / name).exists():
                continue
            src = os.path.join(p, name)
            if os.path.isfile(src) and os.access(src, os.X_OK):
                (d / name).symlink_to(src)
    assert shutil.which("kubectl", path=str(d)) is None
    return str(d)


# ---------------------------------------------------------------------------
# 364 : kubectl absent
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("script", SCRIPTS)
def test_kubectl_missing(tmp_path, no_kubectl_path, script):
    cfg = _config(tmp_path)
    args = ["--cluster", "c1"] + (["--dry-run", "--yes"] if script != "harvester-status.sh" else [])
    r = subprocess.run(["bash", str(ROOT / "bin" / script), *args, "--config", str(cfg)], capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL,
                       env=clean_env(PATH=no_kubectl_path, HARVESTER_OPS_LOG_DIR=str(tmp_path / "log"),
                                     HARVESTER_OPS_STATE_DIR=str(tmp_path / "state")))
    out = r.stdout + r.stderr
    assert r.returncode == 2, out
    assert "kubectl not found in PATH" in out and "--install-kubectl" in out
    assert "non installé" not in out and "not installed" not in out and "injoignable" not in out


@pytest.mark.parametrize("label,crd,state,err", [
    ("present", True, "present", ""),
    ("absent (NotFound)", False, "absent", ""),
    ("error", "error", "unknown", "Unable to connect to the server"),
])
def test_crd_probe(lh, label, crd, state, err):
    lh.state = {"value": "5", "crd": crd}
    r = lh.run('lh_crd_probe settings.longhorn.io; echo "S=$LH_CRD_STATE|E=$LH_CRD_ERR"')
    line = [x for x in r.stdout.splitlines() if x.startswith("S=")][0]
    assert line.startswith(f"S={state}|E="), (label, line)
    assert (err in line) if err else line.endswith("|E=")


@pytest.mark.parametrize("label,stub,state,err", [
    ("failure with no output", "return 1", "unknown", "kubectl failed"),
    ("failure with blank lines only", "printf '\\n  \\n'; return 1", "unknown", "kubectl failed"),
    ("failure with a message", "echo 'error: forbidden'; return 1", "unknown", "error: forbidden"),
    ("NotFound", "echo 'Error from server (NotFound): x'; return 1", "absent", ""),
])
def test_crd_probe_under_set_e(label, stub, state, err):
    """Revue 2.11.2 M-5 : sous `set -eo pipefail`, une erreur kubectl sans
    sortie faisait échouer le `grep -v` de la substitution et arrêtait le
    script au milieu de la sonde."""
    fn = re.search(r"^lh_crd_probe\(\) \{.*?^\}", COMMON.read_text(), re.S | re.M).group(0)
    script = (f"set -eo pipefail\nkc_quiet() {{ {stub}; }}\n{fn}\n"
              'lh_crd_probe settings.longhorn.io\necho "S=$LH_CRD_STATE|E=$LH_CRD_ERR"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, (label, r.stderr)
    assert r.stdout.strip() == f"S={state}|E={err}", label


def test_restore_only_keeps_the_marker_on_a_read_error(lh, tmp_path):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "crd": "error"}
    r = _startup(lh, tmp_path, "--restore-only")
    assert r.returncode == 1, r.stderr
    assert "STEP_EVENT|rebuild-restore|error|Longhorn not read: Unable to connect" in r.stderr
    assert "not installed" not in r.stderr and lh.marker() is not None


def test_restore_only_clears_the_marker_when_longhorn_is_absent(lh, tmp_path):
    lm.write(lh.state_dir_path, "c1", "3")
    lh.state = {"value": "0", "crd": False}
    r = _startup(lh, tmp_path, "--restore-only")
    assert r.returncode == 0 and "Longhorn not installed" in r.stderr and lh.marker() is None


@pytest.mark.parametrize("crd,want,never", [
    (True, None, "non installé"),
    (False, "(Longhorn non installé / not installed)", "non lu"),
    ("error", "(Longhorn non lu / not read: Unable to connect to the server", "non installé"),
])
def test_status_text(lh, tmp_path, crd, want, never):
    lh.state = {"value": "5", "crd": crd}
    lh.write()
    env = dict(lh.env(), HARVESTER_OPS_CONFIG=str(_config(tmp_path)))
    r = subprocess.run(["bash", str(ROOT / "bin" / "harvester-status.sh"), "--cluster", "c1"], capture_output=True,
                       text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    if want:
        assert want in r.stdout
    assert never not in r.stdout


@pytest.mark.parametrize("crd,event", [
    (False, "STEP_EVENT|longhorn-maint|skipped|Longhorn not installed"),
    ("error", "STEP_EVENT|longhorn-maint|skipped|Longhorn not read: Unable to connect"),
])
def test_shutdown_longhorn_step(lh, crd, event):
    fn = re.search(r"^step_longhorn_maintenance\(\) \{.*?^\}", SHUTDOWN.read_text(), re.S | re.M).group(0)
    lh.state = {"value": "5", "crd": crd}
    r = lh.run(fn + "\nstep_longhorn_maintenance")
    assert event in r.stderr, r.stderr


# ---------------------------------------------------------------------------
# 364 : install.sh propose le kubectl de l'image (sur demande)
# ---------------------------------------------------------------------------
FAKE_RUNTIME = r'''#!/bin/sh
case "$1 $2" in
  "image inspect") [ -n "$HAS_IMAGE" ] && exit 0 || exit 1 ;;
esac
if [ "$1" = run ]; then
  echo "$@" >> "$RUNTIME_LOG"
  [ -n "$RUN_FAILS" ] && exit 125
  if [ -n "$BAD_BINARY" ]; then printf '#!/bin/sh\nexit 1\n'; else printf '#!/bin/sh\necho "Client Version: v1.36.0"\n'; fi
  exit 0
fi
exit 1
'''


GOOD_BINARY = b'#!/bin/sh\necho "Client Version: v1.36.0"\n'
BAD_BINARY = b'#!/bin/sh\nexit 1\n'


def _containerfile(release, sha):
    (release / "container").mkdir(parents=True, exist_ok=True)
    line = f"ARG KUBECTL_SHA256={sha}\n" if sha else ""
    (release / "container" / "Containerfile").write_text("ARG KUBECTL_VERSION=v1.36.0\n" + line)


# pin : somme écrite dans le Containerfile du paquet ("good", "bad" = celle du
# binaire cassé, "other" = une autre somme, None = ligne absente)
@pytest.mark.parametrize("label,mode,kubectl,image,exists,bad,pin,installed,word", [
    ("kubectl already there", "ask", True, True, False, False, "good", False, None),
    ("no image", "ask", False, False, False, False, "good", False, "no console image"),
    ("ask without terminal", "ask", False, True, False, False, "good", False, "--install-kubectl"),
    ("forced", "force", False, True, False, False, "good", True, "installed"),
    ("destination exists", "force", False, True, True, False, "good", False, "already exists"),
    ("copied binary broken", "force", False, True, False, True, "bad", False, "Could not install"),
    ("checksum mismatch", "force", False, True, False, False, "other", False, "does not match KUBECTL_SHA256"),
    ("no checksum in the package", "force", False, True, False, False, None, False, "No KUBECTL_SHA256"),
])
def test_offer_packaged_kubectl(tmp_path, no_kubectl_path, label, mode, kubectl, image, exists, bad, pin, installed,
                                word):
    import hashlib
    release = tmp_path / "release"
    _containerfile(release, {"good": hashlib.sha256(GOOD_BINARY).hexdigest(),
                             "bad": hashlib.sha256(BAD_BINARY).hexdigest(),
                             "other": "0" * 64, None: None}[pin])
    src = INSTALL.read_text()
    fn = re.search(r"^offer_packaged_kubectl\(\) \{.*?^\}", src, re.S | re.M).group(0)
    prompt = re.search(r"^prompt_yesno\(\) \{.*?^\}", src, re.S | re.M).group(0)
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "podman").write_text(FAKE_RUNTIME)
    (fake / "podman").chmod(0o755)
    if kubectl:
        (fake / "kubectl").write_text("#!/bin/sh\n")
        (fake / "kubectl").chmod(0o755)
    dest = tmp_path / "bin" / "kubectl"
    dest.parent.mkdir()
    if exists:
        dest.write_text("keep")
    script = ("set -eo pipefail\nok() { echo \"OK $*\"; }\nwarn() { echo \"WARN $*\"; }\ninfo() { echo \"INFO $*\"; }\n"
              "err() { echo \"ERR $*\"; }\nPACKAGED_IMAGE=localhost/harvester-ops:latest\nCONTAINER_RUNTIME=podman\n"
              f"SCRIPT_DIR={release}\n"
              + prompt + "\n" + fn + f"\noffer_packaged_kubectl {mode}\necho RC=$?\n")
    env = clean_env(PATH=f"{fake}:{no_kubectl_path}", HOPS_KUBECTL_DEST=str(dest), RUNTIME_LOG=str(tmp_path / "rt"),
                    **({"HAS_IMAGE": "1"} if image else {}), **({"BAD_BINARY": "1"} if bad else {}))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30,
                       stdin=subprocess.DEVNULL)
    out = r.stdout + r.stderr
    if installed:
        assert "RC=0" in out and dest.is_file() and os.access(dest, os.X_OK), out
        assert "--network none --entrypoint cat localhost/harvester-ops:latest /usr/local/bin/kubectl" in \
            (tmp_path / "rt").read_text()
        assert dest.read_bytes() == GOOD_BINARY
    else:
        assert not dest.exists() or dest.read_text() == "keep", out
        if mode == "force" and not kubectl and image and not exists:
            assert "RC=" not in out, out      # rend 2 : set -e de l'appelant
    if pin is None:
        assert not (tmp_path / "rt").exists(), "no copy without a pinned checksum"
    if word:
        assert word in out, out
    assert not [p for p in dest.parent.iterdir() if p.name.startswith(".kubectl.")]


def test_install_offers_kubectl_at_install_and_upgrade():
    src = INSTALL.read_text()
    assert '"--install-kubectl"' in src and "offer_packaged_kubectl force" in src
    for fn in ("upgrade() {", "main() {"):
        body = src[src.index(fn):]
        body = body[:body.index("\n}\n")]
        assert "install_web_ui\n" in body, fn
        # sous set -eo pipefail, un échec de la copie arrêterait tout : il
        # est dit et l'installation continue
        assert 'offer_packaged_kubectl ask || warn "kubectl not installed (optional)"' in body, fn
        assert re.search(r"^\s*offer_packaged_kubectl ask\s*$", body, re.M) is None, fn


def _install_function(src, name):
    return re.search(rf"^{name}\(\) \{{.*?^\}}", src, re.S | re.M).group(0)


@pytest.mark.parametrize("label,env", [
    ("copy fails", {"RUN_FAILS": "1"}),
    ("checksum mismatch", {"PIN": "0" * 64}),
])
def test_upgrade_completes_when_the_kubectl_copy_fails(tmp_path, no_kubectl_path, label, env):
    """I-1 : la fonction upgrade() réelle, sous set -eo pipefail, avec un
    terminal qui répond oui et une copie du kubectl en échec : la mise à jour
    va jusqu'au bout (agents, désinstalleur, message final)."""
    src = INSTALL.read_text()
    release = tmp_path / "release"
    _containerfile(release, env.get("PIN", __import__("hashlib").sha256(GOOD_BINARY).hexdigest()))
    (release / "VERSION").write_text("9.9.9\n")
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "podman").write_text(FAKE_RUNTIME)
    (fake / "podman").chmod(0o755)
    dest = tmp_path / "bin" / "kubectl"
    dest.parent.mkdir()
    script = "set -eo pipefail\n" + "\n".join(_install_function(src, n) for n in ("offer_packaged_kubectl", "upgrade"))
    script += f"""
PACKAGED_IMAGE=localhost/harvester-ops:latest
SCRIPT_DIR={release}
SYSTEMD_DIR={tmp_path}/units
prompt_yesno() {{ return 0; }}
ok() {{ echo "OK $*"; }}; warn() {{ echo "WARN $*"; }}; info() {{ :; }}; err() {{ echo "ERR $*"; }}
require_root() {{ :; }}; detect_update_python() {{ echo python3; }}; detect_container_runtime() {{ echo podman; }}
install_scripts() {{ :; }}; setup_service_account() {{ :; }}; harden_service_account() {{ :; }}
install_bundles() {{ :; }}; install_web_ui() {{ :; }}
install_update_agent() {{ echo STEP update-agent; }}; install_secrets_agent() {{ echo STEP secrets-agent; }}
install_uninstaller() {{ echo STEP uninstaller; }}
upgrade
echo RC=$?
"""
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                       env=clean_env(PATH=f"{fake}:{no_kubectl_path}", HOPS_KUBECTL_DEST=str(dest),
                                     RUNTIME_LOG=str(tmp_path / "rt"),
                                     HAS_IMAGE="1", **{k: v for k, v in env.items() if k != "PIN"}))
    out = r.stdout + r.stderr
    assert "ERR " in out and "WARN kubectl not installed (optional)" in out, out
    for step in ("STEP update-agent", "STEP secrets-agent", "STEP uninstaller", "OK Upgrade to 9.9.9 installed",
                 "RC=0"):
        assert step in out, out
    assert not dest.exists(), out
    assert not [p for p in dest.parent.iterdir() if p.name.startswith(".kubectl.")]


# ---------------------------------------------------------------------------
# 370 : répertoires d'état et de journaux lus dans la configuration
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,settings,env,state,log", [
    ("config absolute", "settings:\n  state_dir: /srv/st\n  log_dir: /srv/lg\n", {}, "/srv/st", "/srv/lg"),
    ("config relative", "settings:\n  state_dir: st\n  log_dir: lg\n", {}, "{cfg}/st", "{cfg}/lg"),
    ("env wins", "settings:\n  state_dir: /srv/st\n  log_dir: /srv/lg\n",
     {"HARVESTER_OPS_STATE_DIR": "/e/st", "HARVESTER_OPS_LOG_DIR": "/e/lg"}, "/e/st", "/e/lg"),
    ("env for one only", "settings:\n  state_dir: /srv/st\n  log_dir: /srv/lg\n",
     {"HARVESTER_OPS_LOG_DIR": "/e/lg"}, "/srv/st", "/e/lg"),
    ("no settings", "clusters: []\n", {}, "/var/lib/harvester-ops", "/var/log/harvester-ops"),
    ("no config file", None, {}, "/var/lib/harvester-ops", "/var/log/harvester-ops"),
])
def test_bash_dirs(tmp_path, label, settings, env, state, log):
    cfg = tmp_path / "conf" / "config.yaml"
    cfg.parent.mkdir()
    if settings is not None:
        cfg.write_text(settings)
    r = subprocess.run(["bash", "-c", f'source "{COMMON}"; parse_common_args --config "{cfg}" --cluster c1; '
                        'echo "S=$HARVESTER_OPS_STATE_DIR"; echo "L=$HARVESTER_OPS_LOG_DIR"; '
                        'bash -c \'echo "XS=$HARVESTER_OPS_STATE_DIR"\''],
                       capture_output=True, text=True, timeout=30, env=clean_env(**env))
    want_s, want_l = (x.replace("{cfg}", str(cfg.parent)) for x in (state, log))
    assert f"S={want_s}\n" in r.stdout and f"L={want_l}\n" in r.stdout, (label, r.stdout, r.stderr)
    assert f"XS={want_s}\n" in r.stdout                      # exporté pour les outils lancés


def test_restore_only_uses_the_configured_dirs(lh, tmp_path):
    """Bout en bout : sans variable d'environnement, le marqueur est lu dans
    `settings.state_dir`, le journal et le verrou vont dans `settings.log_dir`."""
    st, lg = tmp_path / "cfg-state", tmp_path / "cfg-log"
    lm.write(st, "c1", "3")
    lh.state = {"value": "0"}
    lh.write()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"settings:\n  state_dir: {st}\n  log_dir: {lg}\n" + _config(tmp_path).read_text())
    env = {k: v for k, v in lh.env().items() if k not in ("HARVESTER_OPS_STATE_DIR", "HARVESTER_OPS_LOG_DIR")}
    env["HARVESTER_OPS_CONFIG"] = str(cfg)
    r = subprocess.run(["bash", str(STARTUP), "--cluster", "c1", "--restore-only", "--longhorn-timeout", "30"],
                       capture_output=True, text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert lh.read()["value"] == "3" and lm.read(st, "c1") is None
    assert [p.name for p in lg.glob("*-c1-rebuild-restore.log")] and (lg / ".lock-c1").exists()


# revue 2.11.2 M-6 : côté Python, seul le répertoire d'état se lit dans la
# configuration (HARVESTER_OPS_CONFIG) ; les journaux sont ceux de la console
@pytest.mark.parametrize("label,settings,env,state", [
    ("config absolute", "settings:\n  state_dir: /srv/st\n", {}, "/srv/st"),
    ("config relative", "settings:\n  state_dir: st\n", {}, "{cfg}/st"),
    ("env wins", "settings:\n  state_dir: /srv/st\n", {"HARVESTER_OPS_STATE_DIR": "/e/st"}, "/e/st"),
    ("not a string", "settings:\n  state_dir: [1]\n", {}, "/var/lib/harvester-ops"),
    ("no config file", None, {}, "/var/lib/harvester-ops"),
])
def test_python_dirs(tmp_path, monkeypatch, label, settings, env, state):
    cfg = tmp_path / "conf" / "config.yaml"
    cfg.parent.mkdir()
    if settings is not None:
        cfg.write_text(settings)
    monkeypatch.delenv("HARVESTER_OPS_STATE_DIR", raising=False)
    monkeypatch.setenv("HARVESTER_OPS_CONFIG", str(cfg))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert str(cluster_decl.state_dir()) == state.replace("{cfg}", str(cfg.parent)), label
    assert not hasattr(cluster_decl, "log_dir")


def test_python_dirs_console_default_before_config(tmp_path, monkeypatch):
    """La console passe son propre défaut : il prime sur la configuration."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("settings:\n  state_dir: /srv/st\n")
    monkeypatch.delenv("HARVESTER_OPS_STATE_DIR", raising=False)
    monkeypatch.setenv("HARVESTER_OPS_CONFIG", str(cfg))
    assert str(cluster_decl.state_dir(default="/console/state")) == "/console/state"


def test_python_config_reread_when_changed(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("settings:\n  state_dir: /a\n")
    monkeypatch.delenv("HARVESTER_OPS_STATE_DIR", raising=False)
    monkeypatch.setenv("HARVESTER_OPS_CONFIG", str(cfg))
    assert str(cluster_decl.state_dir()) == "/a"
    cfg.write_text("settings:\n  state_dir: /bb\n")
    assert str(cluster_decl.state_dir()) == "/bb"


def test_console_exports_its_log_dir_to_its_tools():
    src = (ROOT / "web" / "app.py").read_text()
    assert 'os.environ["HARVESTER_OPS_LOG_DIR"] = str(LOG_DIR)' in src
