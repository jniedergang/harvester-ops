#!/usr/bin/env bash
# harvester-startup.sh — Bring a Harvester cluster back online after graceful shutdown
#
# Reverse order:
#   1. Power on first control-plane (via WoL or out-of-band — TBD)
#   2. Wait for API readiness
#   3. Power on remaining CPs, then workers
#   4. Wait for all nodes Ready
#   5. Re-enable Longhorn rebuild
#   6. Uncordon all nodes
#   7. Optionally restart VMs that had runStrategy=Always before shutdown

set -eo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "$SCRIPT_DIR/lib/common.sh"
# 2.11.1 : lancé par root, relancé sous le compte de la console avant toute lecture
HOPS_PROMPTS_BY_DEFAULT=1      # le démarrage interroge sans --interactive (sauf --yes)
hops_drop_root "$0" "$@"
# v1.88.2 : une sortie imprévue (set -e) est dite, jamais muette.
trap 'rc=$?; log_error "Unexpected failure at line $LINENO: $BASH_COMMAND (rc=$rc)"; emit_event "complete" "error" "Unexpected failure at line $LINENO (rc=$rc)"' ERR

API_TIMEOUT=600
NODE_READY_TIMEOUT=900
SKIP_VM_RESTART=0
WAIT_BETWEEN_NODES=20
RESTORE_ONLY=0
IF_FREE=0
LH_RESTORE_TIMEOUT_ARG=""

usage() {
cat <<'EOF'
Usage: harvester-startup.sh --cluster <name> [options]

The script assumes nodes will be powered on out-of-band (iLO/iDRAC/IPMI/WoL).
Operators are prompted to power on each node when needed.

Options:
  -c, --cluster <name>      Cluster name from config
  -i, --interactive         Step-by-step prompts (default for startup)
  -n, --dry-run             Dry-run
  -y, --yes                 Skip confirmations
      --skip-vm-restart     Don't restart VMs at the end
      --api-timeout <s>     API readiness timeout (default: 600)
      --node-timeout <s>    All-nodes-ready timeout (default: 900)
      --longhorn-timeout <s>
                            How long to wait for Longhorn before re-enabling
                            replica rebuild (default: longhorn.restore_timeout
                            in config.yaml, else 1200)
      --restore-only        Only re-enable Longhorn replica rebuild (value
                            recorded by the shutdown, else 5): no power-on,
                            no uncordon, no VM restart, no prompt
      --if-free             With --restore-only: when a shutdown or startup
                            holds the cluster lock, do nothing and exit 0
                            (used by the console's automatic restore)
  -h, --help                Show this help
EOF
}

parse_common_args "$@"
set -- "${POSITIONAL[@]}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --skip-vm-restart) SKIP_VM_RESTART=1; shift ;;
        --api-timeout) API_TIMEOUT="$2"; shift 2 ;;
        --node-timeout) NODE_READY_TIMEOUT="$2"; shift 2 ;;
        --longhorn-timeout) LH_RESTORE_TIMEOUT_ARG="$2"; shift 2 ;;
        --restore-only) RESTORE_ONLY=1; shift ;;
        --if-free) IF_FREE=1; shift ;;
        *) log_error "Argument inconnu : $1"; usage; exit 1 ;;
    esac
done

[[ -z "$CLUSTER_NAME" ]] && { log_error "--cluster requis"; usage; exit 1; }
# Startup is inherently interactive (needs human to power on nodes)
if [[ "$RESTORE_ONLY" == "1" ]]; then
    INTERACTIVE=0          # 2.11.1 : rétablissement seul, sans question
elif [[ "$ASSUME_YES" != "1" ]]; then
    INTERACTIVE=1
fi

load_cluster "$CLUSTER_NAME"
LH_RESTORE_TIMEOUT=$(lh_restore_timeout "$LH_RESTORE_TIMEOUT_ARG")

