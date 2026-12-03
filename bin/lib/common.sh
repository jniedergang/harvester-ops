#!/usr/bin/env bash
# Common library for harvester-ops scripts
# Provides: logging, colors, confirmation, dry-run, interactive mode, config loading

set -o pipefail

# -----------------------------------------------------------------------------
# Colors (disabled if NO_COLOR set or non-tty)
# -----------------------------------------------------------------------------
if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
    C_RESET=$'\e[0m'
    C_RED=$'\e[31m'
    C_GREEN=$'\e[32m'
    C_YELLOW=$'\e[33m'
    C_BLUE=$'\e[34m'
    C_MAGENTA=$'\e[35m'
    C_CYAN=$'\e[36m'
    C_BOLD=$'\e[1m'
    C_DIM=$'\e[2m'
else
    C_RESET="" C_RED="" C_GREEN="" C_YELLOW="" C_BLUE=""
    C_MAGENTA="" C_CYAN="" C_BOLD="" C_DIM=""
fi

# -----------------------------------------------------------------------------
# Globals (overridable from caller)
# -----------------------------------------------------------------------------
# 2.11.2 (point 370) : l'environnement prime, puis `settings.log_dir` et
# `settings.state_dir` du fichier de configuration (--config), puis ces
# défauts (hops_dirs_from_config, appelé par parse_common_args).
_HOPS_ENV_LOG_DIR="${HARVESTER_OPS_LOG_DIR:-}"
_HOPS_ENV_STATE_DIR="${HARVESTER_OPS_STATE_DIR:-}"
: "${HARVESTER_OPS_LOG_DIR:=/var/log/harvester-ops}"
: "${HARVESTER_OPS_CONFIG:=/etc/harvester-ops/config.yaml}"
: "${DRY_RUN:=0}"
: "${INTERACTIVE:=0}"
: "${ASSUME_YES:=0}"
: "${FORCE:=0}"
: "${VERBOSE:=0}"
: "${CLUSTER_NAME:=}"

# Will be set by load_cluster()
KUBECONFIG_PATH=""
SSH_USER="rancher"
SSH_KEY=""
SSH_PORT="22"
declare -a SSH_OPTS=()        # 2.11.1 : tableau, jamais développé sans guillemets
declare -a CLUSTER_NODES=()    # "hostname|ip|role"

# -----------------------------------------------------------------------------
# 2.11.1 : lancé par root, l'outil se relance sous le compte de la console
# -----------------------------------------------------------------------------
# Les déclarations (<état>/clusters.d, kubeconfigs et clés rangés par la
# console, réglages SSH) sont écrites par le compte `harvester-ops`. Lues par
# root, elles lui feraient exécuter ce que ce compte veut (plugin `exec` d'un
# kubeconfig, option SSH). Même règle que harvester-secrets (2.9.0) :
# bin/lib/root_drop.py relance le script dans un fils passé à ce compte
# (groupes, gid, uid vérifiés), environnement minimal, sans terminal de
# contrôle ; le parent root attend et relaie Ctrl-C. Appelé par chaque
# script juste après `source common.sh`, avant toute lecture.
#   hops_drop_root "$0" "$@"
# Le fils reçoit /dev/null en entrée quand l'outil ne posera pas de question
# (entrée qui n'est pas un terminal, --yes, mode non interactif) ; --config
# relatif est rendu absolu avant la relance. Python lancé en mode isolé
# (-I : ni PYTHON*, ni site utilisateur de root, ni répertoire courant).
#   HOPS_PROMPTS_BY_DEFAULT=1 : le script interroge sans --interactive
_hops_is_root() {
    [[ "${EUID:-}" == "0" ]] || [[ "$(id -u 2>/dev/null)" == "0" ]]
}

# 0 si l'outil relancé peut avoir à lire une réponse au clavier
_hops_may_prompt() {
    [[ -t 0 ]] || return 1
    local a ask="${HOPS_PROMPTS_BY_DEFAULT:-0}"
    for a in "$@"; do
        case "$a" in
            --) break ;;
            --yes|-y) return 1 ;;
            --restore-only) return 1 ;;  # startup : rétablissement seul, sans question
            --interactive|-i) ask=1 ;;
        esac
    done
    [[ "$ask" == "1" ]]
}

hops_drop_root() {
    local script="$1"; shift
    _hops_is_root || return 0
    if ! command -v python3 >/dev/null 2>&1; then
        echo "harvester-ops: python3 is required to run this tool as root (it re-runs as harvester-ops)" >&2
        exit 77
    fi
    script="$(readlink -f -- "$script")" || exit 77
    # l'environnement de root n'est pas transmis : DRY_RUN=1 perdu ferait
    # d'une simulation demandée un vrai arrêt
    if [[ "${DRY_RUN:-0}" != "0" ]]; then
        local a dry=0
        for a in "$@"; do
            case "$a" in --) break ;; --dry-run|-n) dry=1 ;; esac
        done
        if [[ "$dry" != "1" ]]; then
            echo "harvester-ops: DRY_RUN is not passed on to a tool run as root (it re-runs as harvester-ops): use --dry-run" >&2
            exit 2
        fi
    fi
    local -a opts=(--path-opt --config)
    _hops_may_prompt "$@" || opts+=(--stdin-null)
    exec python3 -I "$_HOPS_LIB_DIR/root_drop.py" exec "${opts[@]}" -- "${BASH:-/bin/bash}" "$script" "$@"
}

# -----------------------------------------------------------------------------
# Un seul arrêt ou démarrage à la fois par cluster
# -----------------------------------------------------------------------------
# v1.44.10 : la console refuse déjà d'en lancer un second, mais la ligne de
# commande passe à côté de la console. Le verrou vit à côté des journaux :
# le répertoire est partagé entre l'hôte et le conteneur du service, donc un
# arrêt lancé en CLI et un démarrage lancé depuis la console se voient.
# Une simulation (--dry-run) ne touche à rien et ne prend pas le verrou.
# 2.11.1 : ce répertoire appartient au compte de la console. Root (la ligne
# de commande sur l'hôte) ne l'ouvre plus par son chemin, qui suivrait un
# lien posé là : le verrou est ouvert par _hops_open_file (lien, tube ou lien
# physique remplacés par un fichier neuf), sa note écrite et relue par son
# descripteur.
#   acquire_cluster_lock <action> [if-free]
# `if-free` : cluster occupé -> étape `lock` « skipped » et retour 3, sans
# erreur (la garde de la console réessaiera plus tard) ; sinon sortie 3.
acquire_cluster_lock() {
    local action="${1:-action}" mode="${2:-}"
    [[ "$DRY_RUN" == "1" ]] && return 0
    command -v flock >/dev/null 2>&1 || { log_warn "flock absent : pas de verrou de cluster"; return 0; }
    local name=".lock-${CLUSTER_NAME:-default}"
    local lock="$HARVESTER_OPS_LOG_DIR/$name"
    if ! _hops_open_file lock "$HARVESTER_OPS_LOG_DIR" "$name" || ! exec 9<"$_HOPS_OPEN_PATH"; then
        _hops_close_file
        log_warn "verrou $lock inaccessible"
        return 0
    fi
    if ! flock -n 9; then
        _hops_file_cmd show
        local note="$REPLY"
        _hops_close_file
        exec 9<&-
        if [[ "$mode" == "if-free" ]]; then
            log_info "Un arrêt ou un démarrage tient '$CLUSTER_NAME' ($note) : rien fait, nouvel essai plus tard"
            emit_event "lock" "skipped" "cluster busy: another shutdown or startup holds the lock of $CLUSTER_NAME"
            return 3
        fi
        log_error "Un arrêt ou un démarrage tourne déjà sur '$CLUSTER_NAME' : $note"
        log_error "A shutdown or startup is already running on '$CLUSTER_NAME'."
        emit_event "lock" "error" "another shutdown or startup is running on $CLUSTER_NAME"
        exit 3
    fi
    _hops_file_cmd note "$action pid $$ since $(date '+%F %T')"
    _hops_close_file
    return 0
}

