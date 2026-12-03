#!/usr/bin/env bash
# harvester-ops — interactive installer
# Supports:
#   - CLI scripts (always)
#   - Web UI (optional, via podman/docker)
#   - systemd unit (optional, requires Web UI)
#   - Self-signed TLS cert generation
#   - HTTP Basic auth setup (htpasswd)

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="/usr/local/bin"
CONF_DIR="/etc/harvester-ops"
LOG_DIR="/var/log/harvester-ops"
STATE_DIR="/var/lib/harvester-ops"
INSTALL_DIR="/opt/harvester-ops"
# Test hook: only the main unit follows it (the update agent units always go
# to /etc/systemd/system).
SYSTEMD_DIR="${HARVESTER_OPS_UNIT_DIR:-/etc/systemd/system}"
# Test hook of the secret store agent units (2.9.0); /etc/systemd/system otherwise.
SECRETS_UNIT_DIR="${HARVESTER_OPS_SECRETS_UNIT_DIR:-/etc/systemd/system}"
CONTAINER_RUNTIME=""

C_GREEN=$'\e[32m'; C_YELLOW=$'\e[33m'; C_RED=$'\e[31m'; C_BLUE=$'\e[34m'; C_BOLD=$'\e[1m'; C_RESET=$'\e[0m'

info()  { printf '%s[INFO]%s %s\n' "$C_BLUE"   "$C_RESET" "$*"; }
ok()    { printf '%s[ OK ]%s %s\n' "$C_GREEN"  "$C_RESET" "$*"; }
warn()  { printf '%s[WARN]%s %s\n' "$C_YELLOW" "$C_RESET" "$*"; }
err()   { printf '%s[ERR ]%s %s\n' "$C_RED"    "$C_RESET" "$*" >&2; }

require_root() {
    [[ $EUID -eq 0 ]] || { err "Run as root (sudo $0)"; exit 1; }
}

prompt() {
    local question="$1" default="$2" reply
    if [[ -t 0 ]]; then
        read -r -p "$question [$default]: " reply </dev/tty
    else
        reply=""
    fi
    echo "${reply:-$default}"
}

prompt_yesno() {
    local question="$1" default="${2:-Y}" reply
    while true; do
        if [[ -t 0 ]]; then
            read -r -p "$question [$default]: " reply </dev/tty
        else
            reply=""
        fi
        reply="${reply:-$default}"
        case "$reply" in
            [yY]|[yY][eE][sS]) return 0 ;;
            [nN]|[nN][oO]) return 1 ;;
            *) echo "Please answer y or n" ;;
        esac
    done
}

detect_container_runtime() {
    local python
    python="$(detect_update_python)" || return 2
    "$python" "$SCRIPT_DIR/bin/lib/container_runtime.py" --unit-dir "$SYSTEMD_DIR"
}

render_container_service() {
    local python
    python="$(detect_update_python)" || return 2
    "$python" "$SCRIPT_DIR/bin/lib/container_runtime.py" --unit-dir "$SYSTEMD_DIR" \
        --runtime "$CONTAINER_RUNTIME" --template "$SCRIPT_DIR/config/systemd/harvester-ops.service"
}

# 2.8.3 : $STATE_DIR appartient au compte de la console, que son conteneur
# monte en lecture-écriture : un lien qu'il y pose ferait écrire root, ou lui
# donnerait, un fichier quelconque de l'hôte (`printf >`, `install -d -o` et
# `chown` suivent les liens). Root n'y écrit, n'y crée et n'y donne donc rien
# qu'au travers de bin/lib/safe_fs.py (descripteurs, O_NOFOLLOW, rename).
# Il tourne avec tout python3 (bibliothèque standard, 3.6 compris) : les
# fournisseurs embarqués s'installent aussi sans l'agent, qui exige 3.9.
_safe_fs() {
    local python
    python="$(detect_update_python 2>/dev/null)" || python="$(command -v python3)" || return 2
    "$python" "$SCRIPT_DIR/bin/lib/safe_fs.py" "$@"
}

# Render into a temporary file of the same directory, then rename: systemd
# never reads a half-written unit, and the mode does not depend on the umask.
write_container_service() {
    local tmp
    install -d -m 0755 "$SYSTEMD_DIR"
    tmp="$(mktemp "$SYSTEMD_DIR/.harvester-ops.service.XXXXXX")" || return 2
    if ! render_container_service > "$tmp"; then
        rm -f -- "$tmp"
        return 2
    fi
    chmod 0644 "$tmp"
    mv -fT -- "$tmp" "$SYSTEMD_DIR/harvester-ops.service"
}

check_deps() {
    local missing=()
    for cmd in bash ssh yq python3 openssl; do
        if ! command -v "$cmd" >/dev/null 2>&1; then
            missing+=("$cmd")
        fi
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        err "Missing dependencies: ${missing[*]}"
        info "On SLES: zypper install -y bash openssh-clients yq python3 openssl"
        info "On RHEL/Ubuntu: see docs/en/install.md"
        exit 2
    fi

    detect_update_python >/dev/null || return 2

    if ! command -v kubectl >/dev/null 2>&1; then
        warn "kubectl not found: the host tools (harvester-status, -shutdown, -startup...) need it"
        info "The installer offers the kubectl of the console image once it is loaded (or: sudo ./install.sh --install-kubectl)"
    fi
}

