# harvester-ops

**Une console moderne pour exploiter un ensemble de clusters SUSE
Harvester : tous les clusters dans une seule interface, les opérations
courantes automatisées, chaque événement conservé.**

[English](README.md) · Français

[![Licence : Apache 2.0](https://img.shields.io/badge/Licence-Apache_2.0-blue.svg)](LICENSE)
[![Version](https://img.shields.io/github/v/release/jniedergang/harvester-ops)](https://github.com/jniedergang/harvester-ops/releases/latest)
[![Tests](https://img.shields.io/badge/tests-2500%2B_au_vert-green.svg)](tests/)

> Projet libre et indépendant. Sans lien avec SUSE, ni approuvé ni pris en
> charge par SUSE.

https://github.com/user-attachments/assets/50ea075e-ebdf-4df4-b9ef-ed411996e22e

*Le tour de la console, en descendant le menu de gauche (2:23). [Télécharger](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/tour-fr.mp4) · [en anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/tour-en.mp4)*

## Pourquoi

L'interface de Harvester travaille un cluster à la fois. En exploiter
plusieurs, c'est passer d'une interface à l'autre, puis à `kubectl` et aux
scripts, sans que rien ne garde trace de qui a changé quoi, sur quel
cluster, et quand.

harvester-ops les réunit dans une seule console pensée pour l'exploitation
au quotidien : tous les clusters vus et pilotés depuis le même endroit, les
opérations courantes transformées en actions guidées et reproductibles, et
chaque changement enregistré, qu'il ait été fait depuis la console ou
ailleurs.

## À quoi il sert

### Tous les clusters dans une interface moderne

- **Tous vos hôtes, une seule console.** Clusters Harvester et
  hyperviseurs KVM sont listés côte à côte dans le menu, chacun avec son
  état, son nombre de VMs et sa page ; chaque écran a une adresse à garder
  en favori ou à partager. Un hôte éteint ou injoignable le dit en deux
  secondes, et les autres continuent de répondre.
- **Toutes les VMs de la flotte dans une vue, rangées dans des dossiers
  partagés** : VMs, conteneurs et hôtes vont dans des dossiers écrits sur
  les objets eux-mêmes, avec les contrôles montrés avant chaque
  déplacement, et l'annulation.
- **Des vues à raison d'un bloc par objet** : les hôtes et les VMs qu'ils
  font tourner, les réseaux et ce qui y est raccordé, les classes de
  stockage, les volumes et la place réellement disponible sur chaque
  disque, les cartes réseau, agrégats et commutateurs virtuels.
- **L'interface de Harvester, et plus.** Chaque menu de Harvester est là,
  section par section : stockage, réseaux et VPC kube-ovn, add-ons,
  sécurité, supervision et journaux, réglages avancés, périphériques
  PCI/USB/SR-IOV, mises à jour et imports de VM, chacun avec création,
  modification et suppression en fenêtres. Un
  [tableau de parité](docs/fr/parite-harvester.md) le suit fonction par
  fonction.
- **Une console qui reste vivante** : les vues se rafraîchissent seules,
  les opérations longues affichent leurs étapes au fil de l'eau, consoles
  et éditeurs s'ouvrent en fenêtres rangées dans une barre, et la console
  VNC d'une VM peut être suivie par plusieurs personnes à la fois.
- **Cinq langues** (anglais, français, allemand, espagnol, italien), thèmes
  clair et sombre, et une bulle d'aide sur chaque contrôle.
- **Connexion, rôles et identités** : la connexion est obligatoire, par un
  compte de la console ou par Rancher, où chacun agit avec les droits que
  Rancher lui donne. Rôles lecteur, opérateur et administrateur, tout est
  refusé par défaut ; projets, quotas et membres Rancher gérés depuis la
  console.

### L'automatisation simplifiée

- **Machines virtuelles** : création guidée qui vérifie la place disponible
  au fil de la saisie, modèles, plusieurs machines d'un coup, assistant
  cloud-init, démarrage, arrêt et stratégie de démarrage en masse,
  instantanés et restauration, migration à chaud.
- **Une VM déplacée vers un autre cluster**, ou exportée dans un fichier et
  importée ailleurs : un pré-contrôle dit ce qui bloquerait, réseaux et
  stockage sont mis en correspondance, les sauvegardes de Harvester servent
  quand les deux clusters partagent une cible (avec un mode d'arrêt court),
  une copie par la console sinon, rien ne reste à moitié fait, et le
  transfert montre son débit et le temps restant, avec un choix de vitesse
  qui dit ce qu'il coûte. Une archive se télécharge depuis la fenêtre qui
  l'a produite, et se dépose dans le magasin d'une autre console depuis le
  navigateur, vérifiée avant d'être gardée.
- **Reprise après sinistre entre deux clusters** : les VMs sont répliquées
  de façon asynchrone vers un second cluster Harvester par la cible de
  sauvegarde qu'ils partagent, avec un objectif de RPO par plan. Une phase
  de mesure recommande l'intervalle, un suiveur applique chaque sauvegarde
  sur des volumes de secours et montre le RPO réellement tenu, et une
  bascule planifiée (sans perte) ou non planifiée (source perdue, perte
  dite par VM) remet les VMs en route sur l'autre site. Ligne de commande
  et API de la console dans cette version.
- **Migrations VMware par Forklift** : la console installe Forklift sur un
  cluster, construit l'image VDDK depuis l'archive de VMware et la pousse
  dans votre registre, raccorde les serveurs vCenter (en reprenant ceux
  déjà déclarés pour les imports de VM) et montre leur inventaire, avec les
  VMs qui peuvent partir à chaud. Les VMs migrent ensuite à chaud par
  vagues : disques copiés pendant que les sources tournent, bascule
  immédiate ou planifiée, retour à la source, et une vue de toutes les
  migrations de tous les clusters.
- **Maintenance des nœuds, guidée** : un pré-contrôle dit quelles VMs
  migreront, lesquelles s'arrêteraient et ce qui bloquerait la vidange,
  puis la vidange est suivie jusqu'au bout.
- **Tout un cluster éteint et redémarré dans l'ordre** : huit étapes à
  l'arrêt, cinq au démarrage, chacune vérifiée avant la suivante, et seules
  les VMs qui tournaient reviennent.
- **Infrastructure en code et provisionnement** : déclarations Terraform
  gardées par la console, chacune avec son état et un plan lu avant
  d'appliquer, et fournisseur Harvester installé depuis la console ; la
  pile Cluster API, des clusters RKE2 créés depuis une fenêtre et les
  services qu'on y déploie ; Harvester installé sur
  une machine vierge par média virtuel Redfish, avec la configuration
  complète de l'installeur (agrégats, VLAN, disque de données, fichiers
  NetworkManager...) ou un fichier de configuration existant importé tel
  quel.
- **Des hôtes KVM à côté des clusters** : des hôtes libvirt déclarés avec
  une empreinte de clé épinglée, leurs VMs, pools de stockage et réseaux
  dans une même vue, et les gestes de cycle de vie (démarrer, arrêter,
  redémarrer, arrêt forcé, suspendre, reprendre) suivis jusqu'à l'état
  réel. La console VNC d'une VM passe par la connexion SSH de son hôte,
  mot de passe compris ; instantanés internes, clones complets et
  suppression avec la preuve qu'aucune autre VM n'utilise un disque.
  Les VMs se créent et se modifient dans la fenêtre des VMs Harvester
  (UEFI, Secure Boot, TPM, images liées ou copiées, cloud-init), chaque
  changement appliqué maintenant ou au prochain démarrage selon ce que
  permet libvirt, avec les gestes à chaud du menu de la VM. Images
  (téléversement, téléchargement, somme de contrôle), volumes, pools et
  réseaux se gèrent avec des garde-fous. Aucun agent sur les hôtes :
  `virsh` par SSH, aussi en ligne de commande.
- **Rapports d'audit sur plusieurs clusters** : un audit en lecture seule
  des VMs d'un ou de plusieurs clusters (matériel émulé, réglages Windows,
  agent invité, placement, réseau, surcharge des nœuds), lu avec vos propres
  droits et gardé en un seul rapport avec une partie par cluster ; ce qui
  n'a pas pu être lu est montré, jamais compté comme conforme. HTML dans un
  cadre isolé, téléchargements JSON et CSV, aussi en ligne de commande et
  hors ligne sur un paquet de support.
- **Scriptable** : le séquençage électrique s'exécute aussi en ligne de
  commande, pour les chaînes d'automatisation et les sites hors ligne, et
  chaque opération a sa simulation.

### Chaque événement conservé

- **Tout changement est une action** : elle reçoit un identifiant dès son
  lancement, ses étapes s'affichent en direct dans le dock en bas de chaque
  page, et son journal complet est conservé. L'historique se fouille par
  cluster, état, type ou n'importe quel mot.
- **Les changements faits ailleurs apparaissent aussi.** Espaces de noms,
  images et leurs téléversements, réseaux, volumes et VMs sont surveillés
  sur chaque cluster ; ce qui a été changé depuis l'interface Harvester,
  `kubectl` ou Rancher est enregistré de la même façon, y compris pendant
  que la console elle-même était arrêtée.
- **Rien n'est anonyme** : chaque ligne de journal nomme son cluster, et
  une action en échec garde l'erreur d'origine plutôt qu'un simple code de
  sortie.
- **Un contexte partagé** : notes collaboratives sur les clusters, les
  nœuds et les VMs, métriques Prometheus détaillées par cluster, et paquet
  de support anonymisé en un clic.

## À voir

De courtes vidéos tournées sur un vrai cluster de trois nœuds, sous-titrées.
Les attentes sont accélérées, avec le facteur affiché à l'écran ; rien
n'est coupé. Le tour est en haut de cette page ; chaque vidéo existe aussi
en anglais.

### De VMware à Harvester, à chaud (2:55)

Une VM qui tourne sur VMware, son système vivant à l'écran ; la source
vCenter, la vague copiée pendant que la VM tourne, les couloirs, une vraie
bascule ; puis le même système vivant sur Harvester, son compteur
d'écritures qui continue.

https://github.com/user-attachments/assets/ff3d4bf1-bfb0-43c5-a3b1-002c56441d7f

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.83.2/vmware-migration-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.83.2/vmware-migration-en.mp4)

### Plusieurs clusters (1:16)

Changer de cluster, dont un éteint, les déclarations et les comptes du cluster.

https://github.com/user-attachments/assets/b36638a5-0730-4462-a802-1b2489f65be9

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/multi-cluster-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/multi-cluster-en.mp4)

### Activité (1:12)

Toutes les actions conservées avec leur journal, et un paquet de support.

https://github.com/user-attachments/assets/8cbcdb4a-b28c-4ae9-8131-715f79dc4fc6

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/activity-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/activity-en.mp4)

### Machines virtuelles (1:17)

La liste des VMs, la création guidée, et la console intégrée.

https://github.com/user-attachments/assets/004ceee6-3fc4-4831-acd0-ffa89da6fe28

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/vms-console-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/vms-console-en.mp4)

### Instantanés (1:50)

Une VM photographiée, modifiée, puis restaurée.

https://github.com/user-attachments/assets/820edc4d-b990-49cc-80ad-042cc3364adf

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/snapshots-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/snapshots-en.mp4)