# 2.11.1 : un fichier du répertoire des journaux (au compte de la console)
# ouvert sans suivre de lien. Bash ne sait pas le faire : bin/lib/cli_files.py
# ouvre le fichier par safe_fs et le garde ouvert ; le shell le rouvre par
# /proc/<pid>/fd/<n>, qui désigne le fichier déjà ouvert sans relire aucun
# nom du répertoire. Pose _HOPS_OPEN_PATH (ce chemin) et _HOPS_OPEN_NAME
# (nom du journal créé) ; rend 1 en cas d'échec. Fermer par _hops_close_file.
#   _hops_open_file lock <répertoire> <nom>
#   _hops_open_file log <répertoire> <epoch> <suffixe>
_HOPS_OPEN_PID="" _HOPS_OPEN_IN="" _HOPS_OPEN_OUT=""
_hops_open_file() {
    _HOPS_OPEN_PATH="" _HOPS_OPEN_NAME=""
    command -v python3 >/dev/null 2>&1 || return 1
    coproc _HOPS_OPENER { exec python3 "$_HOPS_LIB_DIR/cli_files.py" "$@" 2>/dev/null; }
    _HOPS_OPEN_PID="$_HOPS_OPENER_PID"
    exec {_HOPS_OPEN_OUT}<&"${_HOPS_OPENER[0]}" {_HOPS_OPEN_IN}>&"${_HOPS_OPENER[1]}"
    exec {_HOPS_OPENER[0]}<&- {_HOPS_OPENER[1]}>&-
    local pid="" fdn="" name=""
    read -r -t 30 pid fdn name <&"$_HOPS_OPEN_OUT" || true
    [[ "$pid" =~ ^[0-9]+$ && "$fdn" =~ ^[0-9]+$ ]] || return 1
    _HOPS_OPEN_PATH="/proc/$pid/fd/$fdn"
    _HOPS_OPEN_NAME="$name"
    return 0
}

# Commande à l'aide ouverte (`note TEXTE`, `show`) ; réponse dans REPLY.
_hops_file_cmd() {
    REPLY=""
    [[ -n "$_HOPS_OPEN_IN" ]] || return 1
    printf '%s\n' "$*" >&"$_HOPS_OPEN_IN" 2>/dev/null || return 1
    read -r -t 10 REPLY <&"$_HOPS_OPEN_OUT" || true
    return 0
}

_hops_close_file() {
    [[ -n "$_HOPS_OPEN_IN" ]] && exec {_HOPS_OPEN_IN}>&-
    [[ -n "$_HOPS_OPEN_OUT" ]] && exec {_HOPS_OPEN_OUT}<&-
    [[ -n "$_HOPS_OPEN_PID" ]] && { wait "$_HOPS_OPEN_PID" 2>/dev/null || true; }
    _HOPS_OPEN_PID="" _HOPS_OPEN_IN="" _HOPS_OPEN_OUT="" _HOPS_OPEN_PATH=""
    return 0
}

# -----------------------------------------------------------------------------
# Logging
# -----------------------------------------------------------------------------
_log_file=""
_log_fd=""

# 2.11.1 : le journal est un fichier neuf (jamais un nom déjà pris, lien
# compris), ouvert une fois par _hops_open_file puis écrit par son
# descripteur : un lien posé plus tard à sa place n'est jamais suivi. Créé
# par root, il reste à root et se lit par le groupe du répertoire (0640).
init_logging() {
    local action="${1:-action}"
    mkdir -p "$HARVESTER_OPS_LOG_DIR" 2>/dev/null || HARVESTER_OPS_LOG_DIR="${TMPDIR:-/tmp}/harvester-ops"
    mkdir -p "$HARVESTER_OPS_LOG_DIR"
    _log_file="" _log_fd=""
    local fd=""
    if _hops_open_file log "$HARVESTER_OPS_LOG_DIR" "$(date +%s)" "-${CLUSTER_NAME:-default}-${action}.log" \
            && [[ -n "$_HOPS_OPEN_NAME" ]] && exec {fd}>>"$_HOPS_OPEN_PATH"; then
        _log_fd="$fd"
        _log_file="$HARVESTER_OPS_LOG_DIR/$_HOPS_OPEN_NAME"
    fi
    _hops_close_file
    if [[ -z "$_log_fd" ]]; then
        log_warn "Journal non créé dans $HARVESTER_OPS_LOG_DIR : sortie d'erreur seulement / log file not created"
        return 0
    fi

    # En-tête du journal. Depuis qu'il y a plusieurs clusters déclarés, un
    # extrait de log sorti de son fichier ne disait plus sur quoi il
    # portait : le nom du cluster n'était que dans le nom du fichier. Ce
    # bloc, plus le préfixe posé par _log sur chaque ligne, rend chaque
    # journal auto-suffisant — y compris recopié dans un ticket.
    local version="${HARVESTER_OPS_VERSION:-}"
    if [[ -z "$version" && -f "${SCRIPT_DIR:-}/../VERSION" ]]; then
        version="$(<"${SCRIPT_DIR}/../VERSION")"
    fi
    {
        printf '# harvester-ops%s | action=%s | cluster=%s\n' \
               "${version:+ v$version}" "$action" "${CLUSTER_NAME:-<none>}"
        # `date -Is` est une extension GNU : sur BSD/macOS elle échoue et
        # l'horodatage sortait vide. Le format explicite marche partout.
        printf '# started=%s | host=%s | user=%s%s\n' \
               "$(date +%Y-%m-%dT%H:%M:%S%z)" "$(hostname)" "${USER:-$(id -un)}" \
               "${HARVESTER_OPS_INVOKED_BY:+ (run as root by $HARVESTER_OPS_INVOKED_BY)}"
        # Basename seulement : identifie le kubeconfig utilisé sans étaler
        # l'arborescence de la machine dans un fichier destiné au support.
        printf '# kubeconfig=%s | config=%s\n' \
               "$(basename "${KUBECONFIG_PATH:-<none>}")" "$HARVESTER_OPS_CONFIG"
    } >&"$_log_fd"

    log_info "Log file: $_log_file"
}

_log() {
    local level="$1"; shift
    local color="$1"; shift
    local msg="$*"
    local ts tag=""
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    # Le cluster sur chaque ligne : une ligne extraite d'un journal doit
    # dire d'elle-même sur quel cluster elle est survenue. Il est évalué à
    # chaque appel, donc les lignes émises avant le chargement du cluster
    # (analyse des arguments) n'en portent simplement pas.
    [[ -n "$CLUSTER_NAME" ]] && tag="[$CLUSTER_NAME] "
    printf '%s%s [%s]%s %s%s\n' "$color" "$ts" "$level" "$C_RESET" "$tag" "$msg" >&2
    if [[ -n "$_log_fd" ]]; then
        printf '%s [%s] %s%s\n' "$ts" "$level" "$tag" "$msg" >&"$_log_fd"
    fi
    return 0
}