# 2.11.2 (point 364) : l'image de la console porte un kubectl (version et
# somme épinglées dans container/Containerfile). Sur demande seulement, il
# est copié dans $PREFIX pour les outils de l'hôte : fichier temporaire du
# même répertoire, comparé à la somme KUBECTL_SHA256 du Containerfile du
# paquet et vérifié par `kubectl version --client`, puis renommé.
# Rend 2 sur un échec : les appelants de l'installation et de la mise à jour
# le disent par un avertissement et continuent (kubectl est facultatif).
#   offer_packaged_kubectl [ask|force]
#   ask   : question, non par défaut (installation, sans effet sans terminal)
#   force : sans question (sudo ./install.sh --install-kubectl)
PACKAGED_IMAGE="localhost/harvester-ops:latest"
offer_packaged_kubectl() {
    local mode="${1:-ask}" dest="${HOPS_KUBECTL_DEST:-$PREFIX/kubectl}" runtime tmp want got
    if command -v kubectl >/dev/null 2>&1; then
        [[ "$mode" == force ]] && info "kubectl already installed: $(command -v kubectl)"
        return 0
    fi
    if [[ -e "$dest" ]]; then
        warn "$dest already exists: left as it is"
        return 0
    fi
    runtime="${CONTAINER_RUNTIME:-}"
    if [[ -z "$runtime" ]]; then
        runtime="$(detect_container_runtime 2>/dev/null)" || runtime=""
    fi
    if [[ -z "$runtime" ]] || ! "$runtime" image inspect "$PACKAGED_IMAGE" >/dev/null 2>&1; then
        warn "kubectl not found and no console image ($PACKAGED_IMAGE) to take it from: install kubectl for the host tools"
        return 0
    fi
    if [[ "$mode" != force ]] && ! prompt_yesno "kubectl is missing on this host. Install the kubectl of the console image into $dest?" "N"; then
        info "Host tools need kubectl: install it, or run sudo ./install.sh --install-kubectl later"
        return 0
    fi
    want="$(sed -n 's/^ARG KUBECTL_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$SCRIPT_DIR/container/Containerfile" 2>/dev/null | head -n1)" || want=""
    if [[ -z "$want" ]]; then
        err "No KUBECTL_SHA256 in $SCRIPT_DIR/container/Containerfile: kubectl not copied"
        return 2
    fi
    tmp="$(mktemp "$(dirname -- "$dest")/.kubectl.XXXXXX")" || return 2
    if ! "$runtime" run --rm --network none --entrypoint cat "$PACKAGED_IMAGE" /usr/local/bin/kubectl > "$tmp"; then
        rm -f -- "$tmp"
        err "Could not copy kubectl out of $PACKAGED_IMAGE"
        return 2
    fi
    got="$(sha256sum -- "$tmp" 2>/dev/null)" || got=""
    got="${got%% *}"
    if [[ "$got" != "$want" ]]; then
        rm -f -- "$tmp"
        err "kubectl of $PACKAGED_IMAGE does not match KUBECTL_SHA256 of container/Containerfile: not installed"
        return 2
    fi
    if ! chmod 0755 "$tmp" || ! "$tmp" version --client >/dev/null 2>&1 || ! mv -fT -- "$tmp" "$dest"; then
        rm -f -- "$tmp"
        err "Could not install the kubectl of $PACKAGED_IMAGE into $dest"
        return 2
    fi
    ok "kubectl of the console image installed: $dest"
}

