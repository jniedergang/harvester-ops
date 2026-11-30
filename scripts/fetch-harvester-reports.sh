#!/usr/bin/env bash
# 2.11.0 : la roue harvester-reports (Apache-2.0) embarquée dans le livrable
# pour la section Rapports (point 345). Elle n'est pas sur PyPI.
#
#   fetch-harvester-reports.sh VERSION SHA256 DEST
#
# Pose DEST/harvester_reports-VERSION-py3-none-any.whl après l'avoir VÉRIFIÉE
# contre la somme épinglée (scripts/embedded-providers.env) :
#   - déjà présente avec la bonne somme : rien n'est téléchargé (hors ligne) ;
#   - sinon téléchargée depuis la release GitHub v<VERSION>, en https seul ;
#   - somme différente, adresse non https, somme épinglée absente ou mal
#     formée, outil manquant : code 1, aucune roue posée.
# HARVESTER_REPORTS_BASE_URL remplace l'adresse des releases (miroir https).
# HARVESTER_REPORTS_WHEEL=<fichier> prend une roue locale (développement,
# roue construite dans le dépôt harvester-reports), vérifiée de même.
# Les autres versions de la roue sont retirées de DEST : la console prend la
# dernière qu'elle y trouve.
set -euo pipefail

die() { echo "fetch-harvester-reports: $*" >&2; exit 1; }

[[ $# -eq 3 ]] || die "usage: $0 VERSION SHA256 DEST"
version="$1"; pin="$2"; dest="$3"
base="${HARVESTER_REPORTS_BASE_URL:-https://github.com/jniedergang/harvester-reports/releases/download}"
local_wheel="${HARVESTER_REPORTS_WHEEL:-}"

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "invalid version: $version"
[[ "$pin" =~ ^[0-9a-f]{64}$ ]] || die "the pinned sha256 is missing or malformed: nothing can be verified"
command -v sha256sum >/dev/null || die "sha256sum is required to verify the wheel"
if [[ -n "$local_wheel" ]]; then
    [[ -f "$local_wheel" ]] || die "HARVESTER_REPORTS_WHEEL: file not found: $local_wheel"
else
    [[ "$base" == https://* ]] || die "HARVESTER_REPORTS_BASE_URL must be an https:// address, got: $base"
    command -v curl >/dev/null || die "curl is required to download the wheel"
fi

name="harvester_reports-${version}-py3-none-any.whl"
sum_of() { sha256sum "$1" | awk '{print $1}'; }

prune_others() {
    local f
    for f in "$dest"/harvester_reports-*.whl; do
        [[ -e "$f" && "$(basename "$f")" != "$name" ]] && rm -f -- "$f"
    done
    return 0
}

if [[ -f "$dest/$name" && ! -L "$dest/$name" ]]; then
    if [[ "$(sum_of "$dest/$name")" == "$pin" ]]; then
        prune_others
        echo "harvester-reports ${version}: sha256 ${pin:0:12}... matches the pinned checksum (already present in ${dest})"
        exit 0
    fi
    rm -f -- "$dest/$name"
    echo "fetch-harvester-reports: ${dest}/${name} did not match the pinned checksum: removed" >&2
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
if [[ -n "$local_wheel" ]]; then
    source_label="local file ${local_wheel} (HARVESTER_REPORTS_WHEEL)"
    cp -- "$local_wheel" "$work/$name"
else
    url="${base%/}/v${version}/${name}"
    source_label="$url"
    # --proto =https : aucune redirection vers http ni vers un autre protocole
    curl -fsSL --proto =https --retry 3 -o "$work/$name" "$url" || die "download failed: $url"
fi

actual="$(sum_of "$work/$name")"
[[ "$actual" == "$pin" ]] || die "checksum mismatch for ${name} from ${source_label}: got ${actual}, pinned ${pin}"

mkdir -p "$dest"
rm -f -- "$dest/$name"
install -m 0644 "$work/$name" "$dest/$name"
prune_others
echo "harvester-reports ${version}: sha256 ${actual:0:12}... matches the pinned checksum (from ${source_label})"