log_info()    { _log "INFO " "$C_BLUE"    "$@"; }
log_ok()      { _log "OK   " "$C_GREEN"   "$@"; }
log_warn()    { _log "WARN " "$C_YELLOW"  "$@"; }
log_error()   { _log "ERROR" "$C_RED"     "$@"; }
log_step()    { _log "STEP " "$C_MAGENTA$C_BOLD" "$@"; }
log_debug()   { if [[ "$VERBOSE" == "1" ]]; then _log "DEBUG" "$C_DIM" "$@"; fi; return 0; }

# Structured event emitter (for the web UI to parse over SSE)
# Format: STEP_EVENT|<step_id>|<status>|<message>
emit_event() {
    local step_id="$1" status="$2" msg="${3:-}"
    printf 'STEP_EVENT|%s|%s|%s\n' "$step_id" "$status" "$msg" >&2
    if [[ -n "$_log_fd" ]]; then
        printf 'STEP_EVENT|%s|%s|%s\n' "$step_id" "$status" "$msg" >&"$_log_fd"
    fi
    return 0
}

# -----------------------------------------------------------------------------
# Confirmation / interactive prompts
# -----------------------------------------------------------------------------
confirm() {
    local prompt="${1:-Continuer ?}"
    if [[ "$ASSUME_YES" == "1" ]]; then
        log_debug "Auto-confirm: $prompt"
        return 0
    fi
    if [[ "$INTERACTIVE" != "1" && "$ASSUME_YES" != "1" ]]; then
        log_error "Action critique sans --yes ni --interactive : abandon."
        log_error "Critical action without --yes or --interactive: aborting."
        return 1
    fi
    local reply
    while true; do
        printf '%s%s [y/N]:%s ' "$C_YELLOW$C_BOLD" "$prompt" "$C_RESET" >&2
        _hops_read_tty reply || return 1
        case "$reply" in
            [yY]|[yY][eE][sS]) return 0 ;;
            ""|[nN]|[nN][oO]) return 1 ;;
            *) echo "Réponse invalide / Invalid answer" >&2 ;;
        esac
    done
}

# 2.11.1 : relancé sous le compte de la console par root, le script n'a plus
# de terminal de contrôle (/dev/tty) ; il lit alors sa propre entrée si
# c'est un terminal.
_hops_read_tty() {
    { read -r "$1" </dev/tty; } 2>/dev/null && return 0
    [[ -t 0 ]] && read -r "$1"
}

# Pause in interactive mode between steps
interactive_pause() {
    [[ "$INTERACTIVE" != "1" ]] && return 0
    local msg="${1:-Appuyez sur Entrée pour continuer / Press Enter to continue}"
    printf '%s>>> %s%s\n' "$C_CYAN" "$msg" "$C_RESET" >&2
    _hops_read_tty _ || true
}

# -----------------------------------------------------------------------------
# Dry-run wrapper
# -----------------------------------------------------------------------------
run() {
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '%s[DRY-RUN]%s %s\n' "$C_DIM" "$C_RESET" "$*" >&2
        return 0
    fi
    log_debug "exec: $*"
    "$@"
}

run_pipe() {
    # For commands with pipes/redirections that need to be eval'd
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '%s[DRY-RUN]%s %s\n' "$C_DIM" "$C_RESET" "$*" >&2
        return 0
    fi
    log_debug "exec: $*"
    eval "$@"
}

# -----------------------------------------------------------------------------
# Config loading (minimal YAML parser for the subset we need)
# -----------------------------------------------------------------------------
require_yq() {
    if ! command -v yq >/dev/null 2>&1; then
        log_error "yq non trouvé / not found. Installer yq (mikefarah/yq v4+)."
        exit 2
    fi
}

# 2.11.2 (point 364) : sans kubectl, les outils de l'hôte ne lisaient rien et
# le disaient mal (status : « Longhorn non installé », code 0 ; shutdown :
# « API injoignable »). install.sh ne pose pas de kubectl sur l'hôte ; l'image
# de la console en porte un, vérifié par sa somme à la construction.
require_kubectl() {
    if ! command -v kubectl >/dev/null 2>&1; then
        log_error "kubectl introuvable dans PATH / kubectl not found in PATH (${PATH})."
        log_error "The host tools need it. Install kubectl, or copy the one of the console image:"
        log_error "  sudo ./install.sh --install-kubectl   (from the extracted harvester-ops archive)"
        log_error "  or: podman run --rm --network none --entrypoint cat localhost/harvester-ops:latest /usr/local/bin/kubectl > kubectl && sudo install -m 0755 kubectl /usr/local/bin/kubectl"
        exit 2
    fi
}

# -----------------------------------------------------------------------------
# Identité présentée au cluster (v1.32.0)
#
# Sans cela, tout passe par le kubeconfig partagé du toolkit, qui est
# administrateur : le cluster ne voit qu'une identité et sa RBAC ne s'applique
# à rien. kubectl sait porter une usurpation DANS le kubeconfig (`as`,
# `as-groups`), donc on repointe KUBECONFIG_PATH vers une copie qui la porte.
# Un seul endroit à toucher : tous les appels kubectl des scripts suivent,
# wrapper `kc` comme appels directs.
#
#   HARVESTER_OPS_AS=alice HARVESTER_OPS_AS_GROUPS=ops,lecture ./bin/...
#
# La copie vit dans un répertoire privé (0700) et le fichier en 0600 : il
# contient les identifiants du cluster.
# -----------------------------------------------------------------------------
IDENTITY_WORKDIR=""
# 2.9.0 : copies de travail des secrets du magasin (tmpfs), effacées à la sortie
_HOPS_SECRET_FILES=()
_HOPS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cleanup_cluster_identity() {
    [[ -n "$IDENTITY_WORKDIR" && -d "$IDENTITY_WORKDIR" ]] && rm -rf "$IDENTITY_WORKDIR"
    IDENTITY_WORKDIR=""
    local f
    for f in "${_HOPS_SECRET_FILES[@]}"; do rm -f -- "$f"; done
    _HOPS_SECRET_FILES=()
}

apply_cluster_identity() {
    local as="${HARVESTER_OPS_AS:-}"
    [[ -z "$as" ]] && return 0
    if [[ ! -f "$KUBECONFIG_PATH" ]]; then
        log_error "Usurpation demandée mais kubeconfig introuvable : $KUBECONFIG_PATH"
        return 1
    fi
    require_yq

    IDENTITY_WORKDIR=$(mktemp -d "${TMPDIR:-/tmp}/harvester-ops-identity.XXXXXX") || return 1
    chmod 0700 "$IDENTITY_WORKDIR"
    trap cleanup_cluster_identity EXIT

    local dst="$IDENTITY_WORKDIR/kubeconfig"
    umask 077
    cp "$KUBECONFIG_PATH" "$dst" || return 1
    chmod 0600 "$dst"

    # Posé sur tous les utilisateurs du fichier : kubectl n'en lit qu'un, celui
    # du contexte courant, et cibler « le bon » demanderait de résoudre le
    # contexte à la main pour aucun gain.
    yq -i ".users[].user.as = \"$as\"" "$dst" || return 1
    if [[ -n "${HARVESTER_OPS_AS_GROUPS:-}" ]]; then
        local groups_json
        groups_json=$(printf '%s' "$HARVESTER_OPS_AS_GROUPS" \
            | awk -F, '{for(i=1;i<=NF;i++){gsub(/^ +| +$/,"",$i); if($i!=""){printf "%s\"%s\"", (n++?",":""), $i}}}')
        [[ -n "$groups_json" ]] && { yq -i ".users[].user.\"as-groups\" = [$groups_json]" "$dst" || return 1; }
    fi

    KUBECONFIG_PATH="$dst"
    log_info "Identité présentée au cluster : $as${HARVESTER_OPS_AS_GROUPS:+ (groupes : $HARVESTER_OPS_AS_GROUPS)}"
    return 0
}