# -----------------------------------------------------------------------------
# Step 1: install bash scripts
# -----------------------------------------------------------------------------
install_scripts() {
    info "Installing CLI scripts to $PREFIX/"
    install -d -m 0755 "$PREFIX"
    install -d -m 0755 "$PREFIX/lib"
    # Every helper in bin/, not a hardcoded list: harvester-iso-remaster.sh
    # had already been left out, which makes the bare-metal install fail
    # with a missing script, and the provider installer would have been the
    # next one forgotten.
    for helper in "$SCRIPT_DIR"/bin/*.sh "$SCRIPT_DIR"/bin/*.py "$SCRIPT_DIR"/bin/caphv-generate; do
        [ -f "$helper" ] || continue
        install -m 0755 "$helper" "$PREFIX/"
    done
    # v1.48.0 : le générateur de clusters (dépôt CAPHV) et sa provenance
    if [ -f "$SCRIPT_DIR/bin/caphv-generate.PROVENANCE" ]; then
        install -m 0644 "$SCRIPT_DIR/bin/caphv-generate.PROVENANCE" "$PREFIX/"
    fi
    # Toute la bibliothèque partagée : common.sh pour les scripts bash, et
    # depuis la v1.45.0 les modules Python communs avec la console.
    for lib in "$SCRIPT_DIR"/bin/lib/*; do
        [ -f "$lib" ] || continue
        install -m 0644 "$lib" "$PREFIX/lib/"
    done
    # 2.11.0 : harvester-audit (bin/lib/audit_reports.py) cherche la roue
    # harvester-reports et le repli 0.1.0 sous $INSTALL_DIR/web/vendor, la
    # racine de la console, comme dans l'image
    for rep in "$SCRIPT_DIR"/web/vendor/harvester_reports-*.whl "$SCRIPT_DIR"/web/vendor/harvester-reports.pyz; do
        [ -f "$rep" ] || continue
        install -d -m 0755 "$INSTALL_DIR/web/vendor"
        install -m 0644 "$rep" "$INSTALL_DIR/web/vendor/"
    done
    ln -sf "$PREFIX/harvester-shutdown.sh" "$PREFIX/harvester-shutdown"
    ln -sf "$PREFIX/harvester-startup.sh"  "$PREFIX/harvester-startup"
    ln -sf "$PREFIX/harvester-status.sh"   "$PREFIX/harvester-status"
    ln -sf "$PREFIX/harvester-vm-transfer.py" "$PREFIX/harvester-vm-transfer"
    ln -sf "$PREFIX/harvester-forklift.py" "$PREFIX/harvester-forklift"
    ln -sf "$PREFIX/harvester-capi.py" "$PREFIX/harvester-capi"
    ln -sf "$PREFIX/harvester-network.py" "$PREFIX/harvester-network"
    ln -sf "$PREFIX/harvester-resources.py" "$PREFIX/harvester-resources"
    ln -sf "$PREFIX/harvester-baremetal.py" "$PREFIX/harvester-baremetal"
    ln -sf "$PREFIX/harvester-containers.py" "$PREFIX/harvester-containers"
    ln -sf "$PREFIX/harvester-kvm.py" "$PREFIX/harvester-kvm"
    ln -sf "$PREFIX/harvester-gpus.py" "$PREFIX/harvester-gpus"
    ln -sf "$PREFIX/harvester-bookings.py" "$PREFIX/harvester-bookings"
    ln -sf "$PREFIX/harvester-replication.py" "$PREFIX/harvester-replication"
    ln -sf "$PREFIX/harvester-folders.py" "$PREFIX/harvester-folders"
    ln -sf "$PREFIX/harvester-plans.py" "$PREFIX/harvester-plans"
    ln -sf "$PREFIX/harvester-artefacts.py" "$PREFIX/harvester-artefacts"
    ln -sf "$PREFIX/harvester-registry.py" "$PREFIX/harvester-registry"
    ln -sf "$PREFIX/harvester-secrets.py" "$PREFIX/harvester-secrets"
    ln -sf "$PREFIX/harvester-audit.py" "$PREFIX/harvester-audit"
    ok "Scripts installed: harvester-{shutdown,startup,status,vm-transfer,forklift,capi,network,resources,baremetal,containers,kvm,gpus,bookings,replication,folders,plans,artefacts,registry,secrets,audit}"
}

# -----------------------------------------------------------------------------
# Step 2: service account and config directories
# -----------------------------------------------------------------------------
# The web UI container runs as this system account, never as root. It reads
# /etc/harvester-ops through the account's group and owns its state and logs.
setup_service_account() {
    if ! getent group harvester-ops >/dev/null; then
        groupadd --system harvester-ops
    fi
    if ! id -u harvester-ops >/dev/null 2>&1; then
        useradd --system --gid harvester-ops --home-dir /var/lib/harvester-ops \
            --no-create-home --shell "$(command -v nologin || echo /sbin/nologin)" \
            --comment "harvester-ops web UI" harvester-ops
        ok "System account harvester-ops created"
    else
        info "System account harvester-ops already present"
    fi
}

# 2.11.1 : root relance les outils sous ce compte (bin/lib/root_drop.py). Un
# processus qui lui survivrait (tâche cron ou at, services utilisateur
# maintenus par linger) n'a pas de raison d'être : on les ferme là où ces
# mécanismes existent. Un fichier deny n'est complété que s'il existe déjà :
# le créer ouvrirait cron ou at à tous les autres comptes sur les systèmes
# où, sans fichier, seul root y a droit.
harden_service_account() {
    local f etc="${HOPS_HARDEN_ETC:-/etc}" linger="${HOPS_HARDEN_LINGER:-/var/lib/systemd/linger}"
    for f in "$etc/cron.deny" "$etc/at.deny"; do
        if [[ -f "$f" ]] && ! grep -qx 'harvester-ops' "$f"; then
            [[ -s "$f" && -n "$(tail -c1 "$f")" ]] && printf '\n' >> "$f"
            printf 'harvester-ops\n' >> "$f"
            ok "harvester-ops added to $f"
        fi
    done
    for f in "$etc/cron.allow" "$etc/at.allow"; do
        if [[ -f "$f" ]] && grep -qx 'harvester-ops' "$f"; then
            warn "$f lists harvester-ops: remove it, the console account needs no scheduled jobs"
        fi
    done
    if command -v loginctl >/dev/null 2>&1 && [[ -e "$linger/harvester-ops" ]]; then
        if loginctl disable-linger harvester-ops; then
            ok "Lingering disabled for harvester-ops"
        else
            warn "Could not disable lingering for harvester-ops (loginctl disable-linger harvester-ops)"
        fi
    fi
    return 0
}

prepare_config() {
    info "Preparing config directories under $CONF_DIR/"
    install -d -m 0750 "$CONF_DIR"
    install -d -m 0750 "$CONF_DIR/kubeconfigs"
    install -d -m 0750 "$CONF_DIR/ssh"
    install -d -m 0750 "$CONF_DIR/tls"
    # State (action history, notes, cluster watcher snapshot) and logs
    # belong to the service account: the container writes them.
    install -d -m 0750 -o harvester-ops -g harvester-ops "$LOG_DIR" "$STATE_DIR"

    if [[ ! -f "$CONF_DIR/config.yaml" ]]; then
        install -m 0644 "$SCRIPT_DIR/config/config.yaml.example" "$CONF_DIR/config.yaml"
        ok "Default config copied to $CONF_DIR/config.yaml — edit it before first use"
    else
        info "Existing config at $CONF_DIR/config.yaml — left untouched"
    fi
    # Rôles de la console. Sans ce fichier, tout compte authentifié peut
    # tout faire : c'est ce que faisait la console avant la 1.30.0.
    if [[ ! -f "$CONF_DIR/roles.yaml" ]]; then
        cat > "$CONF_DIR/roles.yaml" <<'ROLES'
# Rôles de la console harvester-ops.
#   viewer   : lecture seule
#   operator : gestes mutatifs courants (VMs, Terraform, snapshots...)
#   admin    : tout, dont arrêt/démarrage de cluster, déclarations de
#              cluster, bare-metal, magasin d'ISO et provider Terraform
#
# Un compte absent de la liste reçoit `default_role`. Ce fichier n'a d'effet
# que si une authentification est en place (htpasswd) : sans identité, il
# n'y a personne à qui attribuer un rôle.
#
# Ces rôles sont appliqués par la CONSOLE. Seuls, ils ne changent rien pour le
# cluster : le kubeconfig employé est administrateur et court-circuite la RBAC.
# Pour que les règles du cluster s'appliquent vraiment, associer chaque compte
# à une identité de cluster et activer la délégation :
#
#   identity:
#     delegate: true        # éteint par défaut
#     deny_unmapped: true   # un compte sans correspondance est refusé
#   users:
#     alice: operator                   # forme courte, toujours valide
#     bob:
#       role: admin
#       cluster_user: user-2fhwx        # identifiant Harvester, pas le login
#       cluster_groups: [harvester-admins]
#
# Les identifiants se lisent dans Réglages > Comptes du cluster.
default_role: viewer
users: {}
ROLES
        chmod 0640 "$CONF_DIR/roles.yaml"
        ok "roles.yaml created (everyone is a viewer until listed)"
    fi
}

# -----------------------------------------------------------------------------
# Step 3: web UI (container image)
# -----------------------------------------------------------------------------
install_web_ui() {
    local runtime
    if [[ -z "$CONTAINER_RUNTIME" ]]; then
        CONTAINER_RUNTIME="$(detect_container_runtime)" || return 2
    fi
    runtime="$CONTAINER_RUNTIME"
    info "Container runtime: $runtime"

    local image_tar="$SCRIPT_DIR/images/harvester-ops-ui.tar"
    if [[ -f "$image_tar" ]]; then
        info "Loading container image from $image_tar"
        "$runtime" load -i "$image_tar"
        ok "Image loaded"
    else
        warn "No bundled image found at $image_tar"
        info "You can build it later with: cd $SCRIPT_DIR && $runtime build -t harvester-ops:latest -f container/Containerfile ."
    fi
}

# v1.57.0 : le compte créé par l'installeur administre la console. Avant,
# roles.yaml naissait avec `users: {}` et `default_role: viewer` : ce seul
# compte n'était qu'un lecteur, incapable de rien changer. Un choix déjà écrit
# pour ce compte n'est jamais remplacé.
grant_admin_role() {
    local user="$1" f="$CONF_DIR/roles.yaml"
    [[ -f "$f" ]] || return 0
    python3 - "$f" "$user" <<'PY'
import re, sys
path, user = sys.argv[1], sys.argv[2]
text = open(path).read()
if re.search(r"^[ \t]+%s[ \t]*:" % re.escape(user), text, re.M):
    sys.exit(0)
line = "users:\n  %s: admin" % user
if re.search(r"^users:[ \t]*\{[ \t]*\}[ \t]*$", text, re.M):
    text = re.sub(r"^users:[ \t]*\{[ \t]*\}[ \t]*$", line, text, count=1, flags=re.M)
elif re.search(r"^users:[ \t]*$", text, re.M):
    text = re.sub(r"^users:[ \t]*$", line, text, count=1, flags=re.M)
else:
    text = text.rstrip("\n") + "\n" + line + "\n"
open(path, "w").write(text)
PY
    ok "'$user' administers the console (roles.yaml)"
}

setup_basic_auth() {
    info "Setting up HTTP Basic auth"
    if [[ -f "$CONF_DIR/htpasswd" ]]; then
        if ! prompt_yesno "$CONF_DIR/htpasswd already exists. Overwrite?" "N"; then
            info "Keeping existing htpasswd"
            return
        fi
    fi

    local user
    user="$(prompt "Web UI username" "admin")"

    if ! command -v htpasswd >/dev/null 2>&1; then
        info "htpasswd not found — using Python bcrypt instead"
        local pw1 pw2
        while true; do
            read -r -s -p "Password: " pw1 </dev/tty; echo
            read -r -s -p "Confirm:  " pw2 </dev/tty; echo
            [[ "$pw1" == "$pw2" ]] && break
            warn "Passwords do not match — try again"
        done
        python3 - "$user" "$pw1" "$CONF_DIR/htpasswd" <<'PY'
import sys
try:
    from passlib.apache import HtpasswdFile
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "passlib", "bcrypt"])
    from passlib.apache import HtpasswdFile
user, pw, path = sys.argv[1], sys.argv[2], sys.argv[3]
ht = HtpasswdFile(path, new=True, default_scheme="bcrypt")
ht.set_password(user, pw)
ht.save()
PY
    else
        htpasswd -B -c "$CONF_DIR/htpasswd" "$user"
    fi
    chmod 0640 "$CONF_DIR/htpasswd"
    ok "Sign-in configured for user '$user'"
    grant_admin_role "$user"
}

setup_tls() {
    if [[ -f "$CONF_DIR/tls/cert.pem" && -f "$CONF_DIR/tls/key.pem" ]]; then
        if ! prompt_yesno "TLS certs already present. Replace them?" "N"; then
            info "Keeping existing TLS certs"
            return
        fi
    fi

    cat <<EOF

${C_BOLD}TLS certificate options:${C_RESET}
  1) Provide your own certificate (cert.pem + key.pem)
  2) Generate a self-signed certificate (default)

EOF

    if prompt_yesno "Do you want to provide your own TLS certificate?" "N"; then
        # Custom cert path
        local cert_src key_src
        while true; do
            cert_src="$(prompt "Path to your TLS certificate (PEM)" "")"
            if [[ -n "$cert_src" && -f "$cert_src" ]]; then
                if openssl x509 -in "$cert_src" -noout -text >/dev/null 2>&1; then
                    break
                else
                    err "File is not a valid X.509 PEM certificate, try again"
                fi
            else
                err "File not found: $cert_src"
            fi
        done
        while true; do
            key_src="$(prompt "Path to your TLS private key (PEM)" "")"
            if [[ -n "$key_src" && -f "$key_src" ]]; then
                if openssl rsa  -in "$key_src" -noout -check 2>/dev/null \
                || openssl ec   -in "$key_src" -noout -check 2>/dev/null \
                || openssl pkey -in "$key_src" -noout 2>/dev/null; then
                    break
                else
                    err "File is not a valid PEM private key, try again"
                fi
            else
                err "File not found: $key_src"
            fi
        done
        # Optional chain (CA bundle)
        local chain_src
        chain_src="$(prompt "Path to CA chain bundle (optional, blank to skip)" "")"

        install -m 0644 "$cert_src" "$CONF_DIR/tls/cert.pem"
        install -m 0600 "$key_src"  "$CONF_DIR/tls/key.pem"
        if [[ -n "$chain_src" && -f "$chain_src" ]]; then
            install -m 0644 "$chain_src" "$CONF_DIR/tls/chain.pem"
            # Append chain to cert.pem for servers that need fullchain
            cat "$chain_src" >> "$CONF_DIR/tls/cert.pem"
            ok "User TLS certificate installed (with CA chain appended)"
        else
            ok "User TLS certificate installed"
        fi

        # Show cert info
        local cn_info exp_info
        cn_info=$(openssl x509 -in "$CONF_DIR/tls/cert.pem" -noout -subject 2>/dev/null | sed 's/subject= *//')
        exp_info=$(openssl x509 -in "$CONF_DIR/tls/cert.pem" -noout -enddate 2>/dev/null | sed 's/notAfter=//')
        info "Certificate subject: $cn_info"
        info "Certificate expires: $exp_info"
        return
    fi

    info "Generating self-signed TLS certificate"
    local cn
    cn="$(prompt "Common Name (CN) for the certificate" "$(hostname -f 2>/dev/null || hostname)")"
    openssl req -x509 -nodes -newkey rsa:4096 -days 3650 \
        -keyout "$CONF_DIR/tls/key.pem" -out "$CONF_DIR/tls/cert.pem" \
        -subj "/CN=$cn" \
        -addext "subjectAltName=DNS:$cn,DNS:localhost,IP:127.0.0.1" 2>/dev/null
    chmod 0600 "$CONF_DIR/tls/key.pem"
    ok "Self-signed TLS cert generated for CN=$cn (10-year validity)"
}

