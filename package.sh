#!/usr/bin/env bash
# harvester-ops — packager
# Builds an airgap-ready tarball: harvester-ops-<version>.tar.gz
#
# Steps:
#   1. Build the container image (FROM registry.suse.com/bci/python:3.11)
#   2. Save the image as OCI tar (images/harvester-ops-ui.tar)
#   3. Pre-download Python wheels into web/vendor/ for offline install
#   4. Build the tarball
#   5. Generate SHA-256 checksum

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Garde de livraison (téléchargement d'images KVM) : la route KVM et la CLI
# passent par la garde partagée anti-SSRF (bin/lib/url_fetch_guard.py, 1.99.0)
# et par elle seule. Le repli d'avant la fusion (REPLI-AVANT-1.99) ne doit pas
# revenir, ni une copie de la garde dans web/ (l'ancien emplacement) : refuser
# de construire si l'un ou l'autre réapparaît.
if grep -qs 'REPLI-AVANT-1.99' web/app.py bin/harvester-kvm.py || [[ ! -f bin/lib/url_fetch_guard.py ]] \
        || [[ -e web/url_fetch_guard.py ]]; then
    printf ' ✗  %s\n' "the KVM fetch must use bin/lib/url_fetch_guard.py only (missing guard, stray web/url_fetch_guard.py copy, or REPLI-AVANT-1.99 fallback back in web/app.py or bin/harvester-kvm.py)" >&2
    exit 1
fi


VERSION="$(cat VERSION)"
NAME="harvester-ops-${VERSION}"
DIST_DIR="${SCRIPT_DIR}/dist"
WORK_DIR="${DIST_DIR}/${NAME}"
RUNTIME="${CONTAINER_RUNTIME:-$(command -v podman || command -v docker)}"
SKIP_IMAGE_BUILD="${SKIP_IMAGE_BUILD:-0}"
SKIP_WHEELS="${SKIP_WHEELS:-0}"

C_GREEN=$'\e[32m'; C_BLUE=$'\e[34m'; C_YELLOW=$'\e[33m'; C_RED=$'\e[31m'; C_RESET=$'\e[0m'
info() { printf '%s==>%s %s\n' "$C_BLUE"   "$C_RESET" "$*"; }
ok()   { printf '%s ✓ %s %s\n' "$C_GREEN"  "$C_RESET" "$*"; }
warn() { printf '%s !!%s  %s\n' "$C_YELLOW" "$C_RESET" "$*"; }
err()  { printf '%s ✗ %s %s\n' "$C_RED"    "$C_RESET" "$*" >&2; }

[[ -n "$RUNTIME" ]] || { err "podman or docker required"; exit 1; }

info "Packaging harvester-ops version ${VERSION}"
info "Container runtime: $RUNTIME"

# -----------------------------------------------------------------------------
# 0. Clean & prepare
# -----------------------------------------------------------------------------
rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR"

# -----------------------------------------------------------------------------
# 1. Wheels for offline pip install
# -----------------------------------------------------------------------------
if [[ "$SKIP_WHEELS" == "1" ]]; then
    warn "SKIP_WHEELS=1: not bundling Python wheels (nor harvester-reports, the image has no Reports section)"
else
    info "Downloading Python wheels for offline install (cp311/manylinux)..."
    rm -rf web/vendor
    mkdir -p web/vendor
    # Cross-download for the RUNTIME image (BCI python 3.11), not for the
    # host interpreter: on a rolling host (python 3.13+) a plain
    # `pip download` grabs cp313 wheels for C extensions (PyYAML,
    # MarkupSafe…) that the container's pip then cannot see at all
    # ("from versions: none"). Cross mode requires --only-binary.
    pip download -r web/requirements.txt -d web/vendor \
        --only-binary=:all: --implementation cp --python-version 3.11 \
        --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 \
        >/dev/null
    # 2.11.0 : harvester-reports n'est pas sur PyPI ; sa roue vient de la
    # release GitHub et n'est posée que si elle a la somme épinglée dans
    # scripts/embedded-providers.env (HARVESTER_REPORTS_WHEEL = roue locale,
    # vérifiée de même). Le message dit la provenance et la somme vérifiées.
    # shellcheck disable=SC1091
    source scripts/embedded-providers.env
    if ! hr_out="$(scripts/fetch-harvester-reports.sh "$HARVESTER_REPORTS_VERSION" "$HARVESTER_REPORTS_SHA256" web/vendor)"; then
        err "harvester-reports ${HARVESTER_REPORTS_VERSION} could not be fetched or verified against the pinned checksum"
        exit 1
    fi
    ok "Wheels in web/vendor/ ($(ls web/vendor | wc -l) files)"
    ok "Embedded: $hr_out"
fi

# -----------------------------------------------------------------------------
# 2. Build container image
# -----------------------------------------------------------------------------
if [[ "$SKIP_IMAGE_BUILD" == "1" ]]; then
    warn "SKIP_IMAGE_BUILD=1 — skipping image build"
else
    info "Building container image (FROM registry.suse.com/bci/python:3.11)..."
    # v1.98.1 : --pull=always, never a stale cached base (1.98.0 was built on
    # a six-week-old base that still trusted the compromised emSign CAs).
    "$RUNTIME" build --pull=always -t "harvester-ops:${VERSION}" -t "harvester-ops:latest" \
        -f container/Containerfile .
    ok "Base image: $("$RUNTIME" image inspect --format '{{.Digest}}' registry.suse.com/bci/python:3.11 2>/dev/null || echo '?')"
    ok "Image built: harvester-ops:${VERSION}"

    info "Saving OCI image to images/harvester-ops-ui.tar..."
    # podman save refuse d'ecrire par-dessus une archive existante
    # ("docker-archive doesn't support modifying existing images")
    rm -f "images/harvester-ops-ui.tar"
    mkdir -p images
    "$RUNTIME" save -o "images/harvester-ops-ui.tar" "localhost/harvester-ops:latest"
    ok "Image saved ($(du -h images/harvester-ops-ui.tar | awk '{print $1}'))"
fi

# -----------------------------------------------------------------------------
# 3. Assemble tarball content
# -----------------------------------------------------------------------------
info "Assembling deliverable..."
cp -r bin web container config docs "$WORK_DIR/"
cp README.md README.fr.md VERSION install.sh uninstall.sh package.sh "$WORK_DIR/"
[[ -f LICENSE ]] && cp LICENSE "$WORK_DIR/"
[[ -f CHANGELOG.md ]] && cp CHANGELOG.md "$WORK_DIR/"

if [[ -d images ]]; then
    mkdir -p "$WORK_DIR/images"
    cp -v images/*.tar "$WORK_DIR/images/" 2>/dev/null || true
fi

# v1.51.0 : les fournisseurs du moment, embarqués pour un livrable prêt à
# l'emploi (voir scripts/embedded-providers.env et install_bundles).
if [[ "${SKIP_EMBEDDED:-0}" == "1" ]]; then
    warn "SKIP_EMBEDDED=1 — no embedded Cluster API bundle nor Terraform provider"
else
    # shellcheck disable=SC1091
    source scripts/embedded-providers.env
    bundle="${CAPI_BUNDLE:-}"
    if [[ -z "$bundle" && -f dist/active.json ]]; then
        bundle="dist/$(python3 -c 'import json; print(json.load(open("dist/active.json"))["filename"])')"
    fi
    [[ -n "$bundle" && -f "$bundle" && -f "$bundle.sha256" ]] || {
        err "no Cluster API bundle to embed (build one, or CAPI_BUNDLE=<file>, or SKIP_EMBEDDED=1)"; exit 1; }
    (cd "$(dirname "$bundle")" && sha256sum -c "$(basename "$bundle").sha256" >/dev/null) || {
        err "Cluster API bundle $bundle: checksum mismatch"; exit 1; }
    mkdir -p "$WORK_DIR/bundles/capi"
    cp "$bundle" "$bundle.sha256" "$WORK_DIR/bundles/capi/"
    providers="$(tar -xzOf "$bundle" --wildcards '*/turtles.json' 2>/dev/null \
        | python3 -c 'import json,sys; print(", ".join(p["name"]+" "+p["version"] for p in json.load(sys.stdin)["providers"]))' 2>/dev/null || echo "?")"
    ok "Cluster API bundle embedded: $(basename "$bundle") ($providers)"
    # 2.9.0 : l'archive est comparée à la somme épinglée dans
    # scripts/embedded-providers.env (TF_PROVIDER_SHA256), quel que soit
    # l'endroit d'où elle vient (GitHub, miroir HARVESTER_PROVIDER_BASE_URL) ;
    # l'exception de développement n'est jamais héritée par un livrable
    if [[ "${HARVESTER_PROVIDER_ALLOW_UNVERIFIED:-0}" == "1" && "${DEV_BUILD:-0}" != "1" ]]; then
        err "HARVESTER_PROVIDER_ALLOW_UNVERIFIED=1 is set: refused for a deliverable (DEV_BUILD=1 for a development build)"
        exit 1
    fi
    [[ "$TF_PROVIDER_SHA256" =~ ^[0-9a-f]{64}$ ]] || {
        err "TF_PROVIDER_SHA256 missing or malformed in scripts/embedded-providers.env"; exit 1; }
    tfp_log="$(mktemp "${DIST_DIR}/.tf-provider.XXXXXX")"
    if ! python3 bin/harvester-provider-install.py "$TF_PROVIDER_VERSION" --arch amd64 \
        --sha256 "$TF_PROVIDER_SHA256" \
        --dest "$WORK_DIR/bundles/terraform-provider" \
        --source-label "embedded in harvester-ops ${VERSION}" >/dev/null 2>"$tfp_log" \
        || [[ ! -x "$WORK_DIR/bundles/terraform-provider/bin/terraform-provider-harvester" ]]; then
        err "Terraform provider ${TF_PROVIDER_VERSION} could not be fetched or verified:"
        grep '|error|' "$tfp_log" | cut -d'|' -f4- >&2 || true
        rm -f "$tfp_log"
        exit 1
    fi
    rm -f "$tfp_log"
    tfp_meta="$WORK_DIR/bundles/terraform-provider/provider.json"
    tfp_sha="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$tfp_meta")"
    if [[ "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("verified") is True)' "$tfp_meta")" == "True" ]]; then
        ok "Terraform provider embedded: v${TF_PROVIDER_VERSION} (sha256 ${tfp_sha:0:12}... matches the checksum pinned in scripts/embedded-providers.env)"
    else
        err "Terraform provider ${TF_PROVIDER_VERSION}: not verified against the pinned checksum"
        exit 1
    fi
    # 2.3.0 : le provider libvirt des déclarations KVM, vérifié par la
    # signature GPG de la release (clé épinglée) puis par sa somme
    scripts/fetch-libvirt-provider.sh "$TF_LIBVIRT_PROVIDER_VERSION" "$TF_LIBVIRT_PROVIDER_FPR" \
        config/terraform-provider-keys/dmacvicar-libvirt.asc \
        "$WORK_DIR/bundles/terraform-provider-libvirt" "embedded in harvester-ops ${VERSION}" >/dev/null || {
        err "libvirt Terraform provider ${TF_LIBVIRT_PROVIDER_VERSION} could not be fetched or verified"; exit 1; }
    ok "libvirt Terraform provider embedded: v${TF_LIBVIRT_PROVIDER_VERSION} (signature and checksum verified)"
    # 2.6.0 : les images du registre d'amorçage (scripts/registry-bundle.json),
    # épinglées par empreinte : pack contrôle chaque manifeste et chaque couche
    # contre l'empreinte de la description, puis l'archive pour ctr, les noms
    # épinglés et leurs sommes (vérifiées par install.sh)
    rb_work="$(mktemp -d "${DIST_DIR}/.registry-bundle.XXXXXX")"
    if ! python3 bin/harvester-artefacts.py pack scripts/registry-bundle.json --out "$rb_work" >/dev/null \
            || ! python3 -c 'import sys; sys.path.insert(0, "bin/lib"); import node_images as n; n.bundle_from_package(sys.argv[1], sys.argv[2])' \
                "$rb_work"/harvester-ops-registry-*.tar.gz "$WORK_DIR/bundles/registry"; then
        rm -rf "$rb_work"
        err "the bootstrap registry images could not be fetched or verified"; exit 1
    fi
    rm -rf "$rb_work"
    ok "Bootstrap registry images embedded ($(python3 -c 'import json,sys; print(", ".join(json.load(open(sys.argv[1]))["images"].values()))' "$WORK_DIR/bundles/registry/registry-images.json"))"