# =============================================================================
# 2.11.1 : --restore-only, rétablir la reconstruction des répliques Longhorn
# laissée coupée par un arrêt (pendant ligne de commande de l'action de la
# console « Réactiver la reconstruction des répliques »)
# =============================================================================
if [[ "$RESTORE_ONLY" == "1" ]]; then
    init_logging "rebuild-restore"
    if [[ "$IF_FREE" == "1" ]]; then
        # garde de la console : un cluster tenu n'est pas un échec
        if ! acquire_cluster_lock "rebuild-restore" if-free; then
            emit_event "complete" "done" "Cluster busy, nothing done"
            exit 0
        fi
    else
        acquire_cluster_lock "rebuild-restore"
    fi
    emit_event "rebuild-restore" "running" "Re-enable Longhorn replica rebuild (wait up to ${LH_RESTORE_TIMEOUT}s)"
    lh_crd_probe settings.longhorn.io
    if [[ "$LH_CRD_STATE" == unknown ]]; then
        # 2.11.2 : API injoignable ou refus : le marqueur reste, la garde de
        # la console réessaiera (avant, il était effacé comme si Longhorn
        # n'existait pas)
        emit_event "rebuild-restore" "error" "Longhorn not read: $LH_CRD_ERR"
        log_error "Longhorn non lu / not read ($LH_CRD_ERR) : marqueur gardé"
        exit 1
    fi
    if [[ "$LH_CRD_STATE" == absent ]]; then
        [[ "$DRY_RUN" == "1" ]] || lh_marker clear || true
        emit_event "rebuild-restore" "skipped" "Longhorn not installed"
        log_info "Pas de CRD Longhorn : rien à rétablir"
        exit 0
    fi
    if lh_rebuild_restore "$LH_RESTORE_TIMEOUT" "rebuild-restore"; then
        emit_event "rebuild-restore" "done" "Replica rebuild enabled"
        emit_event "complete" "done" "Replica rebuild restore complete"
        exit 0
    fi
    emit_event "rebuild-restore" "error" "Replica rebuild still disabled after ${LH_RESTORE_TIMEOUT}s"
    emit_event "complete" "error" "Replica rebuild still disabled"
    exit 1
fi

init_logging "startup"
acquire_cluster_lock "startup"

cat >&2 <<EOF

${C_BOLD}${C_MAGENTA}╔══════════════════════════════════════════════════════════════╗
║      HARVESTER STARTUP — cluster: $(printf '%-25s' "$CLUSTER_NAME") ║
╚══════════════════════════════════════════════════════════════╝${C_RESET}

EOF