# -----------------------------------------------------------------------------
# Step 4: systemd unit
# -----------------------------------------------------------------------------
# -----------------------------------------------------------------------------
# Open the UI port in the host firewall (permanent, survives reboot).
#
# Two reasons this is its own step rather than buried in install_systemd():
#   1. UI can be installed without systemd (manual `python3 app.py`).
#      The firewall still needs the port either way.
#   2. We learned the hard way (v1.4.19) that opening with
#      `firewall-cmd --add-port=X` WITHOUT --permanent is a footgun:
#      the runtime rule vanishes at the next `--reload` / reboot.
#      This helper always commits permanently AND reloads.
#
# Detects firewalld (RHEL/Fedora/SUSE family) and ufw (Debian/Ubuntu).
# If neither is found, prints a clear hint and continues — admins
# running iptables-direct or nftables-direct don't want us touching
# their carefully crafted rulesets.
# -----------------------------------------------------------------------------
setup_firewall() {
    local port
    port="$(yq -r '.web.bind_port // 8090' "$CONF_DIR/config.yaml" 2>/dev/null)"
    if [[ -z "$port" || "$port" == "null" ]]; then
        warn "Could not read web.bind_port from $CONF_DIR/config.yaml — skipping firewall"
        return 0
    fi

    if command -v firewall-cmd >/dev/null 2>&1 && \
       systemctl is-active --quiet firewalld 2>/dev/null; then
        info "firewalld detected — opening port ${port}/tcp permanently"
        if firewall-cmd --list-ports 2>/dev/null | tr ' ' '\n' | grep -qx "${port}/tcp"; then
            ok "Port ${port}/tcp already open in firewalld runtime"
        fi
        # --permanent writes to /etc/firewalld/zones/<active>.xml so the
        # rule survives reboot AND any later --reload (the runtime-only
        # gotcha that bit us in v1.4.19). --reload then reapplies the
        # whole permanent set into the live ruleset.
        firewall-cmd --permanent --add-port="${port}/tcp" >/dev/null
        firewall-cmd --reload >/dev/null
        ok "firewalld: ${port}/tcp open (permanent)"
        return 0
    fi

    if command -v ufw >/dev/null 2>&1 && \
       ufw status 2>/dev/null | grep -qi "Status: active"; then
        info "ufw detected — opening ${port}/tcp"
        ufw allow "${port}/tcp" >/dev/null
        ok "ufw: ${port}/tcp open"
        return 0
    fi

    warn "No managed firewall detected (firewalld/ufw)."
    info "If you run iptables / nftables directly, open ${port}/tcp manually."
    info "  iptables: iptables -A INPUT -p tcp --dport ${port} -j ACCEPT"
    info "  nftables: nft add rule inet filter input tcp dport ${port} accept"
    return 0
}

