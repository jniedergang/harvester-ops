"""2.11.2 (point 368) : la garde d'ingress-expose (330 B) décide d'abord
sur l'image du contrôleur CAPHV EN MARCHE, puis sur l'objet fournisseur.

Vu sur harv1 le 03/12/2026 : le banc CAPHV posait un build de développement
(image `localhost/caphv:<tag>`) sous un objet fournisseur resté en v0.10.1,
puis sous une fausse version `v0.10.NNN` (ex. v0.10.637) ; la garde a
recréé le faux service, qui casse toute version qui lit le statut
d'ingress-expose (« no ip allocated in the ingress-expose service »).

Règle : recréer seulement pour une v0.10.1 connue exactement (étiquette de
l'image, dépôt cluster-api-provider-harvester, jamais localhost/) ; retirer
seulement NOTRE service quand la version en marche est plus récente que
v0.10.1 ; sinon rien.

Mutations rapportées (rapport 2.11.2) : version lue sur l'objet fournisseur
d'abord -> les cas « provider v0.10.1, image main » et « provider
v0.10.637, image localhost/caphv:all1 » de test_plan_by_running_version
échouent ; `localhost/` accepté -> cas « localhost/...:v0.10.1 » échoue ;
préversion refusée au retrait -> cas v1.10.0-test.3 échoue ; contrôle de
déroulement retiré -> test_rolling_out échoue ; contrôle retiré de
repair_shim -> test_manual_repair_follows_the_same_rule échoue.

Revue 2.11.2 : M-1, sans image lue l'objet fournisseur ne décide rien
(mutation : verdict qui retombe sur l'objet fournisseur sans image ->
test_nothing_until_the_running_image_is_read[rollout with provider v1.10.0]
et test_nothing_when_deployments_are_unreadable échouent) ; M-2, registres
locaux refusés comme officiels (mutations : `127.`, `[::1]`, `localhost:`
ou la mise en minuscules retirés -> les lignes de test_verdict
correspondantes échouent).
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).parent))
import capi_stack as cs  # noqa: E402
from test_capi_stack import FakeKube, desc, steps  # noqa: E402
from test_capi_stack_191_2101 import FOREIGN, OURS, clusters, installed  # noqa: E402

OFFICIAL = "ghcr.io/rancher-sandbox/cluster-api-provider-harvester"


def running(kube, image, ns="caphv-system", generation=1, observed=1, updated=1, name="caphv-controller-manager",
            labels=None):
    kube.put("deployments.apps", ns, name, {
        "metadata": {"generation": generation,
                     "labels": labels if labels is not None else {"cluster.x-k8s.io/provider":
                                                                  "infrastructure-harvester"}},
        "spec": {"replicas": 1, "template": {"spec": {"containers": [{"name": "manager", "image": image}]}}},
        "status": {"observedGeneration": observed, "updatedReplicas": updated}})


@pytest.mark.parametrize("label,image,provider,want", [
    ("official v0.10.1", f"{OFFICIAL}:v0.10.1", "v0.10.1", "needs-shim"),
    ("airgap mirror of v0.10.1", "registry.local:5000/rancher-sandbox/cluster-api-provider-harvester:v0.10.1",
     "v0.10.1", "needs-shim"),
    ("v0.10.1 pinned by digest too", f"{OFFICIAL}:v0.10.1@sha256:" + "a" * 64, "v0.10.1", "needs-shim"),
    ("localhost build tagged v0.10.1", "localhost/caphv:v0.10.1", "v0.10.1", "unknown"),
    ("localhost build of the same name", "localhost/cluster-api-provider-harvester:v0.10.1", "v0.10.1", "unknown"),
    ("localhost registry with a port", "localhost:5000/rancher-sandbox/cluster-api-provider-harvester:v0.10.1",
     "v0.10.1", "unknown"),
    ("LOCALHOST in capitals", "LOCALHOST:5000/cluster-api-provider-harvester:v0.10.1", "v0.10.1", "unknown"),
    ("loopback registry", "127.0.0.1:5000/rancher-sandbox/cluster-api-provider-harvester:v0.10.1", "v0.10.1",
     "unknown"),
    ("other loopback address", "127.1.2.3/cluster-api-provider-harvester:v0.10.1", "v0.10.1", "unknown"),
    ("IPv6 loopback registry", "[::1]:5000/cluster-api-provider-harvester:v0.10.1", "v0.10.1", "unknown"),
    ("IPv6 loopback without port", "[::1]/cluster-api-provider-harvester:v0.10.1", "v0.10.1", "unknown"),
    ("registry whose name starts with localhost", "localhostregistry.example/x/cluster-api-provider-harvester:v0.10.1",
     "v0.10.1", "needs-shim"),
    ("mirror path containing localhost", "registry.example/localhost/cluster-api-provider-harvester:v0.10.1",
     "v0.10.1", "needs-shim"),
    ("other repository tagged v0.10.1", "ghcr.io/x/other:v0.10.1", "v0.10.1", "unknown"),
    ("provider v0.10.637, image localhost/caphv:all1", "localhost/caphv:all1", "v0.10.637", "reads-traefik"),
    ("provider v0.10.1, image main build", "localhost/caphv:all1", "v0.10.1", "unknown"),
    ("bench fake version on the image", f"{OFFICIAL}:v0.10.637", "v0.10.637", "reads-traefik"),
    ("published test build", "ghcr.io/jniedergang/cluster-api-provider-harvester:v1.10.0-test.3", "v0.10.1",
     "reads-traefik"),
    ("v1.10.0", f"{OFFICIAL}:v1.10.0", "v1.10.0", "reads-traefik"),
    ("v1.10.0-rc1 prerelease", f"{OFFICIAL}:v1.10.0-rc1", "v0.10.1", "reads-traefik"),
    ("v1.11.2", f"{OFFICIAL}:v1.11.2", None, "reads-traefik"),
    ("older v0.2.8 not listed", f"{OFFICIAL}:v0.2.8", "v0.2.8", "unknown"),
    ("v0.10.0 not listed", f"{OFFICIAL}:v0.10.0", "v0.10.0", "unknown"),
    ("digest only, provider v0.10.1", f"{OFFICIAL}@sha256:" + "b" * 64, "v0.10.1", "unknown"),
    ("digest only, provider v1.10.0", f"{OFFICIAL}@sha256:" + "b" * 64, "v1.10.0", "reads-traefik"),
    ("no image, provider v0.10.1", None, "v0.10.1", "unknown"),
    ("no image, provider v1.10.0", None, "v1.10.0", "unknown"),
    ("nothing known", None, None, "unknown"),
    ("latest tag, provider main", f"{OFFICIAL}:latest", "main", "unknown"),
])
def test_verdict(label, image, provider, want):
    assert cs.caphv_shim_verdict(image, provider) == want, label


class UnreadableDeployments(FakeKube):
    def list(self, kind, ns=None, selector=None):
        if kind == "deployments.apps":
            raise cs.KubeError('deployments.apps is forbidden: User "x" cannot list resource "deployments"')
        return super().list(kind, ns, selector)


# revue 2.11.2 M-1 : tant que l'image en marche n'est pas lue, l'objet
# fournisseur (même en v1.10.0, plus récent) ne décide rien
@pytest.mark.parametrize("label,provider,setup,want_reason", [
    ("rollout with provider v1.10.0", "v1.10.0",
     lambda k: running(k, f"{OFFICIAL}:v1.10.0", generation=2, observed=1), "caphv-rolling-out"),
    ("replicas updating with provider v1.10.0", "v1.10.0",
     lambda k: running(k, f"{OFFICIAL}:v1.10.0", updated=0), "caphv-rolling-out"),
    ("several images with provider v1.10.0", "v1.10.0",
     lambda k: (running(k, f"{OFFICIAL}:v1.10.0"), running(k, "localhost/caphv:all1", name="b")),
     "caphv-several-images"),
    ("deployment missing with provider v1.10.0", "v1.10.0", lambda k: None, "caphv-deployment-not-found"),
    ("deployment missing with provider v0.10.1", "v0.10.1", lambda k: None, "caphv-deployment-not-found"),
    ("rollout with provider v0.10.1", "v0.10.1",
     lambda k: running(k, f"{OFFICIAL}:v0.10.1", generation=3, observed=2), "caphv-rolling-out"),
])
@pytest.mark.parametrize("svc", [None, OURS], ids=["no shim", "our shim"])
def test_nothing_until_the_running_image_is_read(tmp_path, label, provider, setup, want_reason, svc):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100", ingress_expose=svc)
    installed(kube, provider, image=None)
    clusters(kube, "apps/a")
    setup(kube)
    seen, step = steps()
    plan = cs.shim_guard(kube, d["providers"], step)
    assert plan["action"] is None and plan["reason"] == want_reason, (label, plan)
    assert kube.created == [] and kube.deleted == []


@pytest.mark.parametrize("svc", [None, OURS], ids=["no shim", "our shim"])
def test_nothing_when_deployments_are_unreadable(tmp_path, svc):
    d = desc(tmp_path)
    kube = UnreadableDeployments(traefik_ip="172.16.3.100", ingress_expose=svc)
    installed(kube, "v1.10.0", image=None)
    plan = cs.shim_guard_plan(kube, d["providers"])
    assert plan["action"] is None and plan["reason"] == "caphv-deployment-unreadable", plan
    assert kube.created == [] and kube.deleted == []


@pytest.mark.parametrize("label,provider,image,svc,want", [
    ("v0.10.1 running, shim removed by Harvester", "v0.10.1", f"{OFFICIAL}:v0.10.1", None,
     {"action": "repair", "reason": "removed-by-harvester"}),
    ("provider v0.10.1, image main", "v0.10.1", "localhost/caphv:all1", None,
     {"action": None, "reason": "caphv-version-unknown"}),
    ("provider v0.10.637, image localhost/caphv:all1, no shim", "v0.10.637", "localhost/caphv:all1", None,
     {"action": None, "reason": "not-needed"}),
    ("provider v0.10.637, image localhost/caphv:all1, our shim", "v0.10.637", "localhost/caphv:all1", OURS,
     {"action": "remove", "reason": "caphv-reads-traefik"}),
    ("v1.10.0-test.3 with our shim", "v0.10.1", "ghcr.io/jniedergang/cluster-api-provider-harvester:v1.10.0-test.3",
     OURS, {"action": "remove"}),
    ("newer running, foreign service kept", "v1.10.0", f"{OFFICIAL}:v1.10.0", FOREIGN,
     {"action": None, "reason": "foreign"}),
    ("localhost tagged v0.10.1", "v0.10.1", "localhost/caphv:v0.10.1", None,
     {"action": None, "reason": "caphv-version-unknown"}),
    ("no deployment, provider v0.10.1", "v0.10.1", None, None,
     {"action": None, "reason": "caphv-deployment-not-found"}),
])
def test_plan_by_running_version(tmp_path, label, provider, image, svc, want):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100", ingress_expose=svc)
    installed(kube, provider, image=None)
    clusters(kube, "apps/a")
    if image:
        running(kube, image)
    got = cs.shim_guard_plan(kube, d["providers"])
    for k, v in want.items():
        assert got[k] == v, (label, k, got)
    assert got["caphv_image"] == image
    assert kube.created == [] and kube.deleted == []


def test_guard_never_recreates_for_the_bench_build(tmp_path):
    """Le cas du 03/12/2026, joué de bout en bout : rien n'est créé."""
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube, "v0.10.637", image=None)
    running(kube, "localhost/caphv:all1")
    seen, step = steps()
    plan = cs.shim_guard(kube, d["providers"], step)
    assert plan["action"] is None and kube.created == []


