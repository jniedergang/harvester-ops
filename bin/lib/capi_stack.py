"""harvester-ops : la pile Cluster API d'un cluster Harvester (v1.48.0).

Harvester 1.9 embarque Rancher Turtles, qui installe lui-même le cœur Cluster
API (`cattle-capi-system`) et gère les certificats de webhook sans
cert-manager. La console ne fait donc que déclarer les fournisseurs
manquants (RKE2 amorçage et plan de contrôle, CAPHV) en objets
`CAPIProvider`, leurs composants venant de ConfigMaps qu'elle crée depuis son
paquet : rien ne descend d'Internet.

Ce module lit l'état de la pile, prépare l'installation, applique les
contournements connus des versions livrées, et sait retirer une ancienne
installation (d'avant Turtles) sans toucher à ce que Turtles a repris.

Voir docs/design/2026-09-25-creation-cluster-capi.md.
"""

import base64
import gzip
import json
import re
import time
from pathlib import Path

from capi_cluster import K_HARVESTERCLUSTER
from capi_services import K_HCP
from kube import KubeError

K_CAPIPROVIDER = "capiproviders.turtles-capi.cattle.io"
K_CLUSTER = "clusters.cluster.x-k8s.io"
K_CLUSTERCLASS = "clusterclasses.cluster.x-k8s.io"
K_CRD = "customresourcedefinitions.apiextensions.k8s.io"

MANAGED = "harvester-ops.io/managed"
# 2.7.1 (revue 2.7.0 m3 ii) : images que la console a chargées elle-même dans
# le containerd des nœuds pour ce fournisseur (`install --push-images`),
# séparées par des virgules ; seules candidates de `uninstall --remove-images`
LOADED_IMAGES = "harvester-ops.io/loaded-images"
# étiquette que clusterctl pose sur les objets d'un fournisseur (déploiement
# et pods vus sur harv1 : `infrastructure-harvester`, `helm`...)
PROVIDER_LABEL = "cluster.x-k8s.io/provider"
SHIM_LABEL = "harvester-ops.io/shim"

# Espaces d'une installation faite par la console avant Turtles.
LEGACY_NAMESPACES = ("capi-system", "capi-kubeadm-bootstrap-system",
                     "capi-kubeadm-control-plane-system", "rke2-bootstrap-system",
                     "rke2-control-plane-system", "caphv-system")
PROVIDER_GROUPS = ("bootstrap.cluster.x-k8s.io", "controlplane.cluster.x-k8s.io",
                   "infrastructure.cluster.x-k8s.io")
TURTLES_OWNED = "objectset.rio.cattle.io/"

# Une ConfigMap ne dépasse pas 1 Mio : au-delà, composants compressés.
CM_LIMIT = 900 * 1024


# ---------------------------------------------------------------------------
# Description des fournisseurs livrés (turtles.json du paquet)
# ---------------------------------------------------------------------------

def load_components(root):
    """Le fichier `turtles.json` et les composants d'un paquet extrait :
    {"providers": [...], "kubernetes_versions": [...], ...}. Chaque
    fournisseur porte ses fichiers `components` et `metadata`."""
    root = Path(root)
    desc = json.loads((root / "turtles.json").read_text())
    for p in desc.get("providers") or []:
        d = root / "turtles" / p["key"]
        p["components_path"] = str(d / "components.yaml")
        p["metadata_path"] = str(d / "metadata.yaml")
        p["image_files"] = [str(root / f) for f in p.get("image_files") or []]
    return desc


# ---------------------------------------------------------------------------
# État
# ---------------------------------------------------------------------------

def _labels(o):
    return (o.get("metadata") or {}).get("labels") or {}


def _is_turtles_owned(o):
    ann = (o.get("metadata") or {}).get("annotations") or {}
    return any(k.startswith(TURTLES_OWNED) for k in ann)


def provider_state(p):
    st = p.get("status") or {}
    spec = p.get("spec") or {}
    conds = {c.get("type"): c.get("status") for c in st.get("conditions") or []}
    return {"name": spec.get("name") or st.get("name"), "type": spec.get("type"),
            "version": st.get("installedVersion") or spec.get("version"),
            "namespace": (p.get("metadata") or {}).get("namespace"),
            "phase": st.get("phase") or "Pending",
            "ready": st.get("phase") == "Ready" and conds.get("Ready") in ("True", None),
            "managed_by_console": _labels(p).get(MANAGED) == "true"}


def stack_status(kube, wanted=()):
    """État de la pile sur le cluster lu par `kube`.

    `wanted` : les fournisseurs attendus ({"name","type","version"}), tirés du
    paquet ; un fournisseur présent dans une autre version est signalé."""
    out = {"turtles": False, "core": None, "providers": [], "missing": [],
           "legacy": False, "legacy_namespaces": [], "shim": {"needed": False, "present": False},
           "ready": False, "harvester_version": None}
    try:
        setting = kube.get("settings.harvesterhci.io", None, "server-version") or {}
        out["harvester_version"] = setting.get("value")
    except KubeError:
        pass
    try:
        providers = kube.list(K_CAPIPROVIDER)
        out["turtles"] = True
    except KubeError:
        providers = []
    states = [provider_state(p) for p in providers]
    out["core"] = next((s for s in states if s["type"] == "core"), None)
    out["providers"] = [s for s in states if s["type"] != "core"]
    out["optional"] = []
    out["differs"] = []
    for w in wanted or []:
        got = next((s for s in out["providers"]
                    if s["name"] == w["name"] and s["type"] == w["type"]), None)
        gap = None
        if got is None or not got["ready"]:
            gap = f"{w['type']}/{w['name']}"
        elif w.get("version") and got["version"] != w["version"]:
            gap = f"{w['type']}/{w['name']} {w['version']} (installed {got['version']})"
            # 2.5.0 (décision 171) : une autre version que le paquet, dite à
            # part ; un plan ne la met jamais à niveau en silence
            out["differs"].append({"provider": f"{w['type']}/{w['name']}",
                                   "installed": got["version"], "bundle": w["version"]})
        if w.get("optional"):
            # v1.52.0 : un fournisseur facultatif (CAAPH, les services) ne
            # bloque pas la création de clusters ; il est dit à part.
            out["optional"].append({"provider": f"{w['type']}/{w['name']}", "version": w.get("version"),
                                    "ready": gap is None, "gap": gap})
        elif gap:
            out["missing"].append(gap)
    if not out["turtles"]:
        out["missing"].insert(0, "turtles")
    elif not (out["core"] and out["core"]["ready"]):
        out["missing"].insert(0, "core/cluster-api")
    managed_ns = {s["namespace"] for s in states}
    try:
        names = {n["metadata"]["name"] for n in kube.list("namespaces")}
    except KubeError:
        names = set()
    out["legacy_namespaces"] = [ns for ns in LEGACY_NAMESPACES if ns in names and ns not in managed_ns]
    out["legacy"] = bool(out["legacy_namespaces"])
    shim = shim_state(kube, wanted)
    out["shim"] = shim
    try:
        found = kube.list(K_CLUSTER)
    except KubeError:
        found = []
    # 2.10.1 : contournement devenu nécessaire après l'installation (lecture)
    out["shim_drift"] = shim_drift(kube, wanted, found, states)
    if shim["needed"] and not shim["present"]:
        out["missing"].append("compatibility/ingress-expose")
    out["contract"] = contract_state(kube, wanted)
    if out["contract"]:
        out["missing"].append("compatibility/contract-label")
    out["ready"] = not out["missing"]
    return out


