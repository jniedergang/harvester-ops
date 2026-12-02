"""2.11.0 tâche 2 : la roue harvester-reports embarquée.

La roue n'est pas sur PyPI : sa version et sa somme sont épinglées dans
`scripts/embedded-providers.env` (point 345), `scripts/fetch-harvester-reports.sh`
la télécharge depuis la release GitHub et la vérifie contre l'épingle,
`package.sh` la pose dans `web/vendor/`, l'image l'installe hors index et
`install.sh` la recopie sous la racine de la console.

Le téléchargement est éprouvé contre un serveur HTTPS local (certificat de
banc passé à curl par CURL_CA_BUNDLE) et la copie locale de développement
(HARVESTER_REPORTS_WHEEL) ; la comparaison de la roue publiée à l'épingle
est le test `live` de fin de fichier, à lancer à la release.

Mutations rapportées (2.11.0, tâche 2) : « somme non vérifiée » (comparaison
retirée du script) -> test_fetch[wrong-pin] et test_local_override_still_verified
échouent ; « version de requirements différente de l'épingle » ->
test_requirements_follow_the_pin échoue ; « http admis » -> test_http_refused
échoue ; « roue présente non revérifiée » -> test_existing_wrong_wheel_replaced
échoue ; « redirection non bornée à https » -> test_redirect_to_http_refused
échoue.
"""

import hashlib
import http.server
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "scripts" / "fetch-harvester-reports.sh"
ENV_FILE = ROOT / "scripts" / "embedded-providers.env"
# 2.11.1 : la version épinglée (0.3.0), relue dans le fichier d'épingles
VERSION = next(re.match(r"^HARVESTER_REPORTS_VERSION=(\S+)$", l).group(1)
               for l in ENV_FILE.read_text().splitlines() if l.startswith("HARVESTER_REPORTS_VERSION="))
WHEEL = f"harvester_reports-{VERSION}-py3-none-any.whl"


def pins():
    out = {}
    for line in ENV_FILE.read_text().splitlines():
        m = re.match(r"^(HARVESTER_REPORTS_[A-Z0-9_]+)=(\S*)$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def fake_wheel(path, payload=b"fake"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("harvester_reports/__init__.py", "__version__ = '%s'\n# %s\n" % (VERSION, payload.decode()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args, env=None, cwd=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HARVESTER_REPORTS_", "CURL_"))}
    e.update(env or {})
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=e,
                          cwd=cwd, timeout=60)


class _Counter(http.server.SimpleHTTPRequestHandler):
    hits = []
    redirect = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).hits.append(self.path)
        if type(self).redirect:
            self.send_response(302)
            self.send_header("Location", type(self).redirect[0])
            self.end_headers()
            return None
        return super().do_GET()


@pytest.fixture
def https_release(tmp_path):
    """Serveur HTTPS de banc : <racine>/v0.2.0/<roue>, certificat auto-signé."""
    if not shutil.which("openssl"):
        pytest.skip("openssl missing")
    root = tmp_path / "release"
    (root / f"v{VERSION}").mkdir(parents=True)
    sha = fake_wheel(root / f"v{VERSION}" / WHEEL, b"served")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
                    "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key),
                    "-out", str(cert)], check=True, capture_output=True)
    hits, redirect = [], []
    handler = type("H", (_Counter,), {"hits": hits, "redirect": redirect})
    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), lambda *a, **k: handler(*a, directory=str(root), **k))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"url": f"https://127.0.0.1:{srv.server_address[1]}", "sha": sha, "ca": str(cert), "hits": hits,
           "root": root, "redirect": redirect}
    srv.shutdown()