def test_guard_removes_only_our_shim_with_the_uid(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100", ingress_expose=OURS)
    installed(kube, "v0.10.637", image=None)
    running(kube, "localhost/caphv:all1")
    uid = kube.objs[("services", "kube-system", "ingress-expose")]["metadata"]["uid"]
    seen, step = steps()
    assert cs.shim_guard(kube, d["providers"], step)["action"] == "remove"
    assert kube.deleted == [("services", "kube-system", "ingress-expose")] and kube.deleted_uids == [uid]


@pytest.mark.parametrize("label,kw,reason", [
    ("generation not observed", {"generation": 2, "observed": 1}, "caphv-rolling-out"),
    ("replicas not updated", {"updated": 0}, "caphv-rolling-out"),
])
def test_rolling_out(tmp_path, label, kw, reason):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube, "v0.10.1", image=None)
    running(kube, f"{OFFICIAL}:v0.10.1", **kw)
    assert cs.shim_guard_plan(kube, d["providers"])["reason"] == reason, label


def test_several_images_and_foreign_deployments(tmp_path):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube, "v0.10.1", image=None)
    running(kube, f"{OFFICIAL}:v0.10.1")
    running(kube, "localhost/caphv:all1", name="second")
    assert cs.shim_guard_plan(kube, d["providers"])["reason"] == "caphv-several-images"
    # un déploiement sans l'étiquette du fournisseur n'est pas lu
    kube.objs.pop(("deployments.apps", "caphv-system", "second"))
    running(kube, "localhost/caphv:all1", name="other", labels={"app": "x"})
    assert cs.shim_guard_plan(kube, d["providers"])["action"] == "repair"


@pytest.mark.parametrize("label,image,ok", [
    ("v0.10.1 running", f"{OFFICIAL}:v0.10.1", True),
    ("main build under provider v0.10.1", "localhost/caphv:all1", False),
    ("newer running", f"{OFFICIAL}:v1.10.0", False),
])
def test_manual_repair_follows_the_same_rule(tmp_path, label, image, ok):
    d = desc(tmp_path)
    kube = FakeKube(traefik_ip="172.16.3.100")
    installed(kube, "v0.10.1", image=None)
    running(kube, image)
    seen, step = steps()
    if ok:
        cs.repair_shim(kube, d["providers"], step)
        assert kube.created == [("Service", "kube-system", "ingress-expose", "harvester-ops")]
    else:
        with pytest.raises(RuntimeError, match="caphv-version"):
            cs.repair_shim(kube, d["providers"], step)
        assert kube.created == []