# =============================================================================
# Step 1: power on first CP and wait for API
# =============================================================================
step_power_first_cp() {
    emit_event "power-cp1" "running" "Power on first CP"
    log_step "[1/5] Démarrage du premier control-plane"

    local first_cp_host first_cp_ip
    IFS='|' read -r first_cp_host first_cp_ip <<< "$(nodes_by_role control-plane | head -n1)"
    [[ -z "$first_cp_host" ]] && { log_error "Aucun control-plane configuré"; exit 1; }

    local wol_mac
    wol_mac=$(node_wol_mac "$first_cp_host")
    if [[ -n "$wol_mac" && "$DRY_RUN" != "1" ]]; then
        # v1.9.0 : Wake-on-LAN — plus besoin d'un humain devant le bouton
        log_info "Wake-on-LAN → $first_cp_host ($wol_mac)"
        emit_event "power-cp1" "progress" "WoL $first_cp_host"
        wol_send "$wol_mac" \
            && log_ok "Magic packet envoyé à $first_cp_host" \
            || { log_warn "Envoi WoL impossible (ni python3, ni wakeonlan, ni ether-wake)"; \
                 confirm "Allumer $first_cp_host manuellement puis confirmer / Power it on manually then confirm" || exit 1; }
    else
        log_info "À allumer en premier (iLO/iDRAC/IPMI/bouton) : $first_cp_host ($first_cp_ip)"
        log_info "First node to power on (iLO/iDRAC/IPMI/button): $first_cp_host ($first_cp_ip)"
        confirm "Le node $first_cp_host a-t-il été allumé ? / Has it been powered on?" || exit 1
    fi

    if [[ "$DRY_RUN" == "1" ]]; then
        emit_event "power-cp1" "done" "[DRY-RUN] API wait skipped"
        log_ok "[DRY-RUN] Attente API ignorée"
        return 0
    fi

    log_info "Attente de l'API Kubernetes (timeout ${API_TIMEOUT}s)..."
    local deadline=$(( SECONDS + API_TIMEOUT ))
    local wol_resent=0
    while (( SECONDS < deadline )); do
        if kc_quiet get --raw=/readyz >/dev/null 2>&1; then
            emit_event "power-cp1" "done" "API ready on $first_cp_host"
            log_ok "API Kubernetes prête sur $first_cp_host"
            return 0
        fi
        # v1.9.0 : renvoyer le magic packet tant que le node ne PING pas.
        # Course vécue : l'OS coupe le réseau avant le power-off réel ->
        # un WoL parti sur le « ping mort » arrive pendant l'extinction
        # et est ignoré. Le renvoi périodique rend l'allumage fiable
        # (et couvre aussi un broadcast perdu).
        if [[ -n "$wol_mac" ]] && ! ping -c1 -W2 "$first_cp_ip" >/dev/null 2>&1; then
            wol_resent=$((wol_resent+1))
            log_info "  → node injoignable, renvoi WoL (#$wol_resent)"
            wol_send "$wol_mac" || true
        fi
        emit_event "power-cp1" "progress" "Waiting API on $first_cp_host..."
        log_info "  → API pas encore prête..."
        sleep 15
    done

    emit_event "power-cp1" "error" "API timeout"
    log_error "L'API n'est pas prête après ${API_TIMEOUT}s"
    exit 1
}

# =============================================================================
# Step 2: power on remaining CPs and workers
# =============================================================================
step_power_rest() {
    emit_event "power-rest" "running" "Power on remaining nodes"
    log_step "[2/5] Démarrage des autres nodes"

    # remaining CPs
    local i=0
    _power_one() {
        local host="$1" ip="$2" mac
        mac=$(node_wol_mac "$host")
        emit_event "power-rest" "progress" "$host"
        if [[ -n "$mac" && "$DRY_RUN" != "1" ]]; then
            log_info "Wake-on-LAN → $host ($mac)"
            wol_send "$mac" && { log_ok "Magic packet envoyé à $host"; return 0; }
            log_warn "Envoi WoL impossible pour $host"
        fi
        log_info "À allumer : $host ($ip)"
        confirm "$host allumé ? / Powered on?" || log_warn "$host non démarré sur demande"
    }
    while IFS='|' read -r host ip; do
        i=$((i+1))
        [[ "$i" -eq 1 ]] && continue   # skip first (already on)
        _power_one "$host" "$ip"
        sleep "$WAIT_BETWEEN_NODES"
    done < <(nodes_by_role "control-plane")

    while IFS='|' read -r host ip; do
        [[ -z "$host" ]] && continue
        _power_one "$host" "$ip"
        sleep "$WAIT_BETWEEN_NODES"
    done < <(nodes_by_role "worker")

    emit_event "power-rest" "done" "All nodes powered on"
}