### Maintenance d'un nœud (1:43)

Le pré-contrôle, un hôte vidé pendant que ses VMs migrent à chaud, puis une VM déplacée à la main.

https://github.com/user-attachments/assets/5ae4a5e1-641f-4f51-ac12-575937f2d5ce

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/cluster-maintenance-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/cluster-maintenance-en.mp4)

### Stockage (0:54)

La place réellement disponible, et un volume dégradé expliqué pendant sa reconstruction.

https://github.com/user-attachments/assets/29dcbed0-0270-4e09-b10a-2ace9dca334a

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/storage-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/storage-en.mp4)

### Réseau (1:12)

Les réseaux, la fabrique physique, et le chemin d'une VM.

https://github.com/user-attachments/assets/ee424f77-3e39-48fb-b650-982235370212

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/network-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/network-en.mp4)

### Arrêt et redémarrage (2:16)

Tout un cluster éteint dans l'ordre, puis remonté.

https://github.com/user-attachments/assets/dd67751c-25fd-485e-8bd8-bffe3b638dfc

Télécharger : [français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/shutdown-startup-fr.mp4) · [anglais](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/shutdown-startup-en.mp4)

## Captures d'écran

| | |
|---|---|
| [![Vue Cluster](docs/assets/cluster.png)](docs/assets/cluster.png) | [![Activité](docs/assets/activity.png)](docs/assets/activity.png) |
| Vue Cluster, avec un pré-contrôle de maintenance | Activité : chaque action et son journal |
| [![Machines virtuelles](docs/assets/vms.png)](docs/assets/vms.png) | [![Console VNC](docs/assets/console.png)](docs/assets/console.png) |
| Les machines virtuelles d'un espace de noms | La console VNC intégrée |
| [![Stockage](docs/assets/storage.png)](docs/assets/storage.png) | [![Fabrique réseau](docs/assets/fabric.png)](docs/assets/fabric.png) |
| Le stockage, avec un volume en reconstruction | La fabrique physique du cluster |
| [![Arrêt gracieux](docs/assets/shutdown.png)](docs/assets/shutdown.png) | [![Bare-metal](docs/assets/baremetal.png)](docs/assets/baremetal.png) |
| Les huit étapes de l'arrêt | Bare-metal : découverte Redfish et installation sans intervention |
| [![Couloirs des migrations VMware](docs/assets/lanes.png)](docs/assets/lanes.png) | [![Mise à jour](docs/assets/update.png)](docs/assets/update.png) |
| Les vagues de migration VMware sur un même axe du temps | Mettre la console à jour, en ligne ou par archive signée |