fi
# 2.9.0 : rien d'OpenBao dans le paquet principal. Le paquet OpenBao du mode
# B1 (image de la SUSE Application Collection, sous abonnement) est construit
# par le CLIENT avec son compte de service ou son registre miroir :
#   harvester-secrets bundle --registry dp.apps.rancher.io --user <compte> \
#       --password-stdin -o <répertoire>
# puis posé dans bundles/openbao/ avant install.sh, ou téléversé depuis la
# console. L'éditeur ne redistribue pas l'image (point 251).
# web/ above already carries web/vendor (wheels). A second
# `cp -r web/vendor "$WORK_DIR/web/vendor"` used to nest a duplicate
# vendor/vendor/ (~35 MB of dead weight) because the target existed.
# Host-side build artefacts have no place in the deliverable:
find "$WORK_DIR" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$WORK_DIR" -type f -name '*.pyc' -delete

ok "Working tree assembled at $WORK_DIR"

# -----------------------------------------------------------------------------
# 4. Tarball + checksum
# -----------------------------------------------------------------------------
info "Creating tarball..."
tar -C "$DIST_DIR" -czf "${DIST_DIR}/${NAME}.tar.gz" "${NAME}"
SHA="$(sha256sum "${DIST_DIR}/${NAME}.tar.gz" | awk '{print $1}')"
echo "$SHA  ${NAME}.tar.gz" > "${DIST_DIR}/${NAME}.tar.gz.sha256"
SIZE=$(du -h "${DIST_DIR}/${NAME}.tar.gz" | awk '{print $1}')