# ---------------------------------------------------------------------------
# Contournement : l'étiquette de contrat que retire le correctif du fournisseur
# ---------------------------------------------------------------------------

def label_removals(wanted):
    """Les étiquettes que les correctifs (`patches`) du paquet retirent d'une
    CRD : [(crd, étiquette)]."""
    out = []
    for w in wanted or []:
        for p in w.get("patches") or []:
            t = p.get("target") or {}
            if t.get("kind") != "CustomResourceDefinition" or not t.get("name"):
                continue
            for m in re.finditer(r"op:\s*remove\s+path:\s*/metadata/labels/(\S+)", p.get("patch") or ""):
                out.append((t["name"], m.group(1).replace("~1", "/").replace("~0", "~")))
    return out


def contract_state(kube, wanted=()):
    """Turtles applique les composants corrigés, mais son application ne
    retire pas une étiquette déjà posée sur la CRD : vu sur harv1, une
    réinstallation par-dessus une CRD qui l'avait (fournisseur déclaré un
    temps sans le correctif) la laissait, et les machines seraient restées
    « Provisioning ». Rend les étiquettes encore présentes."""
    left = []
    for crd, label in label_removals(wanted):
        try:
            obj = kube.get(K_CRD, None, crd)
        except KubeError:
            obj = None
        if obj is not None and label in _labels(obj):
            left.append({"crd": crd, "label": label})
    return left


# ---------------------------------------------------------------------------
# Contournement : l'adresse de Harvester que lit CAPHV <= v0.10.1
# ---------------------------------------------------------------------------

SHIM_NS, SHIM_NAME = "kube-system", "ingress-expose"


VIP_ANNOTATION = "kube-vip.io/loadbalancerIPs"