Les captures montrent l'interface en anglais ; elle existe dans les cinq
langues.

## Démarrage rapide

```bash
# Sur le poste d'exploitation
tar xzf harvester-ops-<version>.tar.gz
cd harvester-ops-<version>
sudo ./install.sh                      # installeur interactif
xdg-open https://localhost:8090        # la console
```

Déclarer ses clusters depuis la console (Réglages, Clusters : un kubeconfig
et, pour les opérations électriques, une clé SSH), ou dans
`/etc/harvester-ops/config.yaml`.

Le séquençage électrique s'exécute aussi en ligne de commande, ce
qu'utilisent les scripts et les sites hors ligne :

```bash
harvester-status   --cluster prod
harvester-shutdown --cluster prod --dry-run
harvester-startup  --cluster prod
```

Voir [l'installation](docs/fr/installation.md) et la
[procédure opérationnelle](docs/fr/procedure-operationnelle.md).

## Comment c'est construit

- **Un moteur, deux entrées.** Les opérations qui doivent fonctionner sans
  la console (séquençage électrique, état) vivent dans des scripts bash
  lisibles (`bin/`), qui n'ont besoin que de `kubectl` et de `ssh`. La
  console (Flask, JavaScript simple, sans framework) lance ces mêmes
  scripts et ne les contourne jamais.
- **Hors ligne par construction** : un seul tarball avec sa somme SHA-256,
  les paquets Python et l'image du conteneur à l'intérieur ; rien n'est
  téléchargé à l'exécution.
- **Installé comme un service systemd** qui fait tourner un conteneur en
  lecture seule, construit sur SUSE BCI, sous un compte sans privilège.

## Testé sur de vrais clusters

Les tests unitaires et navigateur tournent à chaque modification (plus de
2 100 tests côté serveur et 390 dans le navigateur). Chaque fonctionnalité
est aussi exercée sur un vrai cluster avant d'être livrée : un cluster de
production à un nœud, un cluster d'essai à trois nœuds pour ce qui en
demande plusieurs (maintenance, migration, arrêt et redémarrage complets),
un second cluster d'essai pour les déplacements entre clusters, et un banc
VMware imbriqué (ESXi et vCenter) pour les migrations.
Les vidéos ci-dessus ont été tournées sur ce cluster d'essai, et leur
tournage a trouvé et corrigé des défauts qu'aucun cluster à un nœud ne
pouvait montrer ; le [journal des versions](CHANGELOG.md) raconte chacun
d'eux.

## Documentation

[Capacités](docs/fr/capabilites.md) ·
[Procédure opérationnelle](docs/fr/procedure-operationnelle.md) ·
[Architecture](docs/fr/architecture.md) ·
[Installation](docs/fr/installation.md) ·
[Bare-metal](docs/fr/bare-metal.md) ·
[Artefacts et registres](docs/fr/artefacts.md) ·
[Magasin de secrets](docs/fr/secrets.md) ·
[Rapports](docs/fr/rapports.md) ·
[Dimensionnement](docs/fr/dimensionnement.md) ·
[Dépannage](docs/fr/depannage.md) ·
[Journal des versions](CHANGELOG.md) (en anglais)

<details>
<summary>Contenu du tarball</summary>

```
harvester-ops/
├── README.md, README.fr.md, VERSION, CHANGELOG.md, LICENSE
├── install.sh, uninstall.sh        installeur interactif
├── web/                            la console
│   ├── app.py
│   ├── templates/, static/         interface en JavaScript simple
│   └── vendor/                     paquets Python (harvester-reports compris), pour les sites hors ligne
├── bin/
│   ├── harvester-shutdown.sh       moteur d'arrêt (8 étapes)
│   ├── harvester-startup.sh        moteur de démarrage (5 étapes)
│   ├── harvester-status.sh         état du cluster (texte ou JSON)
│   ├── harvester-audit.py          rapports d'audit des VMs (harvester-reports)
│   └── lib/common.sh               journaux, simulation, étapes en direct
├── container/Containerfile         FROM registry.suse.com/bci/python:3.11
├── images/harvester-ops-ui.tar     image OCI (podman load)
├── config/                         configuration d'exemple, unité systemd
└── docs/en/, docs/fr/
```

</details>

## Contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md) pour l'organisation du dépôt, la
mise en place et le circuit de publication. Chaque modification arrive
avec un test, une nouvelle `VERSION` et une entrée dans `CHANGELOG.md`.

## Licence

Licence Apache 2.0, voir [LICENSE](LICENSE).