install_systemd() {
    write_container_service || return 2
    systemctl daemon-reload
    ok "systemd unit installed (not yet enabled)"
    if prompt_yesno "Enable and start harvester-ops now?" "Y"; then
        systemctl enable --now harvester-ops
        sleep 2
        if systemctl is-active --quiet harvester-ops; then
            ok "Service started"
            local port
            port=$(yq -r '.web.bind_port // 8090' "$CONF_DIR/config.yaml")
            echo
            printf '%s═══════════════════════════════════════════════%s\n' "$C_GREEN" "$C_RESET"
            printf '   ✓ harvester-ops UI is live\n'
            printf '   → https://%s:%s\n' "$(hostname -f 2>/dev/null || hostname)" "$port"
            printf '%s═══════════════════════════════════════════════%s\n' "$C_GREEN" "$C_RESET"
            echo
        else
            warn "Service did not start cleanly — check: journalctl -u harvester-ops"
        fi
    fi
}

# Everything under $CONF_DIR readable by the service account's group, and by
# no other account: htpasswd, TLS key, kubeconfigs and SSH keys are written
# root-only above. The systemd unit reapplies this at each start, so files
# copied later by hand are covered too. SSH accepts a key owned by root and
# readable by the group.
secure_config() {
    chgrp -R harvester-ops "$CONF_DIR"
    chmod -R g+rX,g-w,o-rwx "$CONF_DIR"
    ok "$CONF_DIR readable by the harvester-ops group only"
}