def harvester_vip(kube):
    """L'adresse de Harvester (VIP), ou None. Une installation neuve de 1.9
    la porte dans le statut de `kube-system/rke2-traefik` ; un cluster mis à
    jour depuis 1.8 n'a pas ce service et garde `kube-system/ingress-expose`
    (statut et annotation kube-vip : vu sur harvlab2 le 05/11/2026). Le
    service de remplacement de la console n'a que l'annotation."""
    traefik = kube.get("services", SHIM_NS, "rke2-traefik") or {}
    ing = ((traefik.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
    if ing and _usable(ing[0].get("ip")):
        return ing[0]["ip"]
    expose = kube.get("services", SHIM_NS, SHIM_NAME) or {}
    ing = ((expose.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
    if ing and _usable(ing[0].get("ip")):
        return ing[0]["ip"]
    ann = ((expose.get("metadata") or {}).get("annotations") or {}).get(VIP_ANNOTATION) or ""
    first = ann.split(",")[0].strip()
    return first if _usable(first) else None


def _usable(ip):
    """Une VIP en DHCP porte `0.0.0.0` dans l'annotation kube-vip tant
    qu'elle n'a pas de bail : ce n'est pas une adresse joignable."""
    return bool(ip) and ip not in ("0.0.0.0", "::")


def shim_state(kube, wanted=()):
    """CAPHV <= v0.10.1 lit l'adresse de Harvester dans l'annotation
    `kube-vip.io/loadbalancerIPs` du service `kube-system/ingress-expose`.
    Harvester 1.9 a retiré ce service (l'adresse est portée par
    `kube-system/rke2-traefik`) : sans lui, CAPHV échoue en boucle et le
    répartiteur de l'API du cluster créé ne reçoit jamais sa machine (vu sur
    harv1 le 25/09/2026)."""
    needed_by = [w for w in wanted or [] if "ingress-expose" in (w.get("workarounds") or [])]
    svc = kube.get("services", SHIM_NS, SHIM_NAME)
    vip = harvester_vip(kube) if svc is None else None
    present = svc is not None
    ours = present and _labels(svc).get(SHIM_LABEL) == "caphv-ingress-expose"
    return {"needed": bool(needed_by) and (not present or ours),
            "present": present, "ours": ours, "vip": vip}


def _foreign_managers(svc):
    """Gestionnaires `managedFields` du service autres que la console, hors
    sous-ressource `status` (kube-vip y écrit l'adresse). Un `ingress-expose`
    reposé par Harvester par-dessus notre service garde notre étiquette mais
    porte son propre gestionnaire. Lu avec `--show-managed-fields` : kubectl
    l'omet sinon et la règle ne voyait rien (vu sur harv1 le 27/11/2026)."""
    out = []
    for m in ((svc or {}).get("metadata") or {}).get("managedFields") or []:
        if m.get("subresource") == "status" or m.get("manager") in (None, "", "harvester-ops"):
            continue
        if _annotations_only(m.get("fieldsV1")):
            continue
        out.append(m["manager"])
    return sorted(set(out))


def _annotations_only(fields):
    """Vrai si une entrée managedFields ne possède que des annotations : vu
    sur harv1 (1.9.1) le 27/11/2026, kube-ovn-controller annote tout service
    à adresse de cluster (`ovn.kubernetes.io/vpc`) et kube-vip pose
    `kube-vip.io/vipHost` ; ils ne reprennent pas le service. Entrée sans
    `fieldsV1` lue : comptée comme une reprise (prudence)."""
    if not isinstance(fields, dict) or not fields:
        return False
    md = fields.get("f:metadata")
    return set(fields) == {"f:metadata"} and isinstance(md, dict) and set(md) == {"f:annotations"}


def _caphv_clusters(clusters):
    """`ns/nom` des clusters Cluster API servis par CAPHV (infrastructure
    HarvesterCluster, ou sans infrastructure lue) ; jamais `fleet-local/local`
    (le cluster de Rancher)."""
    out = []
    for c in clusters or []:
        md = c.get("metadata") or {}
        ref = (c.get("spec") or {}).get("infrastructureRef") or {}
        if (md.get("namespace"), md.get("name")) == ("fleet-local", "local"):
            continue
        if ref.get("kind") and ref["kind"] != "HarvesterCluster":
            continue
        out.append(f"{md.get('namespace')}/{md.get('name')}")
    return sorted(out)


def shim_drift(kube, wanted=(), clusters=(), states=None):
    """2.10.1 (point 321 B) : le service de remplacement est-il nécessaire
    MAINTENANT, pour le CAPHV installé, et pas seulement à l'installation ?
    Une mise à jour en 1.9.1 d'un cluster venu de 1.8 peut retirer
    `ingress-expose` après la pose de la pile : CAPHV v0.10.1 échoue alors en
    boucle (« problem in getting the ingress-expose service »).

    `wanted` : fournisseurs du paquet (leurs `workarounds`) ; seul compte un
    fournisseur installé dans la version du paquet qui porte le
    contournement. `clusters` : objets Cluster lus. Lecture seule : la
    réparation est l'action `repair-shim` (jamais une tâche de fond).
    `states` : états des fournisseurs déjà lus (stack_status), sinon relus.
    Rend {needed, present, ours, foreign, managers, vip, repair,
    clusters_at_risk}."""
    providers = states
    if providers is None:
        try:
            providers = [provider_state(p) for p in kube.list(K_CAPIPROVIDER)]
        except KubeError:
            providers = []
    needed_by = [w for w in wanted or [] if "ingress-expose" in (w.get("workarounds") or [])
                 and any(p["name"] == w["name"] and p["type"] == w["type"] and p["version"] == w.get("version")
                         for p in providers)]
    svc = kube.get("services", SHIM_NS, SHIM_NAME, managed_fields=True)
    present = svc is not None
    ours = present and _labels(svc).get(SHIM_LABEL) == "caphv-ingress-expose"
    managers = _foreign_managers(svc) if ours else []
    foreign = bool(managers)
    needed = bool(needed_by) and (not present or ours) and not foreign
    vip = harvester_vip(kube) if needed and not present else None
    return {"needed": needed, "present": present, "ours": ours, "foreign": foreign, "managers": managers,
            "vip": vip, "repair": needed and not present and bool(vip),
            "clusters_at_risk": _caphv_clusters(clusters) if needed and not present else []}


def _provider_states(kube):
    try:
        return [provider_state(p) for p in kube.list(K_CAPIPROVIDER)]
    except KubeError:
        return []


def repair_shim(kube, wanted, step):
    """Action `repair-shim` : repose le service de remplacement quand
    `shim_drift` le dit nécessaire et absent. Refus (RuntimeError) : service
    reposé par un autre gestionnaire (`ingress-expose-foreign`, jamais
    réparé d'office), VIP introuvable. Rend l'état relu."""
    try:
        found = kube.list(K_CLUSTER)
    except KubeError:
        found = []
    d = shim_drift(kube, wanted, found)
    if d["foreign"]:
        raise RuntimeError("ingress-expose-foreign: kube-system/ingress-expose is also managed by "
                           + ", ".join(d["managers"]) + "; the console does not overwrite it")
    if not d["needed"] or d["present"]:
        step("compatibility", "done", "nothing to repair: " + (
            "the compatibility service is present" if d["present"] and d["ours"] else
            "Harvester has its own ingress-expose" if d["present"] else
            "no installed provider needs ingress-expose"))
        return d
    # 2.11.2 (point 368) : même règle que la garde, sur le contrôleur en marche
    caphv = next((p for p in (_provider_states(kube)) if (p["type"], p["name"]) == CAPHV), None) or {}
    image, why = caphv_running_image(kube, caphv.get("namespace") or "caphv-system")
    if caphv_shim_verdict(image, caphv.get("version")) != "needs-shim":
        raise RuntimeError(f"caphv-version: the running CAPHV ({image or why or 'unknown image'}) is not a "
                           f"release known to read ingress-expose ({', '.join(CAPHV_SHIM_RELEASES)}); the "
                           "console does not recreate it")
    if not d["vip"]:
        raise RuntimeError("cannot find the Harvester VIP (services kube-system/rke2-traefik "
                           "and ingress-expose have no address)")
    posed = _pose_shim(kube, d["vip"])
    msg = (f"ingress-expose recreated for CAPHV (VIP {d['vip']})" if posed else
           f"ingress-expose already posed by the console (VIP {d['vip']})")
    if d["clusters_at_risk"]:
        msg += "; clusters served again: " + ", ".join(d["clusters_at_risk"])
    step("compatibility", "done", msg)
    return shim_drift(kube, wanted, found)


def _pose_shim(kube, vip):
    """Pose le service de remplacement (2.10.1, relecture I-3) : jamais
    pendant une mise à jour de Harvester (`upgrade-running`), création seule
    (un service apparu entre la lecture et l'écriture n'est jamais écrasé :
    `ingress-expose-appeared`), gestionnaire `harvester-ops`. Rend True si
    le service a été créé, False s'il existait déjà et qu'il est le nôtre
    (étiquette SHIM_LABEL, aucun autre gestionnaire : pose idempotente).
    Harvester 1.9.x supprime `ingress-expose` à chaque démarrage de son
    contrôleur rancher quand `rke2-traefik` existe
    (pkg/controller/master/rancher/register.go, registerExposeService ->
    cleanupIngressExpose, v1.9.0 et v1.9.1 ; vu sur harv1 le 27/11/2026) :
    le constat revient après chaque redémarrage, la pose reste un geste."""
    import hv_upgrade
    busy = hv_upgrade.running(kube.list(hv_upgrade.K_UPGRADE, hv_upgrade.NS))   # missing_ok par défaut
    if busy:
        raise RuntimeError(f"upgrade-running: {busy}: Harvester is upgrading; repair the address "
                           "for CAPHV once the upgrade is over")
    try:
        kube.create(shim_manifest(vip), field_manager="harvester-ops")
    except KubeError as e:
        if "AlreadyExists" not in str(e) and "already exists" not in str(e):
            raise
        # revue 2.11.0 I-1 : la garde et l'installation peuvent poser le même
        # service en même temps ; le nôtre (étiquette, aucun autre
        # gestionnaire) est accepté tel quel, tout autre n'est pas écrasé
        svc = kube.get("services", SHIM_NS, SHIM_NAME, managed_fields=True)
        if svc is not None and _labels(svc).get(SHIM_LABEL) == "caphv-ingress-expose" \
                and not _foreign_managers(svc):
            return False
        raise RuntimeError("ingress-expose-appeared: kube-system/ingress-expose was created "
                           "meanwhile; the console does not overwrite it") from None
    return True


# ---------------------------------------------------------------------------
# 2.11.0 (point 330 B) : garde automatique du service de remplacement
# ---------------------------------------------------------------------------

# Première version stable de CAPHV qui lit l'adresse sur le statut de
# `ingress-expose` puis de `rke2-traefik` (PR harvester/cluster-api-provider-
# harvester#276, issue harvester/harvester#11863). Notre service n'a pas
# d'adresse dans son statut : il casse cette version tant qu'il existe.
CAPHV_SHIM_FREE = (1, 10, 0)
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")


def _stable_version(v):
    """(majeur, mineur, correctif) d'une version stable `vX.Y.Z`, None pour
    une préversion (`-rc1`) ou une chaîne illisible."""
    m = _SEMVER_RE.match(str(v or "").strip())
    if not m or m.group(4):
        return None
    return tuple(int(x) for x in m.group(1, 2, 3))


def caphv_reads_traefik(version):
    """Vrai si le CAPHV installé (version stable) n'a plus besoin du service."""
    v = _stable_version(version)
    return v is not None and v >= CAPHV_SHIM_FREE


# 2.11.2 (point 368) : la garde décide d'abord sur l'image du contrôleur
# CAPHV EN MARCHE, pas sur l'objet fournisseur. Vu sur harv1 le 03/12/2026 :
# le banc CAPHV posait un build de développement (image
# `localhost/caphv:<tag>`) sous un objet fournisseur resté en v0.10.1, puis
# sous une fausse version `v0.10.NNN` ; la garde a recréé le faux service,
# qui casse toute version qui lit le statut d'ingress-expose. Règle :
# - recréer seulement pour une version publiée connue EXACTEMENT, lue sur
#   l'étiquette de l'image en marche (CAPHV_SHIM_RELEASES ; un miroir de
#   registre est accepté, jamais un registre local : premier composant
#   `localhost`, `localhost:<port>`, `127.*` ou `[::1]`) ;
# - rien tant que l'image en marche n'est pas lue (déploiement en cours de
#   déroulement, plusieurs images, déploiement introuvable ou illisible) :
#   l'objet fournisseur n'est jamais lu à sa place (revue 2.11.2 M-1) ;
# - retirer NOTRE service (étiquette, aucun autre gestionnaire, uid en
#   précondition) quand la version en marche est plus récente que v0.10.1 :
#   étiquette de l'image si elle est une version, sinon (étiquette `latest`,
#   `all1`, empreinte seule) version de l'objet fournisseur ; une
#   préversion (v1.10.0-test.N) compte pour sa version ;
# - sinon (étiquette illisible et objet fournisseur sans version) : rien.
CAPHV_SHIM_RELEASES = ("v0.10.1",)
CAPHV_LAST_SHIM = (0, 10, 1)
CAPHV_IMAGE_NAME = "cluster-api-provider-harvester"
CAPHV_DEPLOY_SELECTOR = "cluster.x-k8s.io/provider=infrastructure-harvester"
_ANY_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _image_parts(image):
    """(dépôt, étiquette) d'une référence d'image ; l'empreinte (`@sha256:`)
    est retirée, l'étiquette vaut "" quand il n'y en a pas."""
    ref = str(image or "").strip().split("@", 1)[0]
    slash = ref.rfind("/")
    colon = ref.rfind(":")
    if colon > slash:
        return ref[:colon], ref[colon + 1:]
    return ref, ""


def _local_registry(repo):
    """Vrai si le premier composant du dépôt désigne un registre local
    (`localhost`, `localhost:5000`, `127.0.0.1:5000`, `[::1]:5000`) : une
    image construite ou poussée sur la machine n'est jamais une version
    publiée, quelle que soit son étiquette."""
    if "/" not in repo:
        return False
    host = repo.split("/", 1)[0].lower()
    return (host == "localhost" or host.startswith("localhost:") or host.startswith("127.")
            or host == "[::1]" or host.startswith("[::1]:"))


def _any_version(v):
    """(majeur, mineur, correctif) d'une version, préversion comprise
    (`v1.10.0-test.3` -> (1, 10, 0)), None pour une chaîne illisible."""
    m = _ANY_VERSION_RE.match(str(v or "").strip())
    return tuple(int(x) for x in m.group(1, 2, 3)) if m else None


def caphv_running_image(kube, namespace="caphv-system"):
    """(image, raison) du contrôleur CAPHV en marche : déploiement du
    namespace à l'étiquette `cluster.x-k8s.io/provider=infrastructure-
    harvester`, conteneur `manager` (ou le seul). (None, raison) : aucun
    déploiement, plusieurs images, déploiement en cours de déroulement,
    lecture refusée."""
    try:
        deps = kube.list("deployments.apps", namespace, selector=CAPHV_DEPLOY_SELECTOR)
    except KubeError:
        return None, "caphv-deployment-unreadable"
    deps = [d for d in deps if _labels(d).get("cluster.x-k8s.io/provider") == "infrastructure-harvester"]
    images = set()
    for d in deps:
        md, spec, st = d.get("metadata") or {}, d.get("spec") or {}, d.get("status") or {}
        want = spec.get("replicas", 1)
        if (st.get("observedGeneration") is not None and md.get("generation") is not None
                and st["observedGeneration"] < md["generation"]) or st.get("updatedReplicas", want) != want:
            return None, "caphv-rolling-out"
        ctrs = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        mgr = [c for c in ctrs if c.get("name") == "manager"] or (ctrs if len(ctrs) == 1 else [])
        images.update(c.get("image") for c in mgr if c.get("image"))
    if not images:
        return None, "caphv-deployment-not-found"
    if len(images) > 1:
        return None, "caphv-several-images"
    return images.pop(), None


def caphv_shim_verdict(image, provider_version):
    """Ce que la version de CAPHV en marche demande : `needs-shim` (version
    publiée connue exactement, lue sur l'image), `reads-traefik` (plus
    récente que v0.10.1 : notre service la casse) ou `unknown`. Sans image
    lue : `unknown`, la version de l'objet fournisseur ne sert qu'à dater
    une image dont l'étiquette n'est pas une version."""
    if not image:
        return "unknown"
    repo, tag = _image_parts(image)
    official = repo.rsplit("/", 1)[-1] == CAPHV_IMAGE_NAME and not _local_registry(repo)
    if official and tag in CAPHV_SHIM_RELEASES:
        return "needs-shim"
    v = _any_version(tag)
    if v is None:
        v = _any_version(provider_version)
    if v is not None and v > CAPHV_LAST_SHIM:
        return "reads-traefik"
    return "unknown"


def shim_guard_plan(kube, wanted=()):
    """Ce que la garde automatique ferait sur ce cluster, en lecture seule :
    {"action": "repair" | "remove" | None, "reason", "caphv", "vip",
    "clusters"}.

    2.11.2 : la version en marche est lue d'abord sur l'image du contrôleur
    (caphv_running_image, caphv_shim_verdict) ; tant qu'elle n'est pas lue
    (déroulement, plusieurs images, déploiement introuvable ou illisible),
    rien n'est fait, quelle que soit la version de l'objet fournisseur.
    - `remove` : CAPHV en marche plus récent que v0.10.1, et le service de
      la console encore là (étiquette SHIM_LABEL, aucun autre gestionnaire).
    - `repair` : image en marche d'une version publiée connue exactement
      (v0.10.1), `shim_drift` dit la pose possible (CAPHV du paquet qui porte
      le contournement, service absent, VIP connue) et aucune mise à jour de
      Harvester n'est en cours. Décision 361 B : la pile CAPHV installée
      suffit, même sans cluster enfant (le premier cluster en a besoin pour
      finir sa création) ; `clusters` ne sert qu'au message.
    Raisons sans action : `no-caphv`, `foreign`, `present`, `not-needed`,
    `no-vip`, `upgrade-running`, et (2.11.2) `caphv-version-unknown`,
    `caphv-rolling-out`, `caphv-several-images`, `caphv-deployment-not-found`,
    `caphv-deployment-unreadable`."""
    import hv_upgrade
    try:
        states = [provider_state(p) for p in kube.list(K_CAPIPROVIDER)]
    except KubeError:
        states = []
    caphv = next((s for s in states if (s["type"], s["name"]) == CAPHV), None)
    out = {"action": None, "reason": "no-caphv", "caphv": (caphv or {}).get("version"), "vip": None,
           "clusters": [], "caphv_image": None}
    if caphv is None:
        return out
    # 2.11.2 (point 368) : l'image en marche d'abord, l'objet fournisseur ensuite
    image, why = caphv_running_image(kube, caphv.get("namespace") or "caphv-system")
    out["caphv_image"] = image
    # revue M-1 : sans image lue (why), le verdict est `unknown` et la raison
    # est celle de la lecture ; l'objet fournisseur ne décide jamais seul
    verdict = caphv_shim_verdict(image, caphv["version"])
    if verdict == "unknown":
        out["reason"] = why or "caphv-version-unknown"
        return out
    if verdict == "reads-traefik":
        svc = kube.get("services", SHIM_NS, SHIM_NAME, managed_fields=True)
        ours = svc is not None and _labels(svc).get(SHIM_LABEL) == "caphv-ingress-expose"
        if not ours:
            out["reason"] = "not-needed"
        elif _foreign_managers(svc):
            out["reason"] = "foreign"
        else:
            out.update(action="remove", reason="caphv-reads-traefik")
        return out
    try:
        found = kube.list(K_CLUSTER)
    except KubeError:
        found = []
    d = shim_drift(kube, wanted, found, states)
    out["vip"], out["clusters"] = d["vip"], d["clusters_at_risk"]
    if d["foreign"]:
        out["reason"] = "foreign"
    elif d["present"]:
        out["reason"] = "present"
    elif not d["needed"]:
        out["reason"] = "not-needed"
    elif not d["vip"]:
        out["reason"] = "no-vip"
    elif hv_upgrade.running(kube.list(hv_upgrade.K_UPGRADE, hv_upgrade.NS)):
        out["reason"] = "upgrade-running"
    else:
        out.update(action="repair", reason="removed-by-harvester")
    return out


def remove_shim(kube, step):
    """Retire le service de remplacement de la console, relu juste avant :
    seulement s'il porte notre étiquette et aucun autre gestionnaire (un
    `ingress-expose` reposé par Harvester n'est jamais supprimé)."""
    svc = kube.get("services", SHIM_NS, SHIM_NAME, managed_fields=True)
    if svc is None or _labels(svc).get(SHIM_LABEL) != "caphv-ingress-expose":
        step("compatibility", "done", "nothing to remove: kube-system/ingress-expose is not the console's")
        return False
    managers = _foreign_managers(svc)
    if managers:
        raise RuntimeError("ingress-expose-foreign: kube-system/ingress-expose is also managed by "
                           + ", ".join(managers) + "; the console does not delete it")
    uid = (svc.get("metadata") or {}).get("uid")
    if not uid:
        raise RuntimeError("ingress-expose has no uid: the console does not delete an object it cannot pin")
    try:
        # revue 2.11.0 M-1 : précondition sur l'uid lu juste avant ; un
        # service remplacé entre-temps (Harvester, autre outil) reste en place
        kube.delete("services", SHIM_NS, SHIM_NAME, uid=uid)
    except KubeError as e:
        if _gone(e):
            pass
        elif "Precondition failed" in str(e) or "Conflict" in str(e):
            step("compatibility", "done", "nothing removed: kube-system/ingress-expose changed meanwhile "
                                          "(read again at the next pass)")
            return False
        else:
            raise
    step("compatibility", "done", "ingress-expose of the console removed: the installed CAPHV reads the "
                                  "Harvester address on rke2-traefik")
    return True


def shim_guard(kube, wanted, step, dry_run=False):
    """Garde automatique (action `capi-shim-auto-repair:` ou
    `capi-shim-auto-remove:`) : relit le plan et l'applique. `dry_run` :
    rien n'est écrit. Rend le plan relu."""
    plan = shim_guard_plan(kube, wanted)
    if dry_run or plan["action"] is None:
        step("compatibility", "done", f"no change ({plan['reason']})" if plan["action"] is None
             else f"would {plan['action']} kube-system/ingress-expose ({plan['reason']})")
        return plan
    if plan["action"] == "remove":
        remove_shim(kube, step)
        return plan
    if _pose_shim(kube, plan["vip"]):           # refuse aussi une mise à jour démarrée entre-temps
        served = (f"clusters served again: {', '.join(plan['clusters'])}" if plan["clusters"]
                  else "no CAPHV cluster yet")
        step("compatibility", "done", f"ingress-expose recreated automatically after Harvester removed it "
                                      f"(VIP {plan['vip']}); {served}")
    else:
        step("compatibility", "done", f"ingress-expose already posed by the console meanwhile (VIP {plan['vip']})")
    return plan


def shim_manifest(vip):
    return {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {
            "name": SHIM_NAME, "namespace": SHIM_NS,
            "labels": {SHIM_LABEL: "caphv-ingress-expose", MANAGED: "true"},
            "annotations": {
                "kube-vip.io/loadbalancerIPs": vip,
                "harvester-ops.io/why": ("CAPHV <= v0.10.1 reads the Harvester VIP here; Harvester 1.9 "
                                         "deletes it whenever its controller starts with rke2-traefik"),
            },
        },
        "spec": {"type": "ClusterIP", "clusterIP": "None",
                 "ports": [{"name": "https", "port": 443}]},
    }


# ---------------------------------------------------------------------------
# Installation par Turtles
# ---------------------------------------------------------------------------

def configmap_manifest(p):
    """Les composants d'un fournisseur, lus par Turtles (`fetchConfig.selector`)."""
    components = Path(p["components_path"]).read_bytes()
    metadata = Path(p["metadata_path"]).read_text()
    cm = {
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": p["version"], "namespace": p["namespace"],
                     "labels": {"provider.cluster.x-k8s.io/name": p["name"],
                                "provider.cluster.x-k8s.io/type": p["type"],
                                "provider.cluster.x-k8s.io/version": p["version"],
                                MANAGED: "true"}},
        "data": {"metadata": metadata},
    }
    if len(components) > CM_LIMIT:
        cm["metadata"]["annotations"] = {"provider.cluster.x-k8s.io/compressed": "true"}
        cm["binaryData"] = {"components": base64.b64encode(gzip.compress(components)).decode()}
    else:
        cm["data"]["components"] = components.decode()
    return cm


def loaded_images(o):
    """Images inscrites comme chargées par la console sur un CAPIProvider
    (LOADED_IMAGES), [] sans inscription (pile posée avant la 2.7.1)."""
    ann = ((o or {}).get("metadata") or {}).get("annotations") or {}
    return [i for i in (ann.get(LOADED_IMAGES) or "").split(",") if i]


def normalise_image(ref):
    """Référence d'image comparable : `docker.io/` et `library/` implicites,
    `:latest` quand ni étiquette ni empreinte (règles de containerd)."""
    ref = (ref or "").strip()
    name, at, digest = ref.partition("@")
    first = name.split("/", 1)[0]
    if "/" not in name or not ("." in first or ":" in first or first == "localhost"):
        name = "docker.io/" + name
    host, _, path = name.partition("/")
    if host == "docker.io" and "/" not in path:
        path = "library/" + path
    if not at and ":" not in path.rsplit("/", 1)[-1]:
        path += ":latest"
    return f"{host}/{path}{at}{digest}"


def provider_manifest(p, loaded=None):
    spec = {"name": p["name"], "type": p["type"], "version": p["version"],
            "fetchConfig": {"selector": {"matchLabels": {
                "provider.cluster.x-k8s.io/name": p["name"],
                "provider.cluster.x-k8s.io/type": p["type"]}}}}
    if p.get("patches"):
        spec["patches"] = p["patches"]
    md = {"name": p["key"], "namespace": p["namespace"], "labels": {MANAGED: "true"}}
    if loaded:
        md["annotations"] = {LOADED_IMAGES: ",".join(loaded)}
    return {"apiVersion": "turtles-capi.cattle.io/v1alpha1", "kind": "CAPIProvider",
            "metadata": md, "spec": spec}


def install(kube, desc, step, wait=True, timeout=300, now=time.time, sleep=time.sleep, pushed=False):
    """Déclare les fournisseurs du paquet et attend qu'ils soient prêts.
    Idempotent : relancé sur une pile prête, il ne change rien. `pushed`
    (2.7.1) : les images du paquet viennent d'être chargées sur les nœuds,
    inscrites sur chaque fournisseur (LOADED_IMAGES) ; sinon l'inscription
    déjà présente est reprise (l'application côté serveur retirerait une
    annotation absente du manifeste)."""
    providers = desc.get("providers") or []
    status = stack_status(kube, providers)
    if not status["turtles"] or not (status["core"] and status["core"]["ready"]):
        raise RuntimeError("Rancher Turtles and its Cluster API core are required "
                           "(Harvester 1.9 or later); none is ready on this cluster")
    for p in providers:
        step("providers", "running", f"{p['type']}/{p['name']} {p['version']}")
        kube.apply([{"apiVersion": "v1", "kind": "Namespace",
                     "metadata": {"name": p["namespace"]}}])
        kube.apply([configmap_manifest(p)])
        if pushed and p.get("image_files"):
            loaded = list(p.get("images") or [])
        else:
            loaded = loaded_images(kube.get(K_CAPIPROVIDER, p["namespace"], p["key"]))
        kube.apply([provider_manifest(p, loaded)])
    if wait:
        deadline = now() + timeout
        pending = {p["key"] for p in providers}
        while pending:
            for p in providers:
                if p["key"] not in pending:
                    continue
                obj = kube.get(K_CAPIPROVIDER, p["namespace"], p["key"]) or {}
                st = provider_state(obj)
                if st["ready"] and st["version"] == p["version"] and _available(kube, p["namespace"]):
                    pending.discard(p["key"])
                    step("providers", "running", f"{p['type']}/{p['name']} {p['version']} ready")
            if pending and now() > deadline:
                raise RuntimeError("providers not ready in time: " + ", ".join(sorted(pending)))
            if pending:
                sleep(5)
    shim = shim_state(kube, providers)
    if shim["needed"] and not shim["present"]:
        if not shim["vip"]:
            raise RuntimeError("cannot find the Harvester VIP (services kube-system/rke2-traefik "
                               "and ingress-expose have no address)")
        if _pose_shim(kube, shim["vip"]):
            step("compatibility", "done", f"ingress-expose recreated for CAPHV (VIP {shim['vip']})")
        else:
            step("compatibility", "done", f"ingress-expose already posed by the console (VIP {shim['vip']})")
    for left in contract_state(kube, providers):
        kube.patch(K_CRD, None, left["crd"], {"metadata": {"labels": {left["label"]: None}}})
        step("compatibility", "done", f"label {left['label']} removed from {left['crd']}")
    step("providers", "done", "Cluster API providers ready")
    return stack_status(kube, providers)


def _available(kube, ns):
    try:
        deps = kube.list("deployments", ns)
    except KubeError:
        return False
    if not deps:
        return False
    for d in deps:
        st = d.get("status") or {}
        want = (d.get("spec") or {}).get("replicas", 1)
        if (st.get("availableReplicas") or 0) < want:
            return False
    return True


# ---------------------------------------------------------------------------
# Retrait d'une installation d'avant Turtles
# ---------------------------------------------------------------------------

def legacy_plan(kube):
    """Ce qu'une ancienne installation a laissé, dans l'ordre de retrait.

    Jamais : une CRD reprise par Turtles (annotations objectset), le cœur de
    Turtles, un espace qui porte un `CAPIProvider`. Refuse (lève) s'il existe
    un cluster Cluster API autre que `fleet-local/local` : ses objets
    dépendent peut-être de ces fournisseurs."""
    status = stack_status(kube)
    legacy_ns = set(status["legacy_namespaces"])
    if not legacy_ns:
        return []
    clusters = [f"{c['metadata']['namespace']}/{c['metadata']['name']}"
                for c in kube.list(K_CLUSTER)]
    others = [c for c in clusters if c != "fleet-local/local"]
    if others:
        raise RuntimeError("clusters still exist: " + ", ".join(sorted(others)))
    plan = []
    # ClusterClass dont les gabarits relèvent des anciens fournisseurs
    for cc in kube.list(K_CLUSTERCLASS):
        md = cc["metadata"]
        if _labels(cc).get(MANAGED) != "true":
            plan.append((K_CLUSTERCLASS, md["namespace"], md["name"]))
    for kind in ("validatingwebhookconfigurations", "mutatingwebhookconfigurations"):
        for w in kube.list(kind):
            svc_ns = {((h.get("clientConfig") or {}).get("service") or {}).get("namespace")
                      for h in w.get("webhooks") or []}
            if svc_ns & legacy_ns:
                plan.append((kind, None, w["metadata"]["name"]))
    for ns in sorted(legacy_ns):
        plan.append(("namespaces", None, ns))
    for crd in kube.list(K_CRD):
        name = crd["metadata"]["name"]
        if not name.endswith(PROVIDER_GROUPS) or _is_turtles_owned(crd):
            continue
        svc = ((((crd.get("spec") or {}).get("conversion") or {}).get("webhook") or {})
               .get("clientConfig") or {}).get("service") or {}
        if svc.get("namespace") in legacy_ns or not svc:
            plan.append((K_CRD, None, name))
    bindings = kube.list("clusterrolebindings")
    roles_used = {}
    for b in bindings:
        roles_used.setdefault(b["roleRef"]["name"], []).append(b)
    for b in bindings:
        subs = [s for s in b.get("subjects") or [] if s.get("kind") == "ServiceAccount"]
        if subs and all(s.get("namespace") in legacy_ns for s in subs):
            plan.append(("clusterrolebindings", None, b["metadata"]["name"]))
            role = b["roleRef"]["name"]
            if all(x is b for x in roles_used.get(role, [])):
                plan.append(("clusterroles", None, role))
    return plan


def cleanup_legacy(kube, step, dry_run=False):
    plan = legacy_plan(kube)
    if not plan:
        step("legacy", "done", "no legacy installation")
        return plan
    for kind, ns, name in plan:
        label = f"{kind.split('.')[0]} {ns + '/' if ns else ''}{name}"
        if dry_run:
            step("legacy", "running", f"would delete {label}")
            continue
        try:
            kube.delete(kind, ns, name)
            step("legacy", "running", f"deleted {label}")
        except KubeError as e:
            if "NotFound" not in str(e) and "not found" not in str(e):
                raise
    step("legacy", "done", f"{len(plan)} legacy object(s) {'to remove' if dry_run else 'removed'}")
    return plan


# ---------------------------------------------------------------------------
# Retrait de la pile Turtles (2.7.0, décisions 178 et 215)
# ---------------------------------------------------------------------------

# Ordre de retrait : les services (CAAPH) avant l'infrastructure (CAPHV),
# puis le plan de contrôle et l'amorçage RKE2. Un fournisseur étiqueté d'un
# autre genre vient après, dans l'ordre de la liste.
UNINSTALL_ORDER = (("addon", "helm"), ("infrastructure", "harvester"),
                   ("controlPlane", "rke2"), ("bootstrap", "rke2"))
CAAPH = ("addon", "helm")
CAPHV = ("infrastructure", "harvester")
# Le cluster local de Rancher, que legacy_plan écarte déjà : il ne relève
# pas des fournisseurs de la console.
RANCHER_LOCAL = "fleet-local/local"


def _finding(code, level="block", **facts):
    return {"code": code, "level": level, "facts": facts}


def _rank(p):
    key = (p["type"], p["name"])
    return UNINSTALL_ORDER.index(key) if key in UNINSTALL_ORDER else len(UNINSTALL_ORDER)


# Charges de travail dont les images sont relues avant `--remove-images`, et
# le chemin de leur spec de pod.
_IMAGE_USERS = (("pods", ()), ("deployments", ("template",)), ("statefulsets", ("template",)),
                ("daemonsets", ("template",)), ("cronjobs", ("jobTemplate", "spec", "template")))


def _pod_spec_images(o, path):
    spec = o.get("spec") or {}
    for key in path:
        spec = spec.get(key) or {}
    if path:                                   # gabarit : sa propre spec
        spec = spec.get("spec") or {}
    return [c.get("image") for k in ("containers", "initContainers", "ephemeralContainers")
            for c in spec.get(k) or [] if c.get("image")]


def images_in_use(kube, images, own_namespaces):
    """[{image, used_by}] : les images de `images` qu'emploie une pod ou un
    gabarit de pod (déploiement, statefulset, daemonset, cronjob) de tout le
    cluster, hors les objets du fournisseur lui-même (namespace d'un
    fournisseur retiré ET étiquette PROVIDER_LABEL). Lecture en échec :
    KubeError, le retrait ne part pas."""
    wanted = {normalise_image(i): i for i in images}
    used = {}
    for kind, path in _IMAGE_USERS:
        for o in kube.list(kind):
            md = o.get("metadata") or {}
            if md.get("namespace") in own_namespaces and PROVIDER_LABEL in (md.get("labels") or {}):
                continue
            for img in _pod_spec_images(o, path):
                hit = wanted.get(normalise_image(img))
                ref = f"{kind[:-1]} {md.get('namespace')}/{md.get('name')}"
                if hit and ref not in used.setdefault(hit, []):
                    used[hit].append(ref)
    return [{"image": i, "used_by": used[i]} for i in images if used.get(i)]


def uninstall_plan(kube, running=None, remove_images=False):
    """Ce que le retrait de la pile Turtles supprimerait, et ses refus.

    Seuls les `CAPIProvider` étiquetés `harvester-ops.io/managed: "true"`
    (posés par `provider_manifest`) partent ; jamais le cœur ni Turtles,
    qui sont à Harvester. Turtles ne refuse aucune suppression (essai 6 de
    la 2.7.0, même celle du cœur avec un cluster enfant présent) : la
    console refuse elle-même. `running` : {"run", "plan"} d'un déroulé qui
    tient ce cluster, ou None. Rend {"providers", "configmaps", "shim",
    "images", "images_in_use", "refusals", "kept", "blocked"} ; les CRD et
    les namespaces restent toujours. 2.7.1 : `images` = celles que la
    console a chargées pour les fournisseurs retirés (LOADED_IMAGES), jamais
    toutes celles de leurs namespaces ; `remove_images` refuse
    (`capi-images-in-use`) si une autre charge de travail en emploie une."""
    objs = kube.list(K_CAPIPROVIDER, missing_ok=False)     # sans Turtles : KubeError
    providers, kept = [], [{"provider": "turtles", "namespace": None, "reason": "turtles"}]
    loaded = {}
    for o in objs:
        st = provider_state(o)
        ref = {"key": o["metadata"]["name"], "namespace": st["namespace"], "type": st["type"],
               "name": st["name"], "version": st["version"]}
        if st["type"] == "core":
            kept.append({"provider": f"core/{st['name']}", "namespace": st["namespace"], "reason": "core"})
        elif not st["managed_by_console"]:
            kept.append({"provider": f"{st['type']}/{st['name']}", "namespace": st["namespace"],
                         "reason": "not-managed"})
        else:
            providers.append(ref)
            loaded[ref["key"]] = loaded_images(o)
    providers.sort(key=_rank)
    refusals = []
    clusters = sorted(f"{(c.get('metadata') or {}).get('namespace')}/{c['metadata']['name']}"
                      for c in kube.list(K_CLUSTER))
    clusters = [c for c in clusters if c != RANCHER_LOCAL]
    if clusters:
        refusals.append(_finding("capi-clusters-present", clusters=", ".join(clusters[:20]),
                                 count=len(clusters)))
    if any((p["type"], p["name"]) == CAPHV for p in providers):
        # revue finale 2.7.0 (m3 i) : un HarvesterCluster resté sans son
        # Cluster garde le finaliseur de CAPHV ; sans CAPHV, plus personne
        # ne le lève (les Clusters présents sont déjà refusés plus haut)
        hcs = sorted(f"{h['metadata'].get('namespace')}/{h['metadata']['name']}"
                     for h in kube.list(K_HARVESTERCLUSTER))
        hcs = [h for h in hcs if h not in clusters]
        if hcs:
            refusals.append(_finding("capi-harvesterclusters-present", clusters=", ".join(hcs[:20]),
                                     count=len(hcs)))
    if any((p["type"], p["name"]) == CAAPH for p in providers):
        hcps = sorted(f"{h['metadata'].get('namespace')}/{h['metadata']['name']}" for h in kube.list(K_HCP))
        if hcps:
            refusals.append(_finding("caaph-services-present", services=", ".join(hcps[:20]), count=len(hcps)))
    if running:
        refusals.append(_finding("capi-plan-running", run=running.get("run") or "?",
                                 plan=running.get("plan") or "?"))
    namespaces = list(dict.fromkeys(p["namespace"] for p in providers))
    configmaps = [f"{ns}/{cm['metadata']['name']}" for ns in namespaces
                  for cm in kube.list("configmaps", ns, selector=f"{MANAGED}=true")]
    images = []
    for p in providers:
        images += [i for i in loaded.get(p["key"]) or [] if i not in images]
    in_use = images_in_use(kube, images, set(namespaces)) if images else []
    if remove_images and in_use:
        refs = [u for x in in_use for u in x["used_by"]]
        refusals.append(_finding("capi-images-in-use", images=", ".join(x["image"] for x in in_use),
                                 used_by=", ".join(refs[:20]), count=len(in_use)))
    removed = {(p["type"], p["name"]) for p in providers}
    caphv_left = any(st["type"] == CAPHV[0] and st["name"] == CAPHV[1] and (st["type"], st["name"]) not in removed
                     for st in (provider_state(o) for o in objs))
    svc = kube.get("services", SHIM_NS, SHIM_NAME)
    shim = bool(svc) and _labels(svc).get(SHIM_LABEL) == "caphv-ingress-expose" and not caphv_left
    return {"providers": providers, "configmaps": configmaps, "shim": shim, "images": images,
            "images_in_use": in_use, "refusals": refusals, "kept": kept, "blocked": bool(refusals)}


def _gone(e):
    return "NotFound" in str(e) or "not found" in str(e)


def uninstall(kube, step, dry_run=False, timeout=600, running=None, now=time.time, sleep=time.sleep,
              remove_images=False):
    """Retire la pile Turtles posée par la console, dans l'ordre de
    UNINSTALL_ORDER : chaque `CAPIProvider` supprimé, puis attente de la
    disparition de ses déploiements (`timeout` secondes par fournisseur ;
    au-delà RuntimeError, les suivants ne sont pas touchés), puis les
    ConfigMaps du paquet (étiquette MANAGED) et le service de compatibilité
    (SHIM_LABEL). Les CRD ne sont JAMAIS supprimées : des objets d'ailleurs
    peuvent encore les employer. Rend le plan (`uninstall_plan`) ; un plan
    refusé n'a rien supprimé."""
    plan = uninstall_plan(kube, running, remove_images=remove_images)
    if plan["blocked"]:
        step("uninstall", "error", "refused: " + "; ".join(
            f"{f['code']} ({', '.join(f'{k}={v}' for k, v in f['facts'].items())})" for f in plan["refusals"]))
        return plan
    verb = "would delete" if dry_run else "deleted"
    for k in plan["kept"]:
        step("uninstall", "running", f"kept: {k['provider']} ({k['reason']})")
    for p in plan["providers"]:
        label = f"{p['type']}/{p['name']} ({p['namespace']}/{p['key']})"
        if dry_run:
            step("providers", "running", f"{verb} {label}")
            continue
        try:
            kube.delete(K_CAPIPROVIDER, p["namespace"], p["key"])
        except KubeError as e:
            if not _gone(e):
                raise
        step("providers", "running", f"{verb} {label}, waiting for its deployments")
        deadline = now() + timeout
        while True:
            left = [d["metadata"]["name"] for d in kube.list("deployments", p["namespace"])]
            obj = kube.get(K_CAPIPROVIDER, p["namespace"], p["key"])
            if not left and obj is None:
                break
            if now() > deadline:
                raise RuntimeError(f"{label} still has deployment(s) {', '.join(left) or '-'} after "
                                   f"{timeout} s; the next providers are untouched")
            sleep(5)
        step("providers", "running", f"{label} removed")
    for ref in plan["configmaps"]:
        ns, _, name = ref.partition("/")
        if not dry_run:
            try:
                kube.delete("configmaps", ns, name)
            except KubeError as e:
                if not _gone(e):
                    raise
        step("configmaps", "running", f"{verb} configmap {ref}")
    if plan["shim"]:
        if not dry_run:
            try:
                kube.delete("services", SHIM_NS, SHIM_NAME)
            except KubeError as e:
                if not _gone(e):
                    raise
        step("compatibility", "running", f"{verb} service {SHIM_NS}/{SHIM_NAME}")
    step("uninstall", "done", f"{len(plan['providers'])} provider(s) {'to remove' if dry_run else 'removed'}; "
                              "CRDs and namespaces kept")
    return plan