# v1.82.0 : signature (la console ne s'installe une mise à jour que signée par
# une clé de config/update-signers) et release.json, lu par la mise à jour en
# ligne. HARVESTER_OPS_SIGNING_KEY = clé privée OpenSSH (jamais dans le dépôt).
SIGNED=0
rm -f "${DIST_DIR}/${NAME}.tar.gz.sig"
if [[ -n "${HARVESTER_OPS_SIGNING_KEY:-}" ]]; then
    ssh-keygen -q -Y sign -f "$HARVESTER_OPS_SIGNING_KEY" -n harvester-ops-release \
        "${DIST_DIR}/${NAME}.tar.gz" || { err "signing failed"; exit 1; }
    ssh-keygen -q -Y verify -f config/update-signers -I release@harvester-ops \
        -n harvester-ops-release -s "${DIST_DIR}/${NAME}.tar.gz.sig" \
        < "${DIST_DIR}/${NAME}.tar.gz" >/dev/null || { err "the signing key is not in config/update-signers"; exit 1; }
    SIGNED=1
    ok "Signed: ${NAME}.tar.gz.sig"
else
    warn "HARVESTER_OPS_SIGNING_KEY not set: unsigned, the web UI update will refuse it"
fi
python3 - "$VERSION" "${DIST_DIR}/${NAME}.tar.gz" "$SIGNED" > "${DIST_DIR}/release.json" <<'PY'
import json, sys
sys.path.insert(0, "bin/lib")
import self_update as su
print(json.dumps(su.release_manifest(sys.argv[1], sys.argv[2],
                                     open("CHANGELOG.md").read(), sys.argv[3] == "1"), indent=2))
PY
ok "release.json written"

# -----------------------------------------------------------------------------
# 5. Summary
# -----------------------------------------------------------------------------
cat <<EOF

${C_GREEN}╔════════════════════════════════════════════════════════════╗
║                ✓ Packaging complete                        ║
╚════════════════════════════════════════════════════════════╝${C_RESET}

  Tarball:  ${DIST_DIR}/${NAME}.tar.gz   (${SIZE})
  SHA-256:  ${SHA}
  Manifest: ${DIST_DIR}/${NAME}.tar.gz.sha256
  Release:  ${DIST_DIR}/release.json$( [[ $SIGNED == 1 ]] && echo ", ${NAME}.tar.gz.sig")

Transfer to the client host, then:

  sha256sum -c ${NAME}.tar.gz.sha256
  tar xzf ${NAME}.tar.gz
  cd ${NAME}
  sudo ./install.sh

EOF