@pytest.mark.parametrize("case, pin_ok, code, posted", [
    ("right-pin", True, 0, True),
    ("wrong-pin", False, 1, False),
])
def test_fetch(tmp_path, https_release, case, pin_ok, code, posted):
    dest = tmp_path / "vendor"
    pin = https_release["sha"] if pin_ok else "0" * 64
    r = run([VERSION, pin, str(dest)], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                       "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == code, r.stderr
    assert (dest / WHEEL).is_file() is posted
    assert https_release["hits"] == [f"/v{VERSION}/{WHEEL}"]
    if posted:
        assert hashlib.sha256((dest / WHEEL).read_bytes()).hexdigest() == pin
        assert f"sha256 {pin[:12]}" in r.stdout and "matches the pinned checksum" in r.stdout
        assert https_release["url"] in r.stdout                      # la provenance réelle est dite
    else:
        assert "checksum mismatch" in r.stderr
        assert not list(dest.glob("*")) if dest.exists() else True


def test_already_present_no_download(tmp_path, https_release):
    dest = tmp_path / "vendor"
    dest.mkdir()
    shutil.copy(https_release["root"] / f"v{VERSION}" / WHEEL, dest / WHEEL)
    r = run([VERSION, https_release["sha"], str(dest)], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                                        "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == 0, r.stderr
    assert https_release["hits"] == []
    assert "already present" in r.stdout and "matches the pinned checksum" in r.stdout


def test_existing_wrong_wheel_replaced(tmp_path, https_release):
    dest = tmp_path / "vendor"
    dest.mkdir()
    fake_wheel(dest / WHEEL, b"tampered")
    r = run([VERSION, https_release["sha"], str(dest)], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                                        "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == 0, r.stderr
    assert hashlib.sha256((dest / WHEEL).read_bytes()).hexdigest() == https_release["sha"]
    assert https_release["hits"] == [f"/v{VERSION}/{WHEEL}"]


def test_other_versions_removed(tmp_path, https_release):
    """`audit_reports` prend la dernière roue du répertoire : une ancienne
    version laissée par `make vendor-reports` ne doit pas rester à côté."""
    dest = tmp_path / "vendor"
    dest.mkdir()
    fake_wheel(dest / "harvester_reports-0.1.9-py3-none-any.whl")
    fake_wheel(dest / "harvester_reports-0.9.0-py3-none-any.whl")
    (dest / "PyYAML-6.0.2-cp311-cp311-manylinux_2_17_x86_64.whl").write_bytes(b"x")
    r = run([VERSION, https_release["sha"], str(dest)], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                                        "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in dest.iterdir()) == [
        "PyYAML-6.0.2-cp311-cp311-manylinux_2_17_x86_64.whl", WHEEL]


def test_failed_fetch_keeps_nothing_new(tmp_path, https_release):
    dest = tmp_path / "vendor"
    (https_release["root"] / f"v{VERSION}" / WHEEL).unlink()             # 404
    r = run([VERSION, https_release["sha"], str(dest)], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                                        "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == 1
    assert "download failed" in r.stderr
    assert not (dest / WHEEL).exists()


def test_redirect_to_http_refused(tmp_path, https_release):
    """Une redirection vers http est refusée même quand la roue y a la bonne somme."""
    plain = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), lambda *a, **k: _Counter(*a, directory=str(https_release["root"]), **k))
    threading.Thread(target=plain.serve_forever, daemon=True).start()
    https_release["redirect"].append(f"http://127.0.0.1:{plain.server_address[1]}/v{VERSION}/{WHEEL}")
    r = run([VERSION, https_release["sha"], str(tmp_path / "v")], {"HARVESTER_REPORTS_BASE_URL": https_release["url"],
                                                                  "CURL_CA_BUNDLE": https_release["ca"]})
    assert r.returncode == 1
    assert "download failed" in r.stderr
    assert not (tmp_path / "v" / WHEEL).exists()
    plain.shutdown()


def test_untrusted_certificate_is_a_failure(tmp_path, https_release):
    r = run([VERSION, https_release["sha"], str(tmp_path / "v")], {"HARVESTER_REPORTS_BASE_URL": https_release["url"]})
    assert r.returncode == 1
    assert not (tmp_path / "v" / WHEEL).exists()


@pytest.mark.parametrize("base", ["http://127.0.0.1:9/x", "ftp://127.0.0.1/x", "file:///tmp", "127.0.0.1/x"])
def test_http_refused(tmp_path, base):
    r = run([VERSION, "a" * 64, str(tmp_path / "v")], {"HARVESTER_REPORTS_BASE_URL": base})
    assert r.returncode == 1
    assert "https" in r.stderr
    assert not (tmp_path / "v").exists()


def test_local_override_still_verified(tmp_path):
    src = tmp_path / "dist" / WHEEL
    src.parent.mkdir()
    sha = fake_wheel(src)
    dest = tmp_path / "vendor"
    ok = run([VERSION, sha, str(dest)], {"HARVESTER_REPORTS_WHEEL": str(src)})
    assert ok.returncode == 0, ok.stderr
    assert (dest / WHEEL).read_bytes() == src.read_bytes()
    assert "local file" in ok.stdout and str(src) in ok.stdout and f"sha256 {sha[:12]}" in ok.stdout
    bad_dest = tmp_path / "vendor2"
    bad = run([VERSION, "f" * 64, str(bad_dest)], {"HARVESTER_REPORTS_WHEEL": str(src)})
    assert bad.returncode == 1
    assert "checksum mismatch" in bad.stderr
    assert not (bad_dest / WHEEL).exists()


@pytest.mark.parametrize("version, sha, extra, why", [
    ("0.2", "a" * 64, {}, "invalid version"),
    ("0.2.0;id", "a" * 64, {}, "invalid version"),
    (VERSION, "a" * 63, {}, "pinned sha256"),
    (VERSION, "A" * 64, {}, "pinned sha256"),
    (VERSION, "", {}, "pinned sha256"),
    (VERSION, "a" * 64, {"HARVESTER_REPORTS_WHEEL": "/nonexistent/x.whl"}, "not found"),
])
def test_unverifiable_is_a_hard_failure(tmp_path, version, sha, extra, why):
    r = run([version, sha, str(tmp_path / "v")], extra)
    assert r.returncode == 1
    assert why in r.stderr
    assert not (tmp_path / "v").exists()


def test_usage():
    r = run(["0.2.0"])
    assert r.returncode == 1 and "usage" in r.stderr


# --- épingle, fichiers de dépendances, image, paquet, installation -----------

def test_pin_is_well_formed():
    p = pins()
    assert re.fullmatch(r"\d+\.\d+\.\d+", p.get("HARVESTER_REPORTS_VERSION", ""))
    assert re.fullmatch(r"[0-9a-f]{64}", p.get("HARVESTER_REPORTS_SHA256", ""))


def test_requirements_follow_the_pin():
    """La ligne vit dans requirements-embedded.txt, jamais dans
    requirements.txt : `pip download -r requirements.txt` (package.sh) et
    `pip install -r requirements.txt` (développement) iraient la chercher sur
    PyPI, où elle n'est pas."""
    p = pins()
    emb = [l.strip() for l in (ROOT / "web" / "requirements-embedded.txt").read_text().splitlines()
           if l.strip() and not l.lstrip().startswith("#")]
    assert emb == [f"harvester-reports=={p['HARVESTER_REPORTS_VERSION']} "
                   f"--hash=sha256:{p['HARVESTER_REPORTS_SHA256']}"]
    for f in ("requirements.txt", "requirements-lock.txt"):
        assert "harvester-reports" not in (ROOT / "web" / f).read_text().lower()
    # sa seule dépendance (PyYAML >= 5.4) est déjà épinglée par la console
    m = re.search(r"^PyYAML==(\d+)\.(\d+)", (ROOT / "web" / "requirements.txt").read_text(), re.M)
    assert m and (int(m.group(1)), int(m.group(2))) >= (5, 4)


def test_containerfile_installs_offline():
    src = (ROOT / "container" / "Containerfile").read_text()
    i = src.index("-r /opt/harvester-ops/web/requirements-embedded.txt")
    block = src[src.rindex("pip install", 0, i):i + 120]
    assert "--no-index" in block and "--find-links=/opt/harvester-ops/web/vendor" in block
    assert "--require-hashes" in block and "--no-deps" in block
    assert "import harvester_reports" in block                 # l'image échoue sans la bibliothèque


def test_package_fetches_and_reports():
    src = (ROOT / "package.sh").read_text()
    wheels = src[src.index("# 1. Wheels"):src.index("# 2. Build container image")]
    assert "source scripts/embedded-providers.env" in wheels
    assert 'scripts/fetch-harvester-reports.sh "$HARVESTER_REPORTS_VERSION" "$HARVESTER_REPORTS_SHA256" web/vendor' in wheels
    assert "exit 1" in wheels
    # la provenance et la somme vérifiées viennent de la sortie du script, pas d'un texte figé
    assert "$hr_out" in wheels


def test_install_copies_the_wheel():
    src = (ROOT / "install.sh").read_text()
    assert '"$SCRIPT_DIR"/web/vendor/harvester_reports-*.whl' in src
    assert 'install -m 0644 "$rep" "$INSTALL_DIR/web/vendor/"' in src


def test_makefile_and_contributing():
    mk = (ROOT / "Makefile").read_text()
    assert re.search(r"^vendor-reports:", mk, re.M)
    body = mk[mk.index("\nvendor-reports:"):].split("\n\n", 1)[0]
    assert "scripts/fetch-harvester-reports.sh" in body and "embedded-providers.env" in body
    assert "web/vendor" in body
    assert "make vendor-reports" in (ROOT / "CONTRIBUTING.md").read_text()


def test_script_is_executable_and_strict():
    assert os.access(SCRIPT, os.X_OK)
    src = SCRIPT.read_text()
    assert "set -euo pipefail" in src
    assert "--proto =https" in src                                 # pas de redirection vers http


@pytest.mark.live
def test_published_asset_matches_the_pin(tmp_path):
    """À lancer à la release (`--live`, réseau vers GitHub) : la roue publiée
    avec la release v<version> a la somme épinglée."""
    p = pins()
    r = run([p["HARVESTER_REPORTS_VERSION"], p["HARVESTER_REPORTS_SHA256"], str(tmp_path / "v")])
    assert r.returncode == 0, r.stderr
    assert "github.com/jniedergang/harvester-reports/releases/download" in r.stdout