# v1.78.0 : un cluster se trouve dans config.yaml (l'opérateur, qui
# l'emporte à nom égal) ou parmi ceux que la console a déclarés elle-même,
# un fichier par cluster dans <état>/clusters.d. Pose _CLUSTER_FILE (le
# fichier à lire) et _CLUSTER_Q (le chemin yq de l'entrée).
: "${HARVESTER_OPS_STATE_DIR:=/var/lib/harvester-ops}"
[[ "$HARVESTER_OPS_STATE_DIR" == /* ]] || HARVESTER_OPS_STATE_DIR="$PWD/$HARVESTER_OPS_STATE_DIR"
_CLUSTER_FILE=""
_CLUSTER_Q=""
_CLUSTER_ORIGIN=""

_locate_cluster() {
    local name="$1" found
    if [[ -f "$HARVESTER_OPS_CONFIG" ]]; then
        found=$(yq ".clusters[] | select(.name == \"$name\") | .name" "$HARVESTER_OPS_CONFIG" 2>/dev/null)
        if [[ -n "$found" && "$found" != "null" ]]; then
            _CLUSTER_FILE="$HARVESTER_OPS_CONFIG"
            _CLUSTER_Q=".clusters[] | select(.name == \"$name\")"
            _CLUSTER_ORIGIN="config"
            return 0
        fi
    fi
    # même règle de nom que la console : jamais de remontée de répertoire
    [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}$ ]] || return 1
    local decl="$HARVESTER_OPS_STATE_DIR/clusters.d/$name.yaml"
    [[ -f "$decl" ]] || return 1
    found=$(yq -r '.name' "$decl" 2>/dev/null)
    [[ "$found" == "$name" ]] || return 1
    _CLUSTER_FILE="$decl"
    _CLUSTER_Q="."
    _CLUSTER_ORIGIN="console"
    return 0
}

# Chemin d'une déclaration de la console : relatif au répertoire d'état.
_state_path() {
    local p="$1"
    if [[ "$_CLUSTER_ORIGIN" == "console" && -n "$p" && "$p" != "null" && "$p" != /* ]]; then
        printf '%s/%s' "$HARVESTER_OPS_STATE_DIR" "$p"
    else
        printf '%s' "$p"
    fi
}

# 2.9.0 : un champ de la déclaration (kubeconfig, ssh.key) qui porte une
# référence du magasin de secrets (`openbao:` ou `local:`) devient un chemin
# de travail sur tmpfs (`harvester-secrets file`), effacé à la sortie du
# script ; tout autre champ suit `_state_path`, comme avant.
#   _secret_field VAR VALEUR
# Revue M12 : la copie est effacée par `trap cleanup_cluster_identity EXIT`,
# qui REMPLACE un trap EXIT déjà posé par le script appelant, et qui part à
# la sortie d'un sous-shell si load_cluster y est appelé. Un script qui a son
# propre trap EXIT doit y appeler cleanup_cluster_identity ; load_cluster
# s'appelle dans le shell principal du script.
_secret_field() {
    local __var="$1" v="$2" p
    if [[ "$v" =~ ^(openbao|local):[a-z0-9-]+/ ]]; then
        p=$(python3 "$_HOPS_LIB_DIR/../harvester-secrets.py" file "$v") || {
            log_error "Secret illisible / secret unreadable: ${v%%#*}"; return 1; }
        _HOPS_SECRET_FILES+=("$p")
        trap cleanup_cluster_identity EXIT
        printf -v "$__var" '%s' "$p"
    else
        printf -v "$__var" '%s' "$(_state_path "$v")"
    fi
}

load_cluster() {
    local name="$1"
    [[ -z "$name" ]] && { log_error "Nom de cluster requis / cluster name required"; return 1; }
    require_yq
    require_kubectl

    if ! _locate_cluster "$name"; then
        if [[ ! -f "$HARVESTER_OPS_CONFIG" ]]; then
            log_error "Config non trouvée : $HARVESTER_OPS_CONFIG"
        else
            log_error "Cluster '$name' introuvable dans la config"
        fi
        return 1
    fi
    local f="$_CLUSTER_FILE" q="$_CLUSTER_Q"

    CLUSTER_NAME="$name"
    _secret_field KUBECONFIG_PATH "$(yq -r "$q | .kubeconfig" "$f")" || return 1
    SSH_USER=$(yq -r "$q | .ssh.user // \"rancher\"" "$f")
    local raw_key
    raw_key=$(yq -r "$q | .ssh.key // \"\"" "$f")
    if [[ "$raw_key" == -* ]]; then
        log_error "Clé SSH invalide / invalid SSH key path for $name"
        return 1
    fi
    _secret_field SSH_KEY "$raw_key" || return 1
    SSH_PORT=$(yq -r "$q | .ssh.port // 22" "$f")
    # 2.11.1 : réglages SSH validés, options en tableau (jamais une option
    # glissée dans un port, une clé ou un utilisateur)
    if [[ ! "$SSH_PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$SSH_PORT < 1 || 10#$SSH_PORT > 65535 )); then
        log_error "Port SSH invalide / invalid SSH port for $name (1-65535)"
        return 1
    fi
    if [[ ! "$SSH_USER" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}$ ]]; then
        log_error "Utilisateur SSH invalide / invalid SSH user for $name"
        return 1
    fi
    [[ "$SSH_KEY" == "null" ]] && SSH_KEY=""
    if [[ -n "$SSH_KEY" && ( "$SSH_KEY" == -* || "$SSH_KEY" == *$'\n'* ) ]]; then
        log_error "Clé SSH invalide / invalid SSH key path for $name"
        return 1
    fi
    SSH_OPTS=(-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -p "$((10#$SSH_PORT))")
    [[ -n "$SSH_KEY" ]] && SSH_OPTS+=(-i "$SSH_KEY")

    apply_cluster_identity
    # v1.50.0 : action lancée par une personne connectée par Rancher. La
    # console donne le kubeconfig de sa session, qui passe par le mandataire
    # de Rancher avec son jeton : Rancher applique ses droits.
    if [[ -n "${HARVESTER_OPS_KUBECONFIG:-}" ]]; then
        KUBECONFIG_PATH="$HARVESTER_OPS_KUBECONFIG"
        log_info "Identité présentée au cluster : session Rancher"
    fi

    export KUBECONFIG="$KUBECONFIG_PATH"

    # Load nodes
    CLUSTER_NODES=()
    local count
    count=$(yq "$q | .nodes | length" "$f")
    for ((i=0; i<count; i++)); do
        local h ip role mac
        h=$(yq -r "$q | .nodes[$i].hostname" "$f")
        ip=$(yq -r "$q | .nodes[$i].ip" "$f")
        role=$(yq -r "$q | .nodes[$i].role" "$f")
        # v1.9.0 : wol_mac optionnel — permet au startup d'allumer le
        # node par Wake-on-LAN au lieu de demander un appui sur le bouton.
        mac=$(yq -r "$q | .nodes[$i].wol_mac // \"\"" "$f")
        [[ "$mac" == "null" ]] && mac=""
        CLUSTER_NODES+=("$h|$ip|$role|$mac")
    done

    log_ok "Cluster chargé / loaded: $CLUSTER_NAME (${#CLUSTER_NODES[@]} nodes)"
}

list_clusters() {
    require_yq
    local names="" n decl
    [[ -f "$HARVESTER_OPS_CONFIG" ]] && names=$(yq -r '.clusters[].name' "$HARVESTER_OPS_CONFIG")
    [[ -n "$names" ]] && printf '%s\n' "$names"
    # v1.78.0 : puis ceux de la console, sauf un nom déjà dans config.yaml
    for decl in "$HARVESTER_OPS_STATE_DIR"/clusters.d/*.yaml; do
        [[ -f "$decl" ]] || continue
        n=$(yq -r '.name' "$decl" 2>/dev/null)
        [[ "$n" == "$(basename "$decl" .yaml)" ]] || continue
        grep -qxF -- "$n" <<< "$names" || printf '%s\n' "$n"
    done
}

nodes_by_role() {
    # v1.88.2 : `[[ ]] && echo` en dernière commande rendait 1 quand le
    # dernier nœud n'avait pas ce rôle ; sous `set -eo pipefail`, l'appelant
    # s'arrêtait (arrêt gracieux muet dès qu'un worker était déclaré en
    # dernier). `local` : ne pas écraser h/ip/r de l'appelant.
    local role="$1" entry h ip r _mac
    for entry in "${CLUSTER_NODES[@]}"; do
        IFS='|' read -r h ip r _mac <<< "$entry"
        if [[ "$r" == "$role" ]]; then echo "$h|$ip"; fi
    done
    return 0
}

# v1.9.0 : lit l'annotation previous-runStrategy d'une VM ("" si absente).
# ATTENTION jsonpath : la forme bracket {.metadata.annotations['a.b/c']}
# renvoie VIDE en silence (vécu : le startup ne relançait rien alors que
# les annotations étaient posées). go-template est fiable ; il imprime
# "<no value>" quand la clé manque, qu'on normalise en "".
# v1.48.1 : « tournait au moment de l'arrêt » se lit sur la VMI, pas sur la
# seule runStrategy. RerunOnFailure (le défaut de Harvester) reste posée sur
# une VM éteinte depuis son propre système, sans VMI active : le démarrage la
# relançait. Manual peut porter une VM qui tourne. Always vaut intention de
# marche, VMI présente ou non (KubeVirt la recrée d'elle-même).
#   vm_was_running <runStrategy> <phase de la VMI, vide si absente>
vm_was_running() {
    local rs="$1" phase="$2"
    case "$rs" in
        ""|Halted) return 1 ;;
        Always) return 0 ;;
    esac
    case "$phase" in
        ""|Succeeded|Failed) return 1 ;;
    esac
    return 0
}

# v1.48.1 : rétablir runStrategy=Manual ne démarre pas la VM ; il faut la
# sous-ressource start, ce que fait `virtctl start`.
vm_start_subresource() {
    local ns="$1" name="$2"
    echo '{}' | run kubectl --kubeconfig="$KUBECONFIG_PATH" replace --raw \
        "/apis/subresources.kubevirt.io/v1/namespaces/${ns}/virtualmachines/${name}/start" -f -
}

# Nombre de VMs qui portent l'annotation de reprise (arrêtées par le shutdown)
count_vms_to_resume() {
    kc_quiet get vm -A -o jsonpath="{range .items[*]}{.metadata.annotations.harvester-ops\.io/previous-runStrategy}{'\n'}{end}" \
        2>/dev/null | grep -c . || true
}

vm_prev_runstrategy() {
    local ns="$1" name="$2" v
    v=$(kc_quiet -n "$ns" get vm "$name" \
        -o go-template="{{if .metadata.annotations}}{{index .metadata.annotations \"${ANNOT_PREV_RUNSTRATEGY}\"}}{{end}}" \
        2>/dev/null || echo "")
    [[ "$v" == "<no value>" ]] && v=""
    echo "$v"
}

# v1.9.0 : MAC Wake-on-LAN d'un node (vide si non configurée)
node_wol_mac() {
    local host="$1"
    for entry in "${CLUSTER_NODES[@]}"; do
        IFS='|' read -r h _ip _r mac <<< "$entry"
        [[ "$h" == "$host" ]] && { echo "$mac"; return 0; }
    done
    echo ""
}

# v1.9.0 : envoi d'un magic packet WoL (broadcast UDP port 9).
# Chaîne de repli : python3 (présent sur l'hôte console, la web UI en
# dépend) → wakeonlan → ether-wake. Retourne 1 si aucun moyen.
wol_send() {
    local mac="$1"
    [[ -z "$mac" ]] && return 1
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$mac" <<'PYWOL'
import socket, sys, time
mac = sys.argv[1]
payload = b'\xff'*6 + bytes.fromhex(mac.replace(':','').replace('-',''))*16
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
for _ in range(3):
    s.sendto(payload, ('255.255.255.255', 9))
    time.sleep(0.2)
PYWOL
        return $?
    elif command -v wakeonlan >/dev/null 2>&1; then
        wakeonlan "$mac" >/dev/null
    elif command -v ether-wake >/dev/null 2>&1; then
        ether-wake "$mac" >/dev/null 2>&1 || sudo ether-wake "$mac" >/dev/null
    else
        return 1
    fi
}

# -----------------------------------------------------------------------------
# kubectl + SSH helpers
# -----------------------------------------------------------------------------
kc() {
    run kubectl --kubeconfig="$KUBECONFIG_PATH" "$@"
}

kc_quiet() {
    # No dry-run wrap, for read-only queries
    kubectl --kubeconfig="$KUBECONFIG_PATH" "$@"
}

# `-n` n'est pas un détail : sans lui, ssh lit l'entrée standard et VIDE la
# liste que parcourt la boucle appelante. L'extinction ne touchait alors que
# le PREMIER control-plane, puis annonçait « 3 nodes éteints » (constaté sur
# le banc le 22/09/2026 : deux nœuds sur trois toujours allumés).
ssh_exec() {
    local target="$1"; shift
    run ssh -n "${SSH_OPTS[@]}" -- "${SSH_USER}@${target}" "$@"
}

ssh_exec_quiet() {
    local target="$1"; shift
    ssh -n "${SSH_OPTS[@]}" -o LogLevel=ERROR -- "${SSH_USER}@${target}" "$@" 2>&1
}

# -----------------------------------------------------------------------------
# Arg parsing helper (sets DRY_RUN, INTERACTIVE, etc.)
# -----------------------------------------------------------------------------
parse_common_args() {
    POSITIONAL=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dry-run|-n) DRY_RUN=1; shift ;;
            --interactive|-i) INTERACTIVE=1; shift ;;
            --yes|-y) ASSUME_YES=1; shift ;;
            --force) FORCE=1; shift ;;
            --verbose|-v) VERBOSE=1; shift ;;
            --cluster|-c) CLUSTER_NAME="$2"; shift 2 ;;
            --cluster=*) CLUSTER_NAME="${1#*=}"; shift ;;
            --config) HARVESTER_OPS_CONFIG="$2"; shift 2 ;;
            --config=*) HARVESTER_OPS_CONFIG="${1#*=}"; shift ;;
            --no-color) NO_COLOR=1; shift ;;
            --) shift; POSITIONAL+=("$@"); break ;;
            *) POSITIONAL+=("$1"); shift ;;
        esac
    done
    hops_dirs_from_config
}

# 2.11.2 (point 370) : hors du paquet (console de développement, autre
# répertoire), le marqueur Longhorn, le verrou et les journaux allaient dans
# les répertoires par défaut (ou /tmp/harvester-ops), loin de ceux de la
# console. Ordre : HARVESTER_OPS_STATE_DIR / HARVESTER_OPS_LOG_DIR de
# l'environnement, puis `settings.state_dir` / `settings.log_dir` du fichier
# de configuration (chemin relatif : au répertoire du fichier), puis les
# défauts. Exportés pour les outils Python lancés par le script.
hops_dirs_from_config() {
    local cfg="$HARVESTER_OPS_CONFIG" base v
    if [[ -f "$cfg" ]] && command -v yq >/dev/null 2>&1; then
        base="$(cd "$(dirname -- "$cfg")" && pwd)"
        if [[ -z "$_HOPS_ENV_STATE_DIR" ]]; then
            v=$(yq -r '.settings.state_dir // ""' "$cfg" 2>/dev/null) || v=""
            if [[ -n "$v" && "$v" != null && "$v" != *$'\n'* ]]; then
                [[ "$v" == /* ]] || v="$base/$v"
                HARVESTER_OPS_STATE_DIR="$v"
            fi
        fi
        if [[ -z "$_HOPS_ENV_LOG_DIR" ]]; then
            v=$(yq -r '.settings.log_dir // ""' "$cfg" 2>/dev/null) || v=""
            if [[ -n "$v" && "$v" != null && "$v" != *$'\n'* ]]; then
                [[ "$v" == /* ]] || v="$base/$v"
                HARVESTER_OPS_LOG_DIR="$v"
            fi
        fi
    fi
    export HARVESTER_OPS_STATE_DIR HARVESTER_OPS_LOG_DIR
}

# -----------------------------------------------------------------------------
# Annotation constants
# -----------------------------------------------------------------------------
ANNOT_PRIORITY="harvester-ops.io/shutdown-priority"           # intra-group order
ANNOT_GROUP="harvester-ops.io/shutdown-group"
ANNOT_GROUP_PRIORITY="harvester-ops.io/shutdown-group-priority"  # group-level priority
ANNOT_SNAPSHOT="harvester-ops.io/snapshot"
ANNOT_READY_TIMEOUT="harvester-ops.io/ready-timeout"
ANNOT_PREV_RUNSTRATEGY="harvester-ops.io/previous-runStrategy"
DEFAULT_PRIORITY=10
DEFAULT_GROUP_PRIORITY=100
DEFAULT_GROUP="default"
DEFAULT_READY_TIMEOUT=300

# -----------------------------------------------------------------------------
# Ordered VM list — emits sorted lines
#   "ns|name|intra_order|snapshot|timeout|group|group_priority"
#
# Two priority levels (since v1.4.14):
#   - group_priority (per-group): lower = runs earlier. Groups sharing the
#     same group_priority are processed IN PARALLEL.
#   - intra_order (per-vm): only applies to NON-default groups. Within a
#     normal group, VMs stop sequentially (lowest first). The "default"
#     group is special: ALL its VMs stop in parallel, intra_order ignored.
#
# Default annotation values when missing:
#   - group = "default", group_priority = 100, intra_order = 10
#
# Backward compatibility: v1.4.9-12 used `shutdown-priority` to mean the
# group's priority. We now read it as intra_order. If a VM has only the
# old annotation, it lands in "default" with group_priority=100 — the
# user re-adjusts in the UI and saves. No silent migration.
# -----------------------------------------------------------------------------
get_ordered_vms() {
    local reverse="${1:-}"   # any non-empty value = reverse (for startup)
    kc_quiet get vm -A -o json 2>/dev/null | REVERSE="$reverse" python3 -c '
import json, os, sys

reverse = bool(os.environ.get("REVERSE", ""))
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)

vms = []
for item in data.get("items", []):
    name = item["metadata"]["name"]
    ns = item["metadata"]["namespace"]
    annot = item["metadata"].get("annotations", {}) or {}
    try:
        intra = int(annot.get("harvester-ops.io/shutdown-priority", "10"))
    except (TypeError, ValueError):
        intra = 10
    try:
        gprio = int(annot.get("harvester-ops.io/shutdown-group-priority", "100"))
    except (TypeError, ValueError):
        gprio = 100
    snapshot_flag = annot.get("harvester-ops.io/snapshot", "true").lower() != "false"
    timeout = annot.get("harvester-ops.io/ready-timeout", "300")
    group = annot.get("harvester-ops.io/shutdown-group", "") or "default"
    vms.append((gprio, group, intra, name, ns, snapshot_flag, timeout))

# Outer sort: (group_priority, group, intra_order, name). Groups stay
# contiguous so the bash batcher can iterate level-by-level.
vms.sort(key=lambda v: (v[0], v[1], v[2], v[3]))
if reverse:
    vms.reverse()

for gprio, group, intra, name, ns, snap, timeout in vms:
    print(f"{ns}|{name}|{intra}|{int(snap)}|{timeout}|{group}|{gprio}")
'
}

# -----------------------------------------------------------------------------
# Snapshot a VM — creates VirtualMachineBackup type=snapshot (Longhorn-backed)
# -----------------------------------------------------------------------------
snapshot_vm() {
    local ns="$1" name="$2"
    local snap_name="${name}-preshutdown-$(date +%Y%m%d-%H%M%S)"
    local manifest
    manifest=$(cat <<EOF
apiVersion: harvesterhci.io/v1beta1
kind: VirtualMachineBackup
metadata:
  name: ${snap_name}
  namespace: ${ns}
  labels:
    harvester-ops.io/created-by: harvester-ops
  annotations:
    harvester-ops.io/source-vm: ${name}
spec:
  type: snapshot
  source:
    apiGroup: kubevirt.io
    kind: VirtualMachine
    name: ${name}
EOF
)
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '%s[DRY-RUN]%s create VMBackup snapshot %s/%s\n' "$C_DIM" "$C_RESET" "$ns" "$snap_name" >&2
        echo "$snap_name"
        return 0
    fi
    if echo "$manifest" | kubectl --kubeconfig="$KUBECONFIG_PATH" apply -f - >/dev/null 2>&1; then
        echo "$snap_name"
        return 0
    else
        log_error "Échec snapshot $ns/$name"
        return 1
    fi
}

# -----------------------------------------------------------------------------
# Wait for VM to be ready (running + qemu-guest-agent connected)
# -----------------------------------------------------------------------------
wait_for_vm_ready() {
    local ns="$1" name="$2" timeout="${3:-$DEFAULT_READY_TIMEOUT}"
    if [[ "$DRY_RUN" == "1" ]]; then
        log_info "[DRY-RUN] would wait for $ns/$name ready (timeout ${timeout}s)"
        return 0
    fi
    local deadline=$(( SECONDS + timeout ))
    local last_phase="" last_agent=""
    while (( SECONDS < deadline )); do
        local phase agent
        phase=$(kc_quiet -n "$ns" get vmi "$name" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
        agent=$(kc_quiet -n "$ns" get vmi "$name" -o jsonpath='{.status.conditions[?(@.type=="AgentConnected")].status}' 2>/dev/null || echo "")
        if [[ "$phase" == "Running" && "$agent" == "True" ]]; then
            log_ok "  → $ns/$name Ready (agent connected)"
            return 0
        fi
        if [[ "$phase" != "$last_phase" || "$agent" != "$last_agent" ]]; then
            log_info "  → $ns/$name phase=$phase agent=$agent..."
            last_phase="$phase"; last_agent="$agent"
        fi
        sleep 5
    done
    # Fallback: accept "Running" alone if agent never connects
    local phase
    phase=$(kc_quiet -n "$ns" get vmi "$name" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
    if [[ "$phase" == "Running" ]]; then
        log_warn "  → $ns/$name Running mais agent jamais connecté (timeout) — on continue"
        return 0
    fi
    log_error "  → $ns/$name pas Ready après ${timeout}s (phase=$phase)"
    return 1
}

# -----------------------------------------------------------------------------
# Patch shutdown-priority annotation on a VM
# -----------------------------------------------------------------------------
set_vm_priority() {
    local ns="$1" name="$2" priority="$3"
    run kubectl --kubeconfig="$KUBECONFIG_PATH" annotate vm "$name" -n "$ns" \
        "${ANNOT_PRIORITY}=${priority}" --overwrite
}

# -----------------------------------------------------------------------------
# Nodes Ready : lire la CONDITION, jamais la colonne STATUS
# -----------------------------------------------------------------------------
# `kubectl get nodes` affiche « Ready,SchedulingDisabled » pour un nœud
# isolé. Comparer la colonne à « Ready » le comptait comme absent : après une
# extinction (qui isole tous les nœuds), le démarrage attendait ses quinze
# minutes de délai avant d'aller plus loin, sur tout cluster de plus d'un
# nœud (constaté sur le banc harvlab le 23/09/2026). Un cluster mono-nœud ne
# le montrait pas : Harvester refuse d'isoler son dernier nœud.
node_ready_states() {
    kc_quiet get nodes -o jsonpath='{range .items[*]}{.metadata.name}{" "}{range .status.conditions[?(@.type=="Ready")]}{.status}{end}{"\n"}{end}' 2>/dev/null
}

ready_nodes_count() {
    node_ready_states | awk '$2 == "True" {c++} END {print c+0}'
}

not_ready_nodes() {
    node_ready_states | awk 'NF && $2 != "True" {print $1}'
}

# -----------------------------------------------------------------------------
# Pre-flight checks
# -----------------------------------------------------------------------------
preflight() {
    emit_event "preflight" "running" "Vérifications préalables / Pre-flight checks"
    log_step "Pré-vérifications du cluster '$CLUSTER_NAME'"

    if ! kc_quiet get nodes >/dev/null 2>&1; then
        emit_event "preflight" "error" "API Kubernetes injoignable"
        log_error "API Kubernetes injoignable / unreachable. Vérifier KUBECONFIG."
        return 1
    fi

    local notready
    notready=$(not_ready_nodes | wc -l)
    if [[ "$notready" -gt 0 ]]; then
        log_warn "$notready node(s) non Ready avant shutdown — état dégradé"
        kc_quiet get nodes
        confirm "Continuer malgré tout ? / Continue anyway?" || return 1
    fi

    lh_crd_probe volumes.longhorn.io
    if [[ "$LH_CRD_STATE" == absent ]]; then
        log_warn "Longhorn non détecté / not detected — étapes Longhorn ignorées"
    elif [[ "$LH_CRD_STATE" == unknown ]]; then
        log_warn "Longhorn non lu / not read ($LH_CRD_ERR)"
    fi

    emit_event "preflight" "done" "Cluster accessible"
    log_ok "Cluster accessible — $(kc_quiet get nodes --no-headers | wc -l) nodes"
}

# -----------------------------------------------------------------------------
# 2.11.1 : reconstruction des répliques Longhorn, coupée à l'arrêt, rétablie
# au démarrage (ou plus tard, par la console)
# -----------------------------------------------------------------------------
# Le démarrage ne réessayait que 6 fois en 60 s. Après un démarrage à froid,
# le webhook de Longhorn met souvent 20 à 25 minutes à répondre (vécu sur
# harv1 le 01/12/2026, après le 09/09/2026) : le démarrage abandonnait et le
# cluster tournait sans reconstruction de répliques. Désormais :
#   - l'arrêt garde la valeur d'avant dans un marqueur (longhorn_maint.py) ;
#   - le rétablissement attend Longhorn dans une fenêtre bornée et réglable,
#     remet CETTE valeur, la relit, puis efface le marqueur ;
#   - s'il n'y arrive pas, le marqueur reste : la console (ou
#     `harvester-startup.sh --restore-only`) termine plus tard.
LH_SETTING="concurrent-replica-rebuild-per-node-limit"
# instant (UTC) où le script a commencé : celui d'un marqueur posé au démarrage
: "${_HOPS_STARTED_AT:=$(date +%s)}"
LH_RESTORE_TIMEOUT_DEFAULT=1200
: "${LH_RESTORE_INTERVAL:=15}"

# 2.11.2 (point 364) : présence de Longhorn en trois états, sans sous-shell :
#   lh_crd_probe <crd>   -> LH_CRD_STATE = present | absent | unknown,
#                           LH_CRD_ERR = première ligne de l'erreur (unknown)
# « absent » seulement sur une réponse NotFound du serveur ; une autre erreur
# (API injoignable, droit refusé) n'est jamais dite « Longhorn non installé ».
LH_CRD_STATE="" LH_CRD_ERR=""
lh_crd_probe() {
    local out
    LH_CRD_ERR=""
    if out=$(kc_quiet get crd "$1" -o name 2>&1); then
        LH_CRD_STATE=present
    elif [[ "$out" == *"(NotFound)"* ]]; then
        LH_CRD_STATE=absent
    else
        LH_CRD_STATE=unknown
        LH_CRD_ERR="$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | head -n 1 | cut -c1-200)" || true
        [[ -n "$LH_CRD_ERR" ]] || LH_CRD_ERR="kubectl failed"
    fi
}

lh_marker() {
    python3 "$_HOPS_LIB_DIR/longhorn_maint.py" "$@" \
        --state-dir "$HARVESTER_OPS_STATE_DIR" --cluster "$CLUSTER_NAME"
}

lh_setting_value() {
    kc_quiet --request-timeout=30s -n longhorn-system get settings.longhorn.io "$LH_SETTING" \
        -o jsonpath='{.value}' 2>/dev/null
}

lh_manager_ready() {
    local n
    n=$(kc_quiet --request-timeout=30s -n longhorn-system get daemonset longhorn-manager \
        -o jsonpath='{.status.numberReady}' 2>/dev/null) || return 1
    [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 1 ))
}

lh_patch_value() {
    kubectl --kubeconfig="$KUBECONFIG_PATH" --request-timeout=30s -n longhorn-system \
        patch settings.longhorn.io "$LH_SETTING" --type=merge -p "$(lh_marker patch-body "$1")" >/dev/null 2>&1
}

# Délai d'attente de Longhorn au rétablissement : option > config.yaml
# (`longhorn.restore_timeout`) > 1200 s. Une valeur invalide est dite.
#   lh_restore_timeout [valeur de l'option]
lh_restore_timeout() {
    local v="${1:-}" from="--longhorn-timeout"
    if [[ -z "$v" && -f "$HARVESTER_OPS_CONFIG" ]] && command -v yq >/dev/null 2>&1; then
        v=$(yq -r '.longhorn.restore_timeout // ""' "$HARVESTER_OPS_CONFIG" 2>/dev/null) || v=""
        [[ "$v" == "null" ]] && v=""
        from="longhorn.restore_timeout"
    fi
    if [[ -z "$v" ]]; then
        echo "$LH_RESTORE_TIMEOUT_DEFAULT"
    elif [[ "$v" =~ ^[0-9]+$ ]] && (( v >= 1 )); then
        echo "$v"
    else
        log_warn "$from invalide ($v) : ${LH_RESTORE_TIMEOUT_DEFAULT} s / invalid, using the default"
        echo "$LH_RESTORE_TIMEOUT_DEFAULT"
    fi
}

# Arrêt : garde la valeur d'avant, puis met le réglage à 0. Rend 1 si le
# patch a échoué (le marqueur fraîchement écrit est alors retiré : rien n'a
# changé sur le cluster).
lh_rebuild_enter_maintenance() {
    local current="" state="none" wrote=0
    current=$(lh_setting_value) || current=""
    if [[ "$DRY_RUN" == "1" ]]; then
        log_info "[DRY-RUN] valeur actuelle ${current:-inconnue} gardée dans $(lh_marker path 2>/dev/null || echo 'le marqueur')"
        run kubectl --kubeconfig="$KUBECONFIG_PATH" -n longhorn-system patch settings.longhorn.io \
            "$LH_SETTING" --type=merge -p '{"value":"0"}'
        return 0
    fi
    state=$(lh_marker state 2>/dev/null) || state="none"
    if [[ "$state" == "maintenance" ]] && { [[ -z "$current" ]] || lh_marker is-zero "$current"; }; then
        # rétablissement précédent pas terminé : la valeur d'avant est déjà
        # gardée ; le marqueur est réécrit avec elle, daté de CET arrêt (la
        # console attend un redémarrage postérieur, revue I1)
        if lh_marker write --previous "$(lh_marker previous 2>/dev/null)"; then
            log_info "Marqueur de maintenance déjà présent : valeur d'avant conservée ($(lh_marker target 2>/dev/null))"
        else
            log_warn "Marqueur non réécrit ($(lh_marker path 2>/dev/null)) : valeur d'avant conservée"
        fi
    elif [[ -n "$current" ]] && lh_marker is-zero "$current"; then
        # déjà 0 avant l'arrêt, posé par quelqu'un : le démarrage le laissera
        if lh_marker write --previous 0 --no-maintenance; then
            log_info "$LH_SETTING déjà à 0 avant l'arrêt : laissé tel quel, le démarrage n'y touchera pas"
        else
            log_warn "Marqueur non écrit ($(lh_marker path 2>/dev/null)) : le démarrage remettra la valeur par défaut"
        fi
        return 0
    elif lh_marker write --previous "$current"; then
        wrote=1
        log_info "Valeur d'avant gardée : ${current:-inconnue} / previous value recorded"
    else
        log_warn "Marqueur non écrit ($(lh_marker path 2>/dev/null)) : le démarrage remettra la valeur par défaut"
    fi
    if lh_patch_value 0; then
        log_ok "Reconstruction des répliques coupée ($LH_SETTING = 0)"
        return 0
    fi
    log_warn "patch concurrent-rebuild échoué"
    if (( wrote == 1 )); then
        lh_marker clear || true
    fi
    return 1
}

# Rétablissement : attend Longhorn (longhorn-manager prêt, réglage lisible,
# patch accepté puis relu) au plus `timeout` secondes, en émettant la
# progression sur l'étape `step`. Rend 0 si la reconstruction est rétablie
# (ou s'il n'y avait rien à rétablir), 1 sinon : le marqueur reste.
#   lh_rebuild_restore <timeout> <step>
lh_rebuild_restore() {
    local timeout="${1:-$LH_RESTORE_TIMEOUT_DEFAULT}" step="${2:-restore}"
    local state target value="" stage="" elapsed
    state=$(lh_marker state 2>/dev/null) || state="none"
    target=$(lh_marker target 2>/dev/null) || target="5"
    if [[ "$DRY_RUN" == "1" ]]; then
        run kubectl --kubeconfig="$KUBECONFIG_PATH" -n longhorn-system patch settings.longhorn.io \
            "$LH_SETTING" --type=merge -p "$(lh_marker patch-body "$target")"
        return 0
    fi
    if [[ "$state" == "no-maintenance" ]]; then
        lh_marker clear || true
        log_info "$LH_SETTING était déjà à 0 avant l'arrêt : laissé tel quel"
        return 0
    fi
    local start=$SECONDS
    local deadline=$(( SECONDS + timeout ))
    while :; do
        value=""
        if ! lh_manager_ready; then
            stage="longhorn-manager not ready"
        elif ! value=$(lh_setting_value) || [[ -z "$value" ]]; then
            stage="setting not readable"
        elif ! lh_marker is-zero "$value"; then
            if [[ "$state" == "none" ]]; then
                log_ok "Reconstruction des répliques déjà active ($LH_SETTING = $value)"
            elif lh_marker same "$value" "$target"; then
                log_ok "Reconstruction des répliques déjà rétablie ($LH_SETTING = $value)"
            else
                # quelqu'un l'a réglée entre-temps : sa valeur l'emporte
                log_info "$LH_SETTING déjà réglé à $value (valeur d'avant : $target) : laissé tel quel"
            fi
            lh_marker clear || true
            return 0
        elif ! lh_patch_value "$target"; then
            stage="patch refused (Longhorn webhook not ready)"
        else
            # relire : un patch accepté qui ne prend pas laisserait le cluster
            # en maintenance sans que rien ne le dise
            value=$(lh_setting_value) || value=""
            if [[ -n "$value" ]] && lh_marker restored "$value" "$target"; then
                lh_marker clear || true
                log_ok "Rebuild Longhorn réactivé (valeur $value)"
                return 0
            elif [[ -n "$value" ]] && ! lh_marker is-zero "$value"; then
                # relu non nul mais autre : réglé entre-temps, reconstruction active
                lh_marker clear || true
                log_info "$LH_SETTING relu à $value (posé : $target) : reconstruction active, laissé tel quel"
                return 0
            fi
            stage="patch not applied (read back: ${value:-nothing})"
        fi
        (( SECONDS >= deadline )) && break
        elapsed=$(( SECONDS - start ))
        emit_event "$step" "progress" "waiting for Longhorn: $stage (${elapsed}s/${timeout}s)"
        log_info "  -> Longhorn pas encore prêt : $stage (${elapsed}/${timeout} s)"
        sleep "$LH_RESTORE_INTERVAL"
    done
    if [[ "$state" == "none" ]] && { [[ -z "$value" ]] || lh_marker is-zero "$value"; }; then
        # aucune trace (arrêt d'avant la 2.11.1) : en poser une, valeur
        # d'avant inconnue, pour que le rétablissement se termine plus tard
        # daté du début de ce démarrage, avant l'allumage : la console
        # reconnaît le redémarrage qui suit (revue I1)
        lh_marker write --origin startup --set-at "$_HOPS_STARTED_AT" || true
    fi
    log_warn "Rebuild Longhorn NON réactivé après ${timeout} s ($stage) : la reconstruction de réplicas reste désactivée"
    log_warn "Replica rebuild NOT re-enabled; it is completed by the console once Longhorn is ready, or by: harvester-startup.sh --cluster $CLUSTER_NAME --restore-only"
    return 1
}