# The host default can still be Python 3.6 on RHEL 8, even when a newer
# interpreter is installed. Pin a supported interpreter in the updater unit;
# do not change the system-wide python3 alternative.
detect_update_python() {
    local candidate resolved
    for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do
        resolved="$(command -v "$candidate" 2>/dev/null)" || continue
        [[ "$resolved" == /* && -x "$resolved" ]] || continue
        if "$resolved" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$resolved"
            return 0
        fi
    done
    err "The update agent requires Python >= 3.9 on the host; install python3.9 or newer."
    return 2
}

render_update_service() {
    local python="$1"
    # Escape sed replacement characters in the resolved executable path.
    python="${python//\\/\\\\}"
    python="${python//&/\\&}"
    python="${python//|/\\|}"
    sed "s|^ExecStart=/usr/bin/python3 |ExecStart=$python |" \
        "$SCRIPT_DIR/config/systemd/harvester-ops-update.service"
}

# v1.82.0 : l'agent de mise à jour. La console, non root, ne peut ni charger
# une image ni se redémarrer : elle dépose une demande que cet agent, root,
# traite après avoir vérifié la signature de l'archive avec les clés de
# confiance livrées ici (ou celles de $CONF_DIR/update-signers, qui prévalent).
install_update_agent() {
    local update_python
    update_python="$(detect_update_python)" || return 2
    install -d -m 0755 "$INSTALL_DIR" /etc/systemd/system
    if [[ -f "$SCRIPT_DIR/config/update-signers" ]]; then
        install -m 0644 "$SCRIPT_DIR/config/update-signers" "$INSTALL_DIR/update-signers"
    fi
    install -d -m 0750 "$STATE_DIR"
    _safe_fs --owner harvester-ops mkdir "$STATE_DIR" updates 0750
    _safe_fs --owner harvester-ops mkdir "$STATE_DIR" updates/staged 0750
    local u
    for u in harvester-ops-update.service harvester-ops-update.path; do
        install -m 0644 "$SCRIPT_DIR/config/systemd/$u" "/etc/systemd/system/$u"
    done
    render_update_service "$update_python" > /etc/systemd/system/harvester-ops-update.service
    # la console sait ainsi qu'un agent l'attend (elle ne voit pas l'hôte)
    printf '{"installed": "%s", "ts": %s}\n' "$(cat "$SCRIPT_DIR/VERSION")" "$(date +%s)" \
        | _safe_fs --owner harvester-ops write "$STATE_DIR" updates/agent.json 0644
    systemctl daemon-reload 2>/dev/null || true
    systemctl enable --now harvester-ops-update.path >/dev/null 2>&1 \
        && ok "Update agent installed (updates from the web UI)" \
        || warn "could not enable harvester-ops-update.path (updates from the web UI unavailable)"
}

# 2.9.0 : un service à interpréteur Python figé (même rendu que l'agent des
# mises à jour).
render_python_unit() {
    local python="$1" unit="$2"
    python="${python//\\/\\\\}"
    python="${python//&/\\&}"
    python="${python//|/\\|}"
    sed "s|^ExecStart=/usr/bin/python3 |ExecStart=$python |" "$unit"
}

# 2.9.0 : l'agent des secrets (OpenBao). La console, non root, ne peut ni
# écrire /etc/harvester-ops/openbao ni poser un conteneur : elle dépose une
# demande que cet agent, root, traite (liste fermée d'opérations). La
# minuterie quotidienne fait tourner le secret_id de la console à 30 jours.
# L'unité du mode B1 est gardée dans $INSTALL_DIR/openbao (l'agent la pose à
# l'installation de B1) ; déjà posée, elle est mise à jour, jamais relancée.
install_secrets_agent() {
    local python u
    python="$(detect_update_python)" || return 2
    install -d -m 0755 "$INSTALL_DIR" "$INSTALL_DIR/openbao" "$SECRETS_UNIT_DIR"
    install -m 0644 "$SCRIPT_DIR/config/systemd/harvester-ops-openbao.service" "$INSTALL_DIR/openbao/"
    install -m 0644 "$SCRIPT_DIR/config/openbao/openbao.hcl.tpl" "$INSTALL_DIR/openbao/"
    # clé publique de l'Application Collection : l'agent vérifie avec elle la
    # signature cosign d'un paquet B1 à la pose (jamais une clé de l'état)
    install -m 0644 "$SCRIPT_DIR/config/openbao/application-collection-cosign.pub" "$INSTALL_DIR/openbao/"
    # sous $STATE_DIR (au compte de la console) : seulement par _safe_fs (2.8.3)
    install -d -m 0750 "$STATE_DIR"
    _safe_fs --owner harvester-ops mkdir "$STATE_DIR" secrets-agent 0750
    _safe_fs --owner harvester-ops mkdir "$STATE_DIR" secrets-agent/staged 0750
    for u in harvester-secrets-agent.path harvester-secrets-rotate.timer; do
        install -m 0644 "$SCRIPT_DIR/config/systemd/$u" "$SECRETS_UNIT_DIR/$u"
    done
    render_python_unit "$python" "$SCRIPT_DIR/config/systemd/harvester-secrets-agent.service" \
        > "$SECRETS_UNIT_DIR/harvester-secrets-agent.service"
    chmod 0644 "$SECRETS_UNIT_DIR/harvester-secrets-agent.service"
    if [[ -f "$SECRETS_UNIT_DIR/harvester-ops-openbao.service" ]]; then
        install -m 0644 "$SCRIPT_DIR/config/systemd/harvester-ops-openbao.service" "$SECRETS_UNIT_DIR/"
    fi
    printf '{"installed": "%s", "ts": %s}\n' "$(cat "$SCRIPT_DIR/VERSION")" "$(date +%s)" \
        | _safe_fs --owner harvester-ops write "$STATE_DIR" secrets-agent/agent.json 0644
    # B1 déjà posé : les politiques hops-* de cette console sont remises au
    # texte de la version installée (décision 276) par une demande b1-policies,
    # traitée par l'agent dès que son unité de chemin est active. Une demande
    # de la console déjà en attente n'est jamais remplacée.
    if [[ -f "${OPENBAO_ETC:-/etc/harvester-ops-openbao}/agent.json" ]]; then
        # créée seulement si aucune demande n'attend, en une fois (O_EXCL,
        # mise en place sans remplacement) ; les répertoires recréés vont au
        # compte de la console, la demande reste à root
        local rc=0
        printf '{"op": "b1-policies", "requested_by": "install.sh %s"}\n' "$(cat "$SCRIPT_DIR/VERSION")" \
            | _safe_fs --owner harvester-ops create "$STATE_DIR" secrets-agent/request.json 0600 || rc=$?
        if [[ $rc -eq 0 ]]; then
            info "OpenBao B1 policies of this console queued for refresh (Settings > Secrets shows the result)"
        elif [[ $rc -eq 4 ]]; then
            warn "OpenBao B1 policies not refreshed: a request is already waiting for the agent (reinstall later)"
        else
            warn "OpenBao B1 policies not refreshed (request not written)"
        fi
    fi
    systemctl daemon-reload 2>/dev/null || true
    systemctl enable --now harvester-secrets-agent.path harvester-secrets-rotate.timer >/dev/null 2>&1 \
        && ok "Secret store agent installed (OpenBao from the web UI)" \
        || warn "could not enable the secret store agent (OpenBao from the web UI unavailable; use sudo harvester-secrets)"
}

# v1.82.0 : mise à jour lancée par l'agent (ou à la main) : scripts, image,
# fournisseurs embarqués, unités. Ne touche jamais à la configuration, aux
# comptes, aux certificats ni au pare-feu. Seule question (2.11.2) : poser le
# kubectl de l'image s'il manque, sans effet sans terminal (cas de l'agent) ;
# un échec de cette copie n'arrête pas la mise à jour.
upgrade() {
    require_root
    detect_update_python >/dev/null || return 2
    # Resolve before scripts/image/unit writes; preserve the existing image store.
    CONTAINER_RUNTIME="$(detect_container_runtime)" || return 2
    info "Upgrading harvester-ops to $(cat "$SCRIPT_DIR/VERSION")"
    install_scripts
    setup_service_account
    harden_service_account
    install_bundles
    install_web_ui
    offer_packaged_kubectl ask || warn "kubectl not installed (optional)"
    if [[ -f "$SYSTEMD_DIR/harvester-ops.service" ]]; then
        write_container_service || return 2
    fi
    install_update_agent
    install_secrets_agent
    install_uninstaller
    ok "Upgrade to $(cat "$SCRIPT_DIR/VERSION") installed (restart harvester-ops to run it)"
}

# -----------------------------------------------------------------------------
# Step 5: uninstall helper
# -----------------------------------------------------------------------------
install_uninstaller() {
    install -d -m 0755 "$INSTALL_DIR"
    install -m 0755 "$SCRIPT_DIR/uninstall.sh" "$INSTALL_DIR/"
    cp -r "$SCRIPT_DIR/docs" "$INSTALL_DIR/" 2>/dev/null || true
    cp "$SCRIPT_DIR/README.md" "$SCRIPT_DIR/VERSION" "$INSTALL_DIR/" 2>/dev/null || true
}

# -----------------------------------------------------------------------------
# Main flow
# -----------------------------------------------------------------------------
# v1.51.0 : les fournisseurs embarqués dans le livrable (le paquet Cluster API
# et le provider Terraform du moment) sont posés dans l'état persistant du
# service, prêts à l'emploi. Un choix de l'exploitant n'est jamais écrasé :
# un autre paquet actif reste actif, un provider installé depuis la console
# reste en place ; seul un provider venu d'un livrable précédent est remplacé.
install_bundles() {
    local src="$SCRIPT_DIR/bundles"
    [[ -d "$src" ]] || return 0
    # 2.8.3 : sous $STATE_DIR (au compte de la console), tout passe par
    # _safe_fs, qui ne suit aucun lien et donne ce qu'il crée au compte de
    # service quand celui-ci existe (root sinon).
    local own=(--owner harvester-ops)
    local b name last=""
    if compgen -G "$src/capi/*.tar.gz" >/dev/null; then
        install -d -m 0750 "$STATE_DIR"
        _safe_fs "${own[@]}" mkdir "$STATE_DIR" capi-bundles 0750
        for b in "$src"/capi/*.tar.gz; do
            name="$(basename "$b")"
            if ! (cd "$src/capi" && sha256sum -c "$name.sha256" >/dev/null 2>&1); then
                warn "Cluster API bundle $name: checksum mismatch, not installed"
                continue
            fi
            _safe_fs "${own[@]}" install "$b" "$STATE_DIR" "capi-bundles/$name" 0640 --keep
            _safe_fs "${own[@]}" install "$b.sha256" "$STATE_DIR" "capi-bundles/$name.sha256" 0640 --keep
            last="$name"
        done
        if [[ -n "$last" ]] && ! _safe_fs exists "$STATE_DIR" capi-bundles/active.json; then
            printf '{"filename": "%s"}\n' "$last" \
                | _safe_fs "${own[@]}" write "$STATE_DIR" capi-bundles/active.json 0640
            ok "Cluster API bundle $last installed and active"
        elif [[ -n "$last" ]]; then
            ok "Cluster API bundle $last available (the active bundle is kept)"
        fi
        _safe_fs "${own[@]}" chown-tree "$STATE_DIR" capi-bundles || warn "could not give capi-bundles to harvester-ops"
    fi
    local tf="$src/terraform-provider"
    if [[ -x "$tf/bin/terraform-provider-harvester" ]]; then
        local rel=".local/share/harvester-ops/terraform-provider" meta="" rc=0
        install -d -m 0750 "$STATE_DIR"
        meta="$(_safe_fs read "$STATE_DIR" "$rel/provider.json")" || rc=$?
        if [[ $rc -ne 0 ]] || grep -q '"embedded' <<<"$meta"; then
            _safe_fs "${own[@]}" mkdir "$STATE_DIR" "$rel/bin" 0750
            _safe_fs "${own[@]}" install "$tf/bin/terraform-provider-harvester" \
                "$STATE_DIR" "$rel/bin/terraform-provider-harvester" 0755
            # la fiche garde le chemin où le binaire se trouve vraiment
            python3 - "$tf/provider.json" "$STATE_DIR/$rel/bin/terraform-provider-harvester" <<'PY' \
                | _safe_fs "${own[@]}" write "$STATE_DIR" "$rel/provider.json" 0644
import json, sys
meta = json.load(open(sys.argv[1]))
meta["binary"] = sys.argv[2]
json.dump(meta, sys.stdout, indent=2)
PY
            _safe_fs "${own[@]}" chown-tree "$STATE_DIR" .local || warn "could not give .local to harvester-ops"
            ok "Terraform provider $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version","?"))' "$tf/provider.json") installed"
        else
            ok "Terraform provider: the one installed from the console is kept"
        fi
    fi
    # 2.6.0 : les images du registre d'amorçage, importées sur les nœuds
    # Harvester par `harvester-registry deploy` ; sommes vérifiées
    local rb="$src/registry" f
    if [[ -f "$rb/registry-images.tar" ]]; then
        if (cd "$rb" && sha256sum -c SHA256SUMS >/dev/null 2>&1); then
            install -d -m 0750 "$STATE_DIR"
            _safe_fs "${own[@]}" mkdir "$STATE_DIR" registry-bundle 0750
            for f in registry-images.tar registry-images.json SHA256SUMS; do
                _safe_fs "${own[@]}" install "$rb/$f" "$STATE_DIR" "registry-bundle/$f" 0640
            done
            _safe_fs "${own[@]}" chown-tree "$STATE_DIR" registry-bundle || warn "could not give registry-bundle to harvester-ops"
            ok "Bootstrap registry images installed"
        else
            warn "bootstrap registry images: checksum mismatch, not installed"
        fi
    fi
    # 2.9.0 : le paquet OpenBao du mode B1, construit par le client
    # (harvester-secrets bundle) et posé dans bundles/openbao/ avant
    # l'installation : somme vérifiée, rangé où la console le propose
    # (l'agent le revérifie entièrement avant de le poser)
    if compgen -G "$src/openbao/harvester-ops-openbao-*.tar.gz" >/dev/null; then
        install -d -m 0750 "$STATE_DIR"
        _safe_fs "${own[@]}" mkdir "$STATE_DIR" secrets-agent/staged 0750
        for b in "$src"/openbao/harvester-ops-openbao-*.tar.gz; do
            name="$(basename "$b")"
            if ! (cd "$src/openbao" && sha256sum -c "$name.sha256" >/dev/null 2>&1); then
                warn "OpenBao bundle $name: checksum mismatch, not installed"
                continue
            fi
            _safe_fs "${own[@]}" install "$b" "$STATE_DIR" "secrets-agent/staged/$name" 0640
            _safe_fs "${own[@]}" install "$b.sha256" "$STATE_DIR" "secrets-agent/staged/$name.sha256" 0640
            ok "OpenBao bundle $name available (Settings > Secrets, or sudo harvester-secrets enable --mode b1)"
        done
        _safe_fs "${own[@]}" chown-tree "$STATE_DIR" secrets-agent || warn "could not give secrets-agent to harvester-ops"
    fi
    # 2.3.0 : le provider libvirt des déclarations KVM, vérifié au build
    # (signature GPG + somme) ; celui du livrable remplace toujours le précédent
    local lv="$src/terraform-provider-libvirt"
    if [[ -x "$lv/bin/terraform-provider-libvirt" ]]; then
        local lrel=".local/share/harvester-ops/terraform-provider-libvirt"
        install -d -m 0750 "$STATE_DIR"
        _safe_fs "${own[@]}" mkdir "$STATE_DIR" "$lrel/bin" 0750
        _safe_fs "${own[@]}" install "$lv/bin/terraform-provider-libvirt" \
            "$STATE_DIR" "$lrel/bin/terraform-provider-libvirt" 0755
        _safe_fs "${own[@]}" install "$lv/provider.json" "$STATE_DIR" "$lrel/provider.json" 0644
        _safe_fs "${own[@]}" chown-tree "$STATE_DIR" .local || warn "could not give .local to harvester-ops"
        ok "libvirt Terraform provider $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version","?"))' "$lv/provider.json") installed"
    fi
}

main() {
    if [[ "${1:-}" == "--upgrade" ]]; then
        upgrade
        return
    fi
    if [[ "${1:-}" == "--install-kubectl" ]]; then
        require_root
        offer_packaged_kubectl force
        return
    fi
    require_root

    cat <<EOF

${C_BOLD}╔════════════════════════════════════════════════════════════╗
║              harvester-ops installer — v$(cat "$SCRIPT_DIR/VERSION")              ║
╚════════════════════════════════════════════════════════════╝${C_RESET}

EOF

    info "Checking dependencies..."
    check_deps

    install_scripts
    setup_service_account
    harden_service_account
    install_bundles
    prepare_config

    if prompt_yesno "Install the Web UI (recommended)?" "Y"; then
        install_web_ui
        offer_packaged_kubectl ask || warn "kubectl not installed (optional)"
        setup_basic_auth
        setup_tls
        secure_config
        # Open the UI port in the host firewall BEFORE starting the
        # service — otherwise admins testing the URL right after install
        # see "connection refused" and think the install failed.
        if prompt_yesno "Open the UI port in the host firewall?" "Y"; then
            setup_firewall
        fi
        if prompt_yesno "Install the systemd service?" "Y"; then
            install_systemd
            install_update_agent
            install_secrets_agent
        fi
    fi

    install_uninstaller

    cat <<EOF

${C_GREEN}${C_BOLD}╔════════════════════════════════════════════════════════════╗
║                 ✓ Installation complete                    ║
╚════════════════════════════════════════════════════════════╝${C_RESET}

Next steps:

  1. Edit ${C_BOLD}$CONF_DIR/config.yaml${C_RESET} to declare your clusters.
  2. Copy kubeconfigs to ${C_BOLD}$CONF_DIR/kubeconfigs/${C_RESET}.
  3. Copy the SSH key used to reach nodes to ${C_BOLD}$CONF_DIR/ssh/${C_RESET}.
     The web UI reads them as the ${C_BOLD}harvester-ops${C_RESET} account: its service makes
     them readable by that account's group at each start, so restart it
     (${C_BOLD}systemctl restart harvester-ops${C_RESET}) after adding one.
  4. Test: ${C_BOLD}sudo $PREFIX/harvester-status --cluster <name>${C_RESET}
  5. Dry-run: ${C_BOLD}sudo $PREFIX/harvester-shutdown --cluster <name> --dry-run --yes${C_RESET}
     (full path: sudo's secure_path may leave out $PREFIX)

Documentation: $INSTALL_DIR/docs/en/ (English) and $INSTALL_DIR/docs/fr/ (Français)

EOF
}

main "$@"