# =============================================================================
# Step 3: wait for all nodes Ready
# =============================================================================
step_wait_nodes_ready() {
    emit_event "wait-ready" "running" "Waiting for nodes Ready"
    log_step "[3/5] Attente que tous les nodes soient Ready"

    local expected="${#CLUSTER_NODES[@]}"
    if [[ "$DRY_RUN" == "1" ]]; then
        emit_event "wait-ready" "done" "[DRY-RUN] node wait skipped"
        log_ok "[DRY-RUN] Attente Nodes Ready ignorée"
        return 0
    fi
    local deadline=$(( SECONDS + NODE_READY_TIMEOUT ))
    while (( SECONDS < deadline )); do
        local ready
        ready=$(ready_nodes_count)
        if [[ "$ready" -ge "$expected" ]]; then
            emit_event "wait-ready" "done" "$ready/$expected Ready"
            log_ok "$ready/$expected nodes Ready"
            return 0
        fi
        emit_event "wait-ready" "progress" "$ready/$expected Ready"
        log_info "  → $ready/$expected Ready..."
        sleep 15
    done

    emit_event "wait-ready" "warn" "Timeout — some nodes not Ready"
    log_warn "Timeout : certains nodes ne sont pas Ready"
    kc_quiet get nodes
    confirm "Continuer ? / Continue?" || exit 1
}

# =============================================================================
# Step 4: re-enable Longhorn + uncordon
# =============================================================================
step_restore_cluster_state() {
    emit_event "restore" "running" "Restore cluster state"
    log_step "[4/5] Restauration : Longhorn + uncordon"

    # Ce patch échoue si on le tente trop tôt : au redémarrage, les nodes
    # passent Ready bien avant que le webhook de Longhorn ne réponde. Le
    # 09/09/2026 il a échoué et l'étape a quand même annoncé « rebuild ON » :
    # harv1 a tourné SIX JOURS avec la reconstruction de réplicas désactivée,
    # sans que rien ne le signale. Le 01/12/2026, la reprise (6 essais en
    # 60 s) a abandonné : après un démarrage à froid, le webhook a mis plus de
    # 20 minutes à répondre. 2.11.1 : attente bornée et réglable
    # (--longhorn-timeout, longhorn.restore_timeout), valeur d'avant l'arrêt
    # (marqueur), relecture ; en cas d'échec, le marqueur reste et la console
    # termine le rétablissement (lh_rebuild_restore, common.sh).
    local rebuild_ok=0
    lh_crd_probe settings.longhorn.io
    if [[ "$LH_CRD_STATE" == present ]]; then
        log_info "Réactivation du rebuild Longhorn (attente de Longhorn jusqu'à ${LH_RESTORE_TIMEOUT} s)"
        if lh_rebuild_restore "$LH_RESTORE_TIMEOUT" "restore"; then
            rebuild_ok=1
        fi
    elif [[ "$LH_CRD_STATE" == absent ]]; then
        rebuild_ok=1          # pas de Longhorn sur ce cluster : rien à restaurer
        [[ "$DRY_RUN" == "1" ]] || lh_marker clear || true
        log_info "Pas de CRD Longhorn — étape sans objet"
    else
        # 2.11.2 : lecture en échec, le marqueur reste (la console termine)
        log_warn "Longhorn non lu / not read ($LH_CRD_ERR) : rebuild non rétabli, marqueur gardé"
    fi

    local uncordon_failed=0
    while IFS= read -r node; do
        log_info "Uncordon: $node"
        if [[ "$DRY_RUN" == "1" ]]; then
            run kubectl --kubeconfig="$KUBECONFIG_PATH" uncordon "$node"
        elif ! kubectl --kubeconfig="$KUBECONFIG_PATH" uncordon "$node" >/dev/null 2>&1; then
            uncordon_failed=$((uncordon_failed + 1))
            log_warn "  → $node : uncordon EN ÉCHEC, les workloads n'y seront pas planifiés"
        fi
    done < <(kc_quiet get nodes -o name 2>/dev/null | sed 's|node/||')

    if (( rebuild_ok == 1 && uncordon_failed == 0 )); then
        emit_event "restore" "done" "Cluster state restored"
        log_ok "Cluster restauré : rebuild ON, nodes uncordoned"
    else
        emit_event "restore" "warn" "restore incomplete (rebuild_ok=$rebuild_ok, uncordon_failed=$uncordon_failed)"
        log_warn "Restauration INCOMPLÈTE — le cluster reste partiellement en mode maintenance"
    fi
}

