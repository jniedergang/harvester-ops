# Rapports : audits des VMs d'un ou de plusieurs clusters

Depuis la 2.11.0, la console a une section de premier niveau **Rapports**,
entre Migrations et Ressources partagées. Elle lance un audit en lecture
seule des VMs d'un ou de plusieurs clusters avec l'outil public
[harvester-reports](https://github.com/jniedergang/harvester-reports)
(0.8.0 depuis la 2.11.3, 0.7.0 en 2.11.2, 0.3.0 en 2.11.1, 0.2.0 en 2.11.0), et garde le résultat en un seul rapport combiné : une partie par
cluster, des compteurs par cluster et au total, et les clusters qui n'ont pas
pu être lus en entier montrés comme tels, jamais comptés comme conformes.

L'audit vérifie 27 règles : matériel émulé (carte réseau, bus de disque),
réglages Windows (enlightenments Hyper-V, horloges), contrôleurs de domaine
(dimensionnement, anti-affinité), agent invité, pilotes, placement des
grosses VMs, réseau (file unique, interface d'un attachement réseau), débit
de migration, surcharge des nœuds, et trois règles mesurées par Prometheus.
Depuis la 2.11.1 (harvester-reports 0.3.0), neuf de plus : `WIN-VBS-NESTED`
(Windows 11 / Server 2025 qui peut faire tourner VBS en imbriqué),
`DC-RESTORE-ROLLBACK` (contrôleur de domaine restauré depuis un instantané
ou une sauvegarde de VM), `WIN-SHUTDOWN-GRACE` (délai d'arrêt de Windows),
`WIN-RESERVED-MEMORY` (VM Windows de plus de 8 Gio avec peu de mémoire
réservée), `MIGRATION-SINGLE-STREAM` (grosse VM migrée sur un seul flux),
`MIGRATION-NETWORK` (pas de réseau de migration dédié), `PANIC-DEVICE`
(périphérique de panique Hyper-V), `DISK-CACHE-POLICY` (cache ou politique
d'erreur de disque risqués) et `INVTSC-WINDOWS` (TSC invariant sous
Windows).

Depuis la 2.11.2 (harvester-reports 0.7.0), l'audit vérifie 53 règles. Les
nouvelles portent sur la migration à chaud et la disponibilité
(`VM-NOT-MIGRATABLE`, `VM-MIGRATION-TARGETS`, `CPU-MODEL-NOT-PORTABLE`,
`EVICTION-STRATEGY-NONE`, `CLUSTER-N1-HEADROOM`, `VMI-PAUSED-OR-ERROR`,
`MIGRATION-FAILURE-HISTORY`, `UPGRADE-MIGRATION-FAILURE-POLICY`,
`VMI-OUTDATED-LAUNCHER`, `VM-RESTART-REQUIRED`), Windows et SQL Server
(`WIN-MEMORY-HOTPLUG-NO-DRIVER`, `WIN-SQL-SOCKET-LIMIT`, `WIN-SQL-64LP-NUMA`,
`WIN-TPM-NOT-PERSISTENT`, `WIN-LEFTOVER-DEVICES`, `WIN-CLOCK-UTC`), le
stockage et les sauvegardes (`BACKUP-COVERAGE`, `SNAPSHOT-ACCUMULATION`,
`LONGHORN-REDUNDANCY`, `NO-STORAGE-NETWORK`, `DISK-FILESYSTEM-MODE`), le
cluster (`NET-MTU-CONSISTENCY`, `RUNSTRATEGY-HA-GAP`,
`CLUSTER-RESILIENCE-SETTINGS`, `NODE-HYGIENE`) et les pilotes invités
(`DRIVER-NOT-WHQL`). Elles lisent plus de sortes d'objets : réappliquez le
RBAC du compte d'audit à chaque mise à jour de harvester-reports (voir
[Droits](#droits-ce-que-voit-un-lecteur)).

Depuis la 2.11.3 (harvester-reports 0.8.0), l'audit analyse aussi les
hôtes : 76 règles, dont 23 sur les nœuds. Elles portent sur la surcharge
(`HOST-CPU-OVERCOMMIT`, `HOST-MEM-OVERCOMMIT`, `HOST-RESERVED-LOW`,
`HOST-NUMA-FIT`), le stockage (`HOST-ISCSI-INITIATOR-DUP`,
`HOST-ISCSI-PATHS`, `HOST-MULTIPATH-PROFILE` avec les valeurs publiées par
Pure Storage, `HOST-VENDOR-RULES-MISSING`, `HOST-DISK-ERRORS`,
`HOST-DISK-SCHEDULER`, `LONGHORN-DISK-PRESSURE`), le réseau (`HOST-MTU`,
`HOST-LINK`, `HOST-BOND-DEGRADED`, `HOST-NIC-ERRORS`), l'homogénéité
(`HOST-CPU-MISMATCH`, `HOST-VERSION-SKEW`), les réglages
(`HOST-CLOCKSOURCE`, `HOST-POWER-PROFILE`, `HOST-THP-HUGEPAGES`,
`HOST-SWAP`, `HOST-KERNEL-ERRORS`) et l'heure (`HOST-NTP`). `NODE-HYGIENE`
ne signale plus les écarts de noyau ou d'OS entre nœuds : c'est
`HOST-VERSION-SKEW`, avec un constat par hôte.

Chaque donnée d'hôte vient d'une de trois sources : l'API Kubernetes
(nœuds, nœuds Longhorn, VMs en marche sur le nœud), les fichiers d'hôtes
d'un paquet de support (supportconfig, fichiers OEM, journal du noyau) ou
les métriques node-exporter de Prometheus. La console audite les clusters
en direct par l'API seule, sans paquet de support ni adresse Prometheus.
Six règles d'hôtes sont donc évaluées depuis la console :
`HOST-CPU-OVERCOMMIT`, `HOST-MEM-OVERCOMMIT`, `HOST-RESERVED-LOW`,
`LONGHORN-DISK-PRESSURE`, `HOST-CPU-MISMATCH` et `HOST-VERSION-SKEW`. Les
dix-sept autres sont comptées non évaluables. Les règles réseau
(`HOST-MTU`, `HOST-LINK`, `HOST-BOND-DEGRADED`, `HOST-NIC-ERRORS`) demandent
les métriques node-exporter : sans elles, elles ne sont pas évaluables,
même en ligne de commande avec un paquet. Pour évaluer les règles qui
lisent les fichiers d'hôtes, joignez un paquet de support à un audit en
direct depuis la [ligne de commande](#ligne-de-commande). L'analyse lit
deux sortes de plus : réappliquez le RBAC (voir
[Droits](#droits-ce-que-voit-un-lecteur)).

Les rapports rangés par les versions précédentes s'ouvrent et se
téléchargent comme avant : ils n'ont pas de données d'hôtes, et leur page
HTML reste celle rangée à l'époque. Rien n'est écrit sur les clusters.

## Lancer un audit

1. **Rapports > Nouveau rapport** ouvre une fenêtre avec les clusters que
   vous voyez. Cochez-en un ou plusieurs (20 au plus).
2. La console vérifie aussitôt chaque cluster coché, sans rien lancer :
   joignable ou non, ce que vos droits permettent de lire (**droits
   complets**, **droits partiels**, **injoignable**) et combien de règles ne
   seront pas évaluables. Un cluster partiel ou injoignable peut quand même
   être audité : le rapport dira ce qui n'a pas été lu. Depuis la 2.11.2,
   chaque droit est demandé par une SelfSubjectAccessReview, comme le fait
   harvester-reports : `kubectl auth can-i` répondait « non » à tort pour
   les informations invitées sur Kubernetes 1.36.
3. **Informations invitées** (cochée par défaut) demande à l'agent invité de
   chaque VM en marche son système : une requête de plus par VM en marche,
   à décocher pour une grosse flotte. **Libellé** est facultatif
   (80 caractères), montré dans la liste. **Relever les pilotes invités
   (Windows)** (2.11.2, administrateurs seulement, décochée par défaut)
   demande à l'agent invité de chaque VM Windows en marche ses pilotes de
   périphériques PCI : voir [Pilotes invités](#pilotes-invités).
4. **Lancer** démarre une action suivie `report-run:<id>` : elle apparaît
   dans le dock et dans l'Activité avec une étape par cluster (lecture,
   relevé des pilotes invités s'il est demandé, modèle, règles, fin). Les clusters sont lus l'un après l'autre.

À la fin de l'action, le rapport est dans la liste. Son état est
**Complet** (tous les clusters lus sans erreur), **Partiel** (au moins un
cluster en erreur, nommé par l'info-bulle) ou **Non lu** (aucun cluster n'a
pu être lu ; le rapport est rangé quand même et dit pourquoi).

**Relancer** rouvre la fenêtre avec les mêmes clusters cochés.

## Lire un rapport

La page d'un rapport dit qui l'a lancé, comment les clusters ont été lus
(vos droits Rancher, votre identité de cluster, le compte de la console, ou
la ligne de commande), les compteurs par cluster et au total, les données
non lues de chaque cluster, et le rapport HTML de harvester-reports dans un
cadre.

Le cadre est isolé : aucun script n'y tourne (attribut `sandbox` sans
`allow-scripts`, et une politique de sécurité du contenu stricte sur la page
elle-même). Depuis la 2.11.2, la page de harvester-reports a des onglets,
des tris, des filtres et un panneau de VM, tous construits par son script.
Dans la console, le script ne tourne pas : chaque section (Résumé,
Constats, Machines virtuelles, Hôtes depuis la 2.11.3, Pilotes invités,
Cluster, Collecte) est
affichée l'une sous l'autre, avec la table des matières en tête. Vérifié
sous Chromium et Firefox. Les onglets et les filtres marchent dans le HTML
téléchargé. Les liens
de documentation s'ouvrent dans un nouvel onglet, sans accès à la page de la
console.

Téléchargements : **HTML** (page autonome), **JSON** (toutes les données,
version de schéma 1 de harvester-reports), **VMs (CSV)** et **Constats
(CSV)**, tous deux avec une première colonne `cluster`, et depuis la 2.11.2
**Pilotes (CSV)** (une ligne par pilote invité, les colonnes d'un CSV de
pilotes de harvester-reports) et depuis la 2.11.3 **Hôtes (CSV)** (une
ligne par hôte : capacité, réserves, versions et données lues pour lui),
chacun pour un rapport qui porte ce fichier.

## Droits : ce que voit un lecteur

L'audit lit chaque cluster avec **vos** droits, comme toutes les lectures de
la console :

- connecté par Rancher : votre session Rancher (le mandataire Rancher du
  cluster) ;
- compte local avec délégation d'identité (`roles.yaml`) : le kubeconfig de
  la console qui usurpe votre identité de cluster (`as` / `as-groups`) ;
- sinon : le compte de la console.

harvester-reports liste chaque sorte d'objet dans tous les namespaces : VMs,
instances de VM, migrations d'instances, l'objet KubeVirt, nœuds, demandes
de volume, classes de stockage, attachements réseau, réglages et
sauvegardes de VM de Harvester, configurations VLAN, réseaux de cluster et
(2.11.3) états VLAN, volumes, réglages et (2.11.3) nœuds Longhorn
(facultatifs : Longhorn absent n'est pas une erreur), et pods (seulement
ceux `kubevirt.io=virt-launcher`, réduits à leurs champs de placement) ;
plus `get` sur les informations invitées de chaque VM en marche. Une liste
refusée donne une erreur de lecture partielle (`read_failed`, avec sa
sorte) et rend non évaluables les règles qui en ont besoin ; elles ne sont
jamais comptées conformes. Le fichier `examples/rbac-readonly.yaml` du dépôt de
harvester-reports (version 0.8.0) accorde exactement cela, à un
ServiceAccount, sur tout le cluster :

```yaml
apiVersion: v1
kind: ServiceAccount
metadata: {name: harvester-reports, namespace: default}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: harvester-reports-readonly}
rules:
- apiGroups: ["kubevirt.io"]
  resources: [virtualmachines, virtualmachineinstances, virtualmachineinstancemigrations, kubevirts]
  verbs: [get, list]
- apiGroups: ["subresources.kubevirt.io"]
  resources: [virtualmachineinstances/guestosinfo]
  verbs: [get]
- apiGroups: [""]
  resources: [nodes, persistentvolumeclaims, pods]
  verbs: [get, list]
- apiGroups: ["storage.k8s.io"]
  resources: [storageclasses]
  verbs: [get, list]
- apiGroups: ["k8s.cni.cncf.io"]
  resources: [network-attachment-definitions]
  verbs: [get, list]
- apiGroups: ["harvesterhci.io"]
  resources: [settings, virtualmachinebackups]
  verbs: [get, list]
- apiGroups: ["network.harvesterhci.io"]
  resources: [vlanconfigs, clusternetworks, vlanstatuses]
  verbs: [get, list]
- apiGroups: ["longhorn.io"]
  resources: [volumes, settings, nodes]
  verbs: [get, list]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: harvester-reports-readonly}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: harvester-reports-readonly}
subjects:
- {kind: ServiceAccount, name: harvester-reports, namespace: default}
```

**Réappliquez le RBAC à chaque mise à jour de harvester-reports.** Un rôle
posé pour une version plus ancienne ne couvre pas les sortes ajoutées
depuis : la vérification dit alors **droits partiels** et les nouvelles
règles ne sont pas évaluables. Prenez le fichier de la version embarquée par
la console (0.8.0 en 2.11.3 : nœuds Longhorn et états VLAN sont nouveaux).
Sans les nœuds Longhorn, `LONGHORN-DISK-PRESSURE` n'est pas évaluable.

Une personne dont les droits s'arrêtent à certains namespaces ne peut pas les
lister sur tout le cluster : la vérification dit **droits partiels**, le
rapport montre chaque liste refusée en erreur `read_failed` avec sa sorte, et
les règles qui en dépendent comme non évaluables. Rien de ce que la personne
ne peut pas lister n'apparaît dans le rapport. Un filtre par namespace est
prévu dans harvester-reports lui-même.

Avec OpenBao, la lecture est d'abord jugée par OpenBao avec le jeton de la
personne (2.10.0), puis l'audit reçoit la même copie partagée du kubeconfig
que tout lecteur : un fichier 0600 sur tmpfs, servi au plus la durée du
cache, effacé dès qu'aucune action ne le tient et à l'arrêt de la console.
`harvester-audit` en reçoit le chemin par le fichier de correspondance nommé
par `HARVESTER_OPS_SECRET_FILES`. Détails :
[secrets.md](secrets.md#cache-et-pannes).

Les règles **MET-CPU-THROTTLE**, **MET-VCPU-DELAY** et **MET-RX-DROPS**
demandent Prometheus. La console ne passe pas d'adresse Prometheus : elles
sont toujours comptées non évaluables. **DRIVER-NOT-WHQL** lit la signature
des pilotes, que seul porte un CSV de pilotes relevé dans l'invité : la
console ne prend pas ce fichier, elle n'est donc pas évaluable non plus.
**DRIVER-MIX** et **DRIVER-OUTDATED** ne sont évaluables que si les pilotes
invités sont relevés. Depuis la 2.11.3, les dix-sept règles d'hôtes qui
demandent les fichiers d'un paquet de support ou les métriques node-exporter
sont toujours comptées non évaluables elles aussi (voir plus haut).

## Pilotes invités

**Relever les pilotes invités (Windows)** dans la fenêtre d'audit
(administrateurs seulement ; le serveur la refuse à tout autre avec
`admin-required`) correspond à `collect_guest_drivers` de harvester-reports.
Pour chaque VM Windows en marche dont l'agent invité est connecté, l'outil
lance une seule requête libvirt fixe, en lecture seule (`virsh
qemu-agent-command ... guest-get-devices`), dans le conteneur compute de son
pod virt-launcher. Rien ne s'exécute dans l'invité. Il faut `create` et
`get` sur `pods/exec` dans le namespace de la VM, que
`examples/rbac-guest-drivers.yaml` accorde par un RoleBinding par
namespace :

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: harvester-reports-guest-drivers}
rules:
- apiGroups: [""]
  resources: [pods/exec]
  verbs: [create, get]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: harvester-reports-guest-drivers, namespace: default}  # un par namespace de VMs
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: harvester-reports-guest-drivers}
subjects:
- {kind: ServiceAccount, name: harvester-reports, namespace: default}
```

Le RBAC de Kubernetes ne sait pas limiter exec à une commande : ce droit est
plus large que ce que l'outil emploie. Retirez les liaisons après l'audit,
et réappliquez le fichier à chaque mise à jour de harvester-reports.

Option cochée, la vérification demande le droit dans chaque namespace qui
porte des VMs (SelfSubjectAccessReview, sous-ressource `exec`) et montre
**exec accordé**, **exec dans n namespaces sur m** ou **exec refusé**, avec
un avertissement distinct pour chaque cas : `exec_forbidden` (refusé
partout), `exec_partial` (accordé dans une partie des namespaces seulement)
et `exec_unknown` (les namespaces de VMs n'ont pas pu être listés). Seuls
les 50 premiers namespaces de VMs sont vérifiés : au-delà, l'état est au
mieux **exec dans n namespaces sur m**, jamais **exec accordé** ni **exec
refusé**. Au
lancement, la même vérification se refait par cluster : refusé partout, les
pilotes de ce cluster ne sont pas relevés et le rapport porte
`exec_forbidden` ; accordé en partie, l'outil relève là où il peut et dit
les autres namespaces. Le rapport a alors une section **Pilotes invités**
et un téléchargement **Pilotes (CSV)**. Quand seul le repli
harvester-reports 0.1.0 est disponible (pas de roue épinglée), un audit avec
l'option est refusé avec cette raison : le repli ne sait pas relever les
pilotes invités.

## Qui voit et supprime les rapports

- Un rapport est visible par son auteur et par les administrateurs. Pour
  tout autre, il n'existe pas (404) : dans la liste, les téléchargements et
  l'Activité. Un rapport reflète les droits de son auteur.
- Toute personne connectée (lecteur et au-dessus) peut lancer un audit, un à
  la fois (`report-running` sinon), trois à la fois dans toute la console
  (`reports-busy`). Une personne peut annuler son propre audit depuis le
  dock.
- Seuls les administrateurs suppriment un rapport (action suivie
  `report-delete:<id>`).

Un audit annulé ne range rien ; l'Activité garde son journal.

## Rétention

La console garde les **20 derniers rapports de chaque ensemble de clusters
par auteur** (un audit quotidien d'un cluster ne chasse pas le rapport
mensuel de toute la flotte) et **200 rapports au total**. Au-delà de 200, le
plus ancien rapport de l'auteur le plus prolifique part d'abord. Un audit
lancé par un non-administrateur ne retire jamais que ses propres rapports
(le total est alors dépassé et un avertissement est écrit au journal).

Les rapports sont rangés dans `<état>/reports/ar-<12 hex>/` (`meta.json`,
`report.json`, `report.html`, `vms.csv`, `findings.csv`, `drivers.csv`
depuis la 2.11.2, `hosts.csv` depuis la 2.11.3, mode 0600,
répertoire 0700). Ils sont écrits une fois et jamais rendus de nouveau : ce
qui a été lu reste ce qui est montré, même après une mise à jour de
harvester-reports. Un rapport de plus de 64 Mio n'est pas rangé
(`report_too_large`).

## Réglages (sans redémarrage)

`<état>/reports-settings.json`, relu à chaque lancement :

| Clé | Défaut | Bornes | Sens |
|---|---|---|---|
| `retention_per_scope` | 20 | 1 à 100 | rapports gardés par ensemble de clusters et par auteur |
| `max_reports` | 200 | 20 à 1000 | rapports gardés au total |
| `max_running_per_person` | 1 | 1 à 3 | audits en cours par personne |
| `max_running` | 3 | 1 à 10 | audits en cours dans la console |
| `kubectl_timeout_s` | 60 | 10 à 300 | délai de chaque appel kubectl de l'audit |
| `run_timeout_min` | 30 | 5 à 240 | l'action est arrêtée au-delà |
| `guest_default` | true | | Informations invitées cochée par défaut |

Une valeur hors bornes, ou d'un mauvais type, est ignorée : le défaut sert et
un avertissement est écrit au journal. Un cluster dont le serveur d'API
accepte les connexions mais ne répond jamais coûte jusqu'à dix-sept fois
`kubectl_timeout_s` (une par sorte d'objet lue depuis la 2.11.3) : 17 minutes
avec le défaut.

Seuils des règles : `<état>/reports-config.yaml`, au format de
harvester-reports (`--config`), relu à chaque lancement. Un fichier invalide
arrête l'audit avant toute lecture (`config_invalid`). Une clé inconnue est
ignorée et montrée une fois comme une étape de note (`config`) de l'action,
pas comme une erreur.

## Limites connues

harvester-reports lance `kubectl` avec `PATH` et un `HOME` temporaire
seulement. Un kubeconfig qui passe par un greffon d'authentification (exec
credential plugin) demandant d'autres variables d'environnement (profil de
nuage, chemin d'un cache de jetons...) ne peut pas être audité, et
`HTTPS_PROXY` / `NO_PROXY` ne sont pas transmis : un cluster joint par un
proxy ne peut pas l'être non plus. Le cluster est dit en erreur de lecture ;
les autres clusters du rapport n'en sont pas touchés.

## Codes d'erreur

| Code | Sens | Que faire |
|---|---|---|
| `cluster_unreachable` | le serveur d'API n'a pas répondu en 2 s | vérifier que le cluster est allumé et joignable |
| `cluster_not_visible` | cluster inconnu, ou caché pour vous | demander à un administrateur |
| `kubeconfig_unavailable` | le kubeconfig n'a pas pu être lu (magasin de secrets ?) | demander à un administrateur |
| `identity_unavailable` | votre identité de cluster n'a pas pu être préparée | vérifier le répertoire privé de la console |
| `read_failed` | une liste refusée ou en échec (la sorte est donnée) | vérifier les droits du compte employé |
| `read_timeout` | le cluster n'a pas répondu à temps | vérifier sa charge et le réseau |
| `guest_info_failed` | l'agent invité d'une VM n'a pas répondu | la VM est montrée sans son système invité |
| `guest_drivers_failed` | l'agent invité d'une VM n'a pas rendu ses pilotes | vérifier l'agent de cette VM |
| `exec_forbidden` | `pods/exec` non accordé : pilotes invités non relevés dans ce namespace | y appliquer `examples/rbac-guest-drivers.yaml` |
| `vm_parse_failed` | une VM n'a pas pu être analysée | vérifier sa définition |
| `metrics_failed`, `metrics_timeout` | une requête Prometheus a échoué | pas employé par la console en 2.11.0 |
| `bundle_no_yamls`, `bundle_file_unreadable` | paquet de support inutilisable | produire un nouveau paquet |
| `host_files_unreadable` | une archive de nœud, un supportconfig ou un journal du noyau du paquet illisible | les règles d'hôtes qui en ont besoin ne sont pas évaluables pour ce nœud |
| `host_files_unsafe` | un membre d'archive à chemin absolu ou avec `..`, refusé | produire un nouveau paquet |
| `host_files_too_large` | une archive ou un fichier de nœud au-delà de sa taille limite, ignoré | produire un nouveau paquet, ou auditer sans lui |
| `host_files_no_match` | aucun nœud du cluster ne correspond à un hôte du paquet | vérifier que le paquet vient de ce cluster |
| `kubectl_missing` | pas de kubectl là où tourne l'audit (sur un hôte : absent du `PATH` de la commande) | l'installer dans l'image ; sur un hôte `sudo ./install.sh --install-kubectl` (dans `/usr/local/bin`) |
| `config_invalid` | `reports-config.yaml` invalide | le corriger |
| `audit_crashed` | la bibliothèque a échoué ; un rapport simplifié est rangé | relancer, lire le journal de la console |
| `run_timeout` | plus long que `run_timeout_min` | auditer moins de clusters à la fois |
| `report_too_large` | rapport de plus de 64 Mio, non rangé | auditer moins de clusters à la fois |
| `partial_rights` | (vérification) certaines sortes ne se lisent pas | réappliquer `examples/rbac-readonly.yaml` de la version embarquée |
| `check_timeout` | (vérification) pas de réponse avant l'échéance | lancer l'audit quand même |

Le rapport HTML montre le message de chaque erreur, pas son code ; la page
de la console et le JSON donnent les deux.

## Ligne de commande

`harvester-audit` (dans l'image, et installé par `install.sh`) fait la même
chose sans la console et range au même endroit : ses rapports apparaissent
dans la section, auteur `cli:<utilisateur>`.

```
harvester-audit check  --cluster harv1 [--kubeconfig FICHIER] ... [--json] [--no-guest] [--guest-drivers]
harvester-audit run    --cluster harv1 [--kubeconfig FICHIER] --cluster harv2 ... \
                       [--no-guest] [--guest-drivers] [--config FICHIER] [--label TEXTE] [--out DIR] [--no-store]
harvester-audit run    --bundle supportbundle.zip --cluster-name harv1
harvester-audit run    --cluster harv1 [--kubeconfig FICHIER] --bundle supportbundle.zip [--guest-drivers] ...
harvester-audit list   [--scope PORTEE] [--json]
harvester-audit export --id ar-... --file report.html|report.json|vms.csv|findings.csv|drivers.csv|hosts.csv --out FICHIER
harvester-audit delete --id ar-...
```

- `--kubeconfig` suit le `--cluster` qui le précède ; sans lui, le
  kubeconfig de la console pour ce cluster (`HARVESTER_OPS_CONFIG`).
  `KUBECONFIG` et `~/.kube` ne sont jamais lus.
- `--failed NOM=CODE` note un cluster non lu avec un code de la console (la
  console s'en sert pour un kubeconfig qu'elle n'a pas pu résoudre). Il est
  refusé avec `--bundle` et pour un nom absent des `--cluster`.
- `--guest-drivers` relève les pilotes invités (droit `pods/exec` ; refusé
  avec un paquet seul).
- `--out DIR` y écrit aussi les fichiers (vérifié avant toute
  lecture) ; `--no-store` (avec `--out`) ne garde rien dans le répertoire
  d'état.
- `run --bundle` avec `--cluster-name` audite un paquet de support
  Harvester (zip ou répertoire) hors ligne.
- `run --cluster NOM --bundle FICHIER` (2.11.3) joint les fichiers d'hôtes
  d'un paquet de support à un audit en direct : l'état vient du cluster, le
  supportconfig, les fichiers OEM et le journal du noyau de chaque nœud du
  paquet. Un seul `--cluster` (un paquet appartient à un cluster), pas de
  `--cluster-name` (le cluster garde son nom) ni de `--failed` ; le paquet
  doit exister et être lisible (vérifié avant toute lecture). Lancé en
  root, l'outil passe d'abord sur le compte de la console : le paquet doit
  alors être lisible par le groupe `harvester-ops` (par exemple
  `chgrp harvester-ops FICHIER; chmod g+r FICHIER`). Le rapport note la source
  `live+bundle`. Les règles réseau des hôtes demandent toujours les
  métriques node-exporter. Un paquet dont aucun hôte ne correspond à un
  nœud du cluster donne `host_files_no_match`. Le repli harvester-reports
  0.1.0 ne sait pas le faire : l'audit est refusé avec cette raison.
- Les paquets de support s'auditent par la ligne de commande seulement ; la
  console n'audite que des clusters en direct (pas de dépôt par
  l'interface).
- Les nœuds d'un paquet se lisent trois à la fois. Posez
  `HARVESTER_REPORTS_NODE_WORKERS` dans l'environnement de la commande pour
  le changer (plus de mémoire, plus rapide sur un gros paquet). Lancé en
  root, l'outil passe sur le compte de la console avec un environnement
  propre et cette variable n'est pas gardée : lancez-le plutôt sous ce
  compte, avec un `PATH` qui contient `/usr/local/bin` (le `secure_path`
  de sudo sur SUSE l'omet, et `harvester-audit` et kubectl y sont),
  `sudo -u harvester-ops env PATH=/usr/local/bin:/usr/bin:/bin HARVESTER_REPORTS_NODE_WORKERS=N harvester-audit run ...`.
- Codes de sortie : 0 tous les clusters lus sans erreur ; 3 rapport rangé
  avec au moins une erreur ; 1 aucune lecture possible (rapport rangé quand
  même, sauf seuils invalides) ou rapport introuvable ; 2 usage invalide.

## Mettre à jour harvester-reports

La roue est embarquée dans le paquet et épinglée par sa somme SHA-256 dans
`scripts/embedded-providers.env` (`HARVESTER_REPORTS_VERSION`,
`HARVESTER_REPORTS_SHA256`) et dans `web/requirements-embedded.txt` (la
ligne avec `--hash`), et revérifiée à l'exécution contre les deux
constantes en tête de `bin/lib/audit_reports.py` (une roue dont le nom ou la
somme diffère n'est jamais importée). Pour passer à une nouvelle version,
changer ces quatre valeurs (version et somme dans chaque fichier), puis lancer `./package.sh` : il télécharge la roue depuis la release GitHub
(ou prend `HARVESTER_REPORTS_WHEEL=<fichier>`), vérifie la somme et refuse
de construire au moindre écart. Rien n'est téléchargé quand la console
tourne. Voir [Installation](installation.md).