# =============================================================================
# Step 5: restart VMs (reverse order of shutdown, wait-for-ready between each)
# =============================================================================
step_restart_vms() {
    emit_event "vm-restart" "running" "Restart VMs (groupes parallèles entre eux, séquentiel inverse intra-groupe)"
    log_step "[5/5] Redémarrage VMs (groupes parallèles entre eux, ordre inverse intra-groupe)"

    if [[ "$SKIP_VM_RESTART" == "1" ]]; then
        emit_event "vm-restart" "skipped" "Skipped by user"
        log_warn "Redémarrage VM ignoré (--skip-vm-restart)"
        return 0
    fi

    # Get VMs in REVERSE order — groups with HIGHEST group_priority start
    # FIRST (mirror of shutdown). Within a normal group, REVERSE intra
    # order so the VM that was stopped last comes back up first.
    local halted_vms
    # v1.9.0 : ne relancer QUE les VMs que le shutdown a arrêtées (elles
    # portent l'annotation previous-runStrategy). Les VMs volontairement
    # éteintes avant l'arrêt du cluster restent éteintes. Une VM qui
    # tournait au moment d'une coupure brutale garde de toute façon sa
    # runStrategy et redémarre d'elle-même avec le node.
    halted_vms=$(get_ordered_vms reverse | while IFS='|' read -r ns name intra snap timeout group gprio; do
        [[ -z "$name" ]] && continue
        local rs prev
        rs=$(kc_quiet -n "$ns" get vm "$name" -o jsonpath='{.spec.runStrategy}' 2>/dev/null || echo "")
        prev=$(vm_prev_runstrategy "$ns" "$name")
        if [[ "$rs" == "Halted" && -n "$prev" ]]; then
            echo "$ns|$name|$intra|$snap|$timeout|$group|$gprio"
        fi
    done)
    local total
    total=$(echo "$halted_vms" | grep -c . || true)

    if [[ "$total" -eq 0 ]]; then
        emit_event "vm-restart" "done" "No VMs to restart"
        log_ok "Aucune VM à relancer (aucune annotation de reprise pre-shutdown)"
        return 0
    fi

    log_info "$total VM(s) à démarrer — voir le plan ci-dessous"

    # ---------- Plan preview ----------
    {
        echo "==== Plan de démarrage (ordre inverse) ===="
        local last_gp=""
        echo "$halted_vms" | sort -t'|' -k7,7nr -k6,6 -k3,3nr | \
        while IFS='|' read -r ns name intra snap timeout group gprio; do
            if [[ "$gprio" != "$last_gp" ]]; then
                echo "─── Niveau group_priority=$gprio (groupes en parallèle) ───"
                last_gp="$gprio"
            fi
            if [[ "$group" == "default" ]]; then
                echo "    [default ⚡parallèle] $ns/$name"
            else
                echo "    [$group ▶intra=$intra] $ns/$name"
            fi
        done
        echo "==========================================="
    } >&2

    if [[ "$INTERACTIVE" == "1" ]]; then
        confirm "Démarrer ces $total VMs ?" \
            || { emit_event "vm-restart" "skipped" "operator skip"; return 0; }
    fi

    # v1.9.0 : « nodes Ready » ne veut PAS dire « KubeVirt prêt ».
    # Vécu : virt-api sans endpoint 2 min après Ready -> tous les patchs
    # runStrategy rejetés par le mutating webhook. On sonde le chemin
    # réel (patch --dry-run=server sur la 1re VM du plan) avant de
    # dérouler, puis chaque patch garde un retry en ceinture.
    if [[ "$DRY_RUN" != "1" ]]; then
        local probe_ns probe_name
        IFS='|' read -r probe_ns probe_name _ <<< "$(echo "$halted_vms" | head -n1)"
        log_info "Attente de virt-api (webhook KubeVirt)…"
        local vdeadline=$(( SECONDS + 420 )) vready=0
        while (( SECONDS < vdeadline )); do
            if kc_quiet patch vm "$probe_name" -n "$probe_ns" --type merge \
                 -p '{"metadata":{}}' --dry-run=server >/dev/null 2>&1; then
                vready=1; break
            fi
            emit_event "vm-restart" "progress" "waiting for virt-api webhook"
            log_info "  → virt-api pas encore prêt…"
            sleep 10
        done
        [[ "$vready" == "1" ]] && log_ok "virt-api opérationnel" \
            || log_warn "virt-api toujours indisponible après 420s — tentative quand même"
    fi

    # ---------------------------------------------------------------------------
    # Algorithm (mirror of shutdown):
    #   Outer (SEQUENTIAL): each distinct group_priority level, DESCENDING
    #     Inner (PARALLEL): each group at that level
    #       If group == "default": all VMs in parallel
    #       Else: VMs sequentially in REVERSE intra order, wait-for-ready each
    # ---------------------------------------------------------------------------

    _start_one_sync() {
        local ns="$1" name="$2" timeout="$3"
        local target_rs
        target_rs=$(vm_prev_runstrategy "$ns" "$name")
        # v1.9.0 : sans annotation, la VM n'a pas été arrêtée par le
        # shutdown — on la laisse éteinte (avant : fallback Always qui
        # redémarrait tout).
        if [[ -z "$target_rs" ]]; then
            log_debug "  $ns/$name sans annotation de reprise — laissée arrêtée"
            return 0
        fi
        local attempt patched=0
        for attempt in 1 2 3; do
            if run kubectl --kubeconfig="$KUBECONFIG_PATH" patch vm "$name" -n "$ns" --type merge \
                -p "{\"spec\":{\"runStrategy\":\"${target_rs}\"}}" >/dev/null 2>&1; then
                patched=1; break
            fi
            log_warn "Patch start $ns/$name échoué (essai $attempt/3)"
            sleep 10
        done
        [[ "$patched" == "1" ]] || { log_warn "Échec start $ns/$name"; return 1; }
        if [[ "$target_rs" == "Manual" ]]; then
            local started=0
            for attempt in 1 2 3; do
                vm_start_subresource "$ns" "$name" >/dev/null 2>&1 && { started=1; break; }
                log_warn "Start (Manual) $ns/$name échoué (essai $attempt/3)"
                sleep 10
            done
            [[ "$started" == "1" ]] || { log_warn "Échec start $ns/$name"; return 1; }
        fi
        # Annotation consommée : la retirer pour ne pas polluer le cycle suivant
        run kubectl --kubeconfig="$KUBECONFIG_PATH" annotate vm "$name" -n "$ns" \
            "${ANNOT_PREV_RUNSTRATEGY}-" >/dev/null 2>&1 || true
        [[ "$DRY_RUN" == "1" ]] && return 0
        wait_for_vm_ready "$ns" "$name" "${timeout:-$DEFAULT_READY_TIMEOUT}" \
            || log_warn "VM $ns/$name non Ready dans le délai — on continue"
        return 0
    }

    _process_group() {
        local gname="$1"; shift
        local specs=("$@")    # each: "intra|ns|name|timeout"
        local size=${#specs[@]}
        if [[ "$gname" == "default" ]]; then
            log_info "  [$gname ⚡parallèle] démarrage de $size VM(s) en parallèle"
            # Phase 1: fire all patches in parallel
            local pids=()
            for spec in "${specs[@]}"; do
                IFS='|' read -r _i ns name timeout <<< "$spec"
                log_info "    → fire start $ns/$name"
                _start_one_sync "$ns" "$name" "$timeout" &
                pids+=($!)
            done
            for p in "${pids[@]}"; do wait "$p" || true; done
        else
            log_info "  [$gname ▶séquentiel] $size VM(s) une par une (ordre inverse)"
            # specs already pre-sorted by intra DESC by the outer loop
            for spec in "${specs[@]}"; do
                IFS='|' read -r intra ns name timeout <<< "$spec"
                log_info "    → start $ns/$name (intra=$intra), wait ready…"
                _start_one_sync "$ns" "$name" "$timeout"
            done
        fi
        log_ok "  [$gname] terminé ($size VM(s))"
    }

    # Same accumulation pattern as shutdown — group VMs by (gprio, group)
    declare -A level_groups
    declare -A group_specs
    local ordered_levels=()

    while IFS='|' read -r ns name intra _snap timeout group gprio; do
        [[ -z "$name" ]] && continue
        local key="$gprio|$group"
        if [[ -z "${group_specs[$key]:-}" ]]; then
            group_specs[$key]="${intra}|${ns}|${name}|${timeout}"
            if [[ -z "${level_groups[$gprio]:-}" ]]; then
                level_groups[$gprio]="$group"
                ordered_levels+=("$gprio")
            else
                case $'\t'"${level_groups[$gprio]}"$'\t' in
                    *$'\t'"$group"$'\t'*) ;;
                    *) level_groups[$gprio]="${level_groups[$gprio]}"$'\t'"$group" ;;
                esac
            fi
        else
            group_specs[$key]="${group_specs[$key]}"$'\n'"${intra}|${ns}|${name}|${timeout}"
        fi
    done <<< "$halted_vms"

    # DESCENDING for startup (highest group_priority first — mirror of shutdown)
    IFS=$'\n' read -d '' -r -a ordered_levels < <(printf '%s\n' "${ordered_levels[@]}" | sort -nr | uniq && printf '\0') || true

    local level_idx=0 done_count=0
    for level in "${ordered_levels[@]}"; do
        level_idx=$((level_idx+1))
        local groups_in_level
        IFS=$'\t' read -ra groups_in_level <<< "${level_groups[$level]}"
        log_info "─── Niveau $level_idx (group_priority=$level) — ${#groups_in_level[@]} groupe(s) en parallèle ───"
        emit_event "vm-restart" "progress" "niveau $level_idx (gprio=$level): ${#groups_in_level[@]} groupes"

        local group_pids=()
        for gname in "${groups_in_level[@]}"; do
            local key="$level|$gname"
            local specs_str="${group_specs[$key]}"
            # REVERSE intra order for startup
            mapfile -t specs < <(printf '%s\n' "$specs_str" | sort -t'|' -k1,1nr)
            _process_group "$gname" "${specs[@]}" &
            group_pids+=($!)
            done_count=$((done_count + ${#specs[@]}))
        done
        for p in "${group_pids[@]}"; do wait "$p" || true; done
        log_ok "─── Niveau $level_idx terminé ───"
    done

    emit_event "vm-restart" "done" "$total VMs redémarrées"
    log_ok "$total VM(s) redémarrée(s)"
}

# =============================================================================
# Main
# =============================================================================
log_info "Procédure : power-CP1 → power-rest → wait-Ready → restore → restart-VMs"

step_power_first_cp;          interactive_pause
step_power_rest;              interactive_pause
step_wait_nodes_ready;        interactive_pause
step_restore_cluster_state;   interactive_pause
step_restart_vms

emit_event "complete" "done" "Cluster startup sequence complete"

cat >&2 <<EOF

${C_BOLD}${C_GREEN}╔══════════════════════════════════════════════════════════════╗
║  ✓ STARTUP COMPLETE — cluster: $(printf '%-31s' "$CLUSTER_NAME") ║
╚══════════════════════════════════════════════════════════════╝${C_RESET}

Log: $_log_file

EOF
