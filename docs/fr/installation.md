# Guide d'installation

## Pré-requis sur le poste opérateur

| Composant | Version | Pourquoi |
|---|---|---|
| OS | SUSE / openSUSE | Cibles supportées (dépendances installées via `zypper`) |
| `bash` | ≥ 4.0 | Scripts |
| `kubectl` | version mineure du cluster | Client API |
| `ssh` / `ssh-keygen` | OpenSSH 7+ ; `ssh-keygen -Y` (8.2+) pour les mises à jour, sinon l'image de la console vérifie la signature (1.87.2) | Extinction des nodes + vérification des signatures |
| `yq` | ≥ 4.0 (mikefarah) | Parsing config |
| `python3` | ≥ 3.9 | Helpers JSON + UI Flask |
| `podman` ou `docker` | récent | Requis uniquement pour l'UI web |

One-liner pour installer les dépendances :

```bash
sudo zypper install -y bash openssh-clients kubectl yq python3 podman
```

L'agent de mise à jour tourne sur l'hôte, hors du conteneur de la console.
L'installeur choisit un Python >= 3.9 (`python3`, ou `python3.9`–`python3.14`)
et inscrit son chemin absolu dans `harvester-ops-update.service`. Sans
interpréteur compatible, il refuse d'installer l'agent ; il ne change pas
l'alternative Python du système. Le Python du conteneur ne suffit pas.

L'installeur et l'agent conservent le moteur utilisé par l'unité installée
`harvester-ops.service`. Ajouter Podman à un hôte Docker ne change pas le
magasin d'images. Sur une nouvelle installation, Podman est préféré si les deux
sont présents. Le choix explicite `HARVESTER_OPS_CONTAINER_RUNTIME=docker` ou
`podman` est disponible, par exemple
`sudo HARVESTER_OPS_CONTAINER_RUNTIME=docker ./install.sh`. Un moteur choisi mais
absent provoque une erreur. L'agent transmet son choix à l'installeur de la
livraison et le conserve pour la sauvegarde de l'image et le retour arrière.

L'unité est générée pour le moteur choisi : `docker.service` pour Docker,
aucun service socket pour la CLI Podman.

Docker n'a pas `--passwd-entry`. Un helper de pré-démarrage, lancé en root,
reprend les comptes de l'image et ajoute le compte de service de l'hôte. Il
les écrit dans `/run/harvester-ops-nss/`, un répertoire de root que systemd
recrée à chaque démarrage (`RuntimeDirectory=`). Les fichiers sont montés en
lecture seule : SSH résout ainsi ce compte non root dans le conteneur. Rien
n'est écrit dans le répertoire d'état, qui appartient au compte de la console.

Les surcharges systemd de l'exploitant sont conservées et restent
prioritaires. Retirer les anciennes surcharges propres au moteur lors d'un
changement volontaire.

Un hôte Docker seul dont l'unité lance encore Podman ne peut pas changer de
moteur par une mise à jour depuis l'interface : l'agent refuse et donne la
commande à lancer. La lancer sur l'hôte, depuis la livraison extraite :
`sudo HARVESTER_OPS_CONTAINER_RUNTIME=docker ./install.sh --upgrade`.
De même pour un hôte mixte mis à jour depuis la 2.0.1 ou avant, dont l'agent
choisit encore Podman en premier : installer cette livraison une fois avec
`./install.sh --upgrade` sur l'hôte, puis passer par l'interface.

Quand le `ssh-keygen` de l'hôte ne connaît pas `-Y` (OpenSSH avant 8.2, comme
sur RHEL 8), l'agent de mise à jour fait vérifier la signature par le
`ssh-keygen` de l'image de la console installée (1.87.2) : un conteneur jetable,
sans réseau, au système de fichiers en lecture seule, qui ne voit que la
signature et les clés de confiance et lit l'archive sur son entrée standard.
Rien n'est téléchargé et le contrôle reste obligatoire.

Pour une installation existante dont l'unité utilise un ancien Python, une
correction sur l'hôte est nécessaire avant de recevoir ce correctif depuis
l'interface : définir `ExecStart` dans une surcharge systemd avec un Python
compatible (par exemple `/usr/bin/python3.12 /usr/local/bin/harvester-ops-update.py`,
précédé d'un `ExecStart=` vide), lancer `systemctl daemon-reload`, puis
réessayer depuis l'interface.

## Étapes d'installation

### 1. Récupérer et vérifier le tarball

```bash
sha256sum -c harvester-ops-1.0.0.tar.gz.sha256
tar xzf harvester-ops-1.0.0.tar.gz
cd harvester-ops-1.0.0
```

### 2. Lancer l'installeur

```bash
sudo ./install.sh
```

L'installeur est **interactif**. Il demande :

- Installer l'UI web ? (défaut : oui)
- Le premier compte de la console, nom et mot de passe (uniquement si UI) :
  il administre la console (1.57.0 ; il arrivait lecteur auparavant)
- TLS : générer un certificat self-signed ? (défaut : oui)
- Port d'écoute de l'UI (défaut : 8090)
- Service systemd pour l'UI ? (défaut : oui)

L'installeur va :

- Copier `bin/*` dans `/usr/local/bin/`
- Créer le compte système `harvester-ops` : le conteneur de l'UI web tourne
  sous ce compte, jamais en root
- Créer `/etc/harvester-ops/` (config, htpasswd, TLS, dossier clés ssh),
  lisible par le groupe `harvester-ops` et par aucun autre compte
- Créer `/var/lib/harvester-ops/` (historique des actions, notes, photo de
  la surveillance des clusters) et `/var/log/harvester-ops/`, qui
  appartiennent à ce compte
- Copier `config/config.yaml.example` → `/etc/harvester-ops/config.yaml` (si absent)
- Charger `images/harvester-ops-ui.tar` dans podman/docker
- Installer `config/systemd/harvester-ops.service` (si UI sélectionnée)

L'installeur pose aussi le paquet Cluster API et le provider Terraform
embarqués dans `/var/lib/harvester-ops` (1.51.0) : les onglets Cluster API
et Terraform marchent sans rien télécharger. Un paquet ou un provider choisi
ensuite depuis la console est conservé par les installations suivantes.

Depuis la 2.3.0, la livraison porte aussi le provider Terraform
`dmacvicar/libvirt` (Apache-2.0, version épinglée dans
`scripts/embedded-providers.env`, 0.9.9) pour les déclarations qui visent un
hôte KVM. `package.sh` le vérifie avant de l'embarquer : la signature GPG du
`SHA256SUMS` de la release, faite par la clé épinglée dans
`config/terraform-provider-keys/dmacvicar-libvirt.asc` (empreinte
`F6D373750D6F5983E70634DC0833E38C51E74D26`, la clé que publie le registre
Terraform pour ce provider), puis la somme de l'archive. L'installeur le pose
dans `/var/lib/harvester-ops/.local/share/harvester-ops/terraform-provider-libvirt`,
à la place de celui de la livraison précédente. Les deux providers sont
servis par un miroir local hors ligne, sous les deux noms de registre :
OpenTofu ne les télécharge jamais. L'onglet Installation de Terraform montre
sa version et son signataire.

Depuis la 2.6.0, la livraison porte les images du **registre d'amorçage**
dans `bundles/registry` : CNCF Distribution 3.1 dans l'image de SUSE
(`registry.suse.com/suse/registry:3.1`) et `registry.suse.com/bci/bci-busybox:16.0`
(l'image de la pod sonde qui vérifie un registre depuis le réseau des VMs,
2.6.1), toutes deux épinglées par empreinte dans `scripts/registry-bundle.json`.
`package.sh` les construit par `harvester-artefacts pack`, qui contrôle
chaque manifeste et chaque couche contre ces empreintes, puis écrit
`registry-images.tar` (l'archive que lit `ctr images import`),
`registry-images.json` (les noms épinglés) et leurs `SHA256SUMS`.
L'installeur vérifie `SHA256SUMS` et pose les trois fichiers dans
`/var/lib/harvester-ops/registry-bundle` ; une somme fausse les laisse de
côté, avec un avertissement. La console revérifie les sommes avant chaque
déploiement (`registry-images-missing` sinon), et `harvester-registry
deploy` importe l'archive sur les nœuds du cluster Harvester. Rien n'est
tiré d'Internet. Voir [artefacts.md](artefacts.md).

Depuis la 2.11.0, le paquet porte **harvester-reports** (Apache-2.0), la
bibliothèque d'audit de la section Rapports, en roue dans `web/vendor/`,
épinglée par sa somme SHA-256 dans `scripts/embedded-providers.env`
(`HARVESTER_REPORTS_VERSION`, `HARVESTER_REPORTS_SHA256`) et dans
`web/requirements-embedded.txt`. `package.sh` télécharge la roue depuis la
release GitHub (`scripts/fetch-harvester-reports.sh`, HTTPS seulement, ou
`HARVESTER_REPORTS_WHEEL=<fichier>` pour une copie déjà en main), vérifie la
somme contre l'épingle et s'arrête au moindre écart : rien de non vérifié
n'est empaqueté. L'image l'installe par `pip --no-index --require-hashes`
et refuse de se construire si `import harvester_reports` échoue, quand
`web/vendor/` porte des roues. Un paquet construit avec `SKIP_WHEELS=1` a un
`web/vendor/` vide : l'image se construit alors avec un avertissement, et la
section Rapports reste indisponible. Hors image,
`install.sh` copie la roue dans `/opt/harvester-ops/web/vendor/`, où la
console la trouve. Rien à installer à la main, rien de téléchargé à
l'exécution. `harvester-audit` rejoint les scripts dans `/usr/local/bin`.
Voir [rapports.md](rapports.md).

L'image de la console porte aussi `openssl` (CA et certificat du registre
d'amorçage) et `apache2-utils` (`htpasswd`, pour les entrées bcrypt de ses
comptes). Deux scripts rejoignent les autres dans `/usr/local/bin` :
`harvester-artefacts` (paquets) et `harvester-registry` (registres).
`harvester-artefacts pack`, `sign`, `verify` et `inspect` tournent aussi
sur toute machine connectée qui a Python 3 et, pour les signatures,
`ssh-keygen` 8.2 ou plus : y copier `bin/harvester-artefacts.py` et
`bin/lib/`.

### 3. Fournir les kubeconfigs et clés SSH

Pour chaque cluster à gérer :

```bash
sudo install -m 0640 -g harvester-ops /chemin/vers/prod-kubeconfig.yaml /etc/harvester-ops/kubeconfigs/prod.yaml
sudo install -m 0640 -g harvester-ops /chemin/vers/id_ed25519 /etc/harvester-ops/ssh/id_ed25519
```

L'UI web lit ces fichiers sous le compte `harvester-ops`, par son groupe.
Ne pas les réserver à root (`chmod 600`) : le service rétablit la lecture
par le groupe à chaque démarrage, et un fichier copié autrement est donc
corrigé par `sudo systemctl restart harvester-ops`. SSH accepte une clé
qui appartient à root et que le groupe peut lire.

### 4. Éditer la config

```bash
sudo $EDITOR /etc/harvester-ops/config.yaml
```

Déclarer chaque cluster avec son nom, le chemin du kubeconfig, les credentials SSH, et la liste complète des nodes (hostname, IP, rôle).

### 5. Tester la connectivité (read-only)

```bash
sudo /usr/local/bin/harvester-status --cluster prod
```

Vous devez voir les nodes, VMs et volumes Longhorn. Donnez le chemin
complet avec `sudo` : son `secure_path` peut ne pas contenir
`/usr/local/bin` (openSUSE, SLES), et `sudo harvester-status` est alors
introuvable.

Les outils de l'hôte ont besoin de `kubectl` et de `yq` sur l'hôte.
L'installeur n'y pose pas de `kubectl` de lui-même (2.11.2) : s'il manque et
que l'image de la console est chargée, il propose de copier celui de l'image
(version et somme épinglées à la construction) dans `/usr/local/bin`,
réponse **non** par défaut. Le binaire copié est comparé à la somme
`KUBECTL_SHA256` de `container/Containerfile` dans l'archive avant d'être mis
en place. Si la copie échoue, l'installation ou la mise à jour le dit par un
avertissement et continue. Plus tard : `sudo ./install.sh --install-kubectl`
depuis l'archive décompressée. Sans `kubectl`, les outils s'arrêtent avec le
code 2 et le disent ; ils ne disent plus « Longhorn non installé ».

### 6. Valider avec un dry-run

```bash
sudo /usr/local/bin/harvester-shutdown --cluster prod --dry-run --yes
```

Affiche toutes les commandes qui seraient exécutées, sans rien faire.

### 7. Démarrer l'UI web (si installée)

```bash
sudo systemctl enable --now harvester-ops
sudo systemctl status harvester-ops
```

Ouvrir `https://<host>:8090` dans un navigateur. Accepter le certificat self-signed, se logger avec les credentials définis à l'installation.

### 8. Déplacer des VMs entre clusters (facultatif)

Quand deux clusters ne partagent pas de cible de sauvegarde, une VM passe
par cet hôte : les nœuds du cluster cible viennent y chercher chaque disque
en HTTP, sur le port 8094 par défaut. L'ouvrir pour eux, ou choisir une
autre adresse et un autre port dans `config.yaml` :

```bash
sudo firewall-cmd --permanent --add-port=8094/tcp && sudo firewall-cmd --reload
```

```yaml
transfer:
  serve_address: 10.0.0.5:8094    # une adresse que les nœuds des clusters joignent
```

Les archives exportées sont gardées dans `/var/lib/harvester-ops/exports`
(le volume persistant du service), comme celles déposées depuis un
navigateur (1.47.0) : dimensionner ce volume pour la plus grosse VM qu'on
pense déplacer par fichier.


### 8b. Se connecter (1.57.0)

La console demande toujours qui vous êtes : il n'y a plus de mode ouvert
(`HARVESTER_OPS_AUTH=none` le rétablit pour les tests seulement, et tant
qu'aucun compte n'existe). On se connecte sur la page de connexion avec un
nom et un mot de passe ; la session est un cookie HttpOnly, et « Se
déconnecter » dans le menu du compte (en haut à droite) la ferme. Les
scripts et clients d'API gardent HTTP Basic.

- **Comptes** : celui de l'installeur (htpasswd) et ceux créés dans
  Réglages > Comptes de la console, gardés dans
  `/var/lib/harvester-ops/accounts.json` (empreintes bcrypt, mode 0600). Un
  administrateur les crée, choisit leur rôle (lecteur, opérateur,
  administrateur), réinitialise un mot de passe ou les supprime ; chacun
  change son propre mot de passe depuis le menu du compte. Chaque changement
  est inscrit dans l'Activité.
- **Premier démarrage sans aucun compte** (ni htpasswd, ni Rancher) : toute
  page mène à `/setup`, qui crée le premier administrateur. Il demande un
  jeton écrit dans `/var/lib/harvester-ops/setup-token` (mode 0600, le
  journal du service en donne le chemin) : seul qui administre le serveur
  peut le lire, si bien que personne ne prend la console en atteignant son
  port le premier.

### 9. Envoyer des images depuis le navigateur (facultatif, 1.63.0)

Un fichier d'image envoyé par le navigateur est gardé par la console, puis
offert une fois au cluster, dont les nœuds le téléchargent en HTTP depuis
cet hôte, sur le port **8092** par défaut. L'ouvrir pour eux, ou choisir un
autre port dans `/etc/harvester-ops/env` :

```bash
sudo firewall-cmd --permanent --add-port=8092/tcp && sudo firewall-cmd --reload
echo HARVESTER_OPS_IMAGE_UPLOAD_PORT=8192 | sudo tee -a /etc/harvester-ops/env   # un autre port
```

Le fichier attend dans `/var/lib/harvester-ops/image-uploads` et il est
effacé dès que l'image est importée (ou l'action annulée).
### 10. Connexion par Rancher (facultatif, 1.50.0, réglée dans l'interface depuis la 1.79.0)

Les personnes qui ont un compte Rancher Manager (2.12 et suivants) se
connectent à la console avec lui, et reçoivent les droits que Rancher leur
donne sur chaque cluster.

**Depuis l'interface (1.79.0)** : Paramètres > Connexion par Rancher, en
administrateur de la console. Ajouter un Rancher (un libellé, son adresse
`https://`, et son autorité de certification en PEM quand le certificat de
Rancher n'est pas signé par une autorité publique ; « ne pas vérifier TLS »
existe pour un banc), puis **Tester** : la console montre la version de
Rancher et ses fournisseurs d'authentification. Plusieurs Rancher peuvent
être réglés ; un changement vaut tout de suite, sans redémarrage.

- **Connexion directe** (active par défaut) : la page de connexion demande
  l'identifiant et le mot de passe Rancher, pour les fournisseurs à mot de
  passe (utilisateurs locaux, LDAP, OpenLDAP, Active Directory, FreeIPA).
  Rien à déclarer dans Rancher. La console obtient un jeton Rancher pour la
  personne, valable la durée de session (1 à 24 heures), s'en sert
  exactement comme du jeton de l'authentification unique, et le supprime
  dans Rancher à la déconnexion. La session n'est pas renouvelée : elle
  finit avec le jeton. Les fournisseurs sans mot de passe (OIDC comme
  Keycloak, SAML, GitHub) passent par l'authentification unique.
- **Authentification unique** (facultative) : **Enregistrer** demande une
  fois l'identifiant et le mot de passe d'un administrateur de Rancher. La
  console se connecte avec, crée son client OIDC dans Rancher (avec son
  adresse de retour, prise sur l'adresse du navigateur), garde le secret
  généré (0600) et se déconnecte ; les identifiants de l'administrateur ne
  sont pas gardés. Une personne déjà connectée à Rancher entre alors sans
  rien saisir. **Désenregistrer** retire le client de Rancher.
- **Chart Harvester RBAC** : la console dit si le chart `harvester-rbac` du
  catalogue `rancher-charts` est installé dans le cluster `local` de
  Rancher, et l'installe (action suivie, avec les identifiants d'un
  administrateur de Rancher, non gardés). Il apporte les rôles « View/Manage
  Virtualization Resources », pour les clusters et les projets. La console
  refuse en disant pourquoi quand l'exigence du chart sur Rancher ou
  Kubernetes n'est pas remplie (109.0.0+up0.1.1 : Rancher 2.14.x,
  Kubernetes avant 1.36).
- La page de connexion liste les Rancher (le dernier choisi en premier),
  jamais une adresse libre, et les comptes de la console en dessous. Un
  Rancher qui ne répond pas en trois secondes est montré indisponible et ne
  bloque pas la page.

Ces réglages vivent dans le répertoire d'état de la console
(`/var/lib/harvester-ops/rancher.d/<id>.yaml`, l'autorité et le secret du
client à côté, en 0600, chemins relatifs au répertoire d'état) : ils
suivent la console quand on la déplace (voir plus bas).

**Depuis `config.yaml` (1.50.0, toujours lu)** : la section ci-dessous
déclare un Rancher, montré en lecture seule dans l'interface (pastille
« config.yaml »). Il l'emporte sur un Rancher réglé dans l'interface à la
même adresse. Ajouter `direct_login: true` pour lui proposer aussi la
connexion directe. Pour l'authentification unique, déclarer la console
dans Rancher, sur son cluster local :

```bash
cat <<EOF | kubectl apply -f -
apiVersion: management.cattle.io/v3
kind: OIDCClient
metadata:
  name: harvester-ops
spec:
  description: console harvester-ops
  redirectURIs: ["https://console.example.com/auth/rancher/callback"]
  tokenExpirationSeconds: 600
  refreshTokenExpirationSeconds: 43200     # la durée d'une session
EOF
CID=$(kubectl get oidcclient harvester-ops -o jsonpath='{.status.clientID}')
kubectl get secret -n cattle-oidc-client-secrets "$CID" \
  -o jsonpath='{.data.client-secret-1}' | base64 -d \
  | sudo install -m 0600 /dev/stdin /etc/harvester-ops/rancher-oidc-secret
```

Puis dans `config.yaml` :

```yaml
rancher:
  url: https://rancher.example.com
  client_id: client-xxxxxxxx
  client_secret_file: /etc/harvester-ops/rancher-oidc-secret
  redirect_uri: https://console.example.com/auth/rancher/callback
  default_role: operator        # rôle console des non-administrateurs
  admin_groups: []              # groupes Rancher faits administrateurs de la console
  session_hours: 12             # à garder égal à refreshTokenExpirationSeconds
```

La console doit joindre Rancher, et chaque cluster doit être importé dans
Rancher pour qu'une personne de Rancher le voie. Les comptes locaux restent
utilisables ; l'arrêt et le démarrage d'un cluster leur restent réservés.

## Mettre harvops à jour (1.82.0)

Depuis la 1.82.0, la console se met à jour depuis l'interface : cliquer sur
le numéro de version, puis l'onglet **Mise à jour** (administrateurs).

- **En ligne** : la console lit `release.json` à sa source de mise à jour (les
  publications GitHub du projet par défaut ; un miroir interne est n'importe
  quel répertoire HTTP qui sert les mêmes fichiers : `release.json`,
  l'archive et sa `.sig`). **Vérifier**, puis **Télécharger** : l'archive et
  sa signature sont récupérées, la SHA-256 comparée à `release.json`, la
  signature vérifiée. La console suit `HTTPS_PROXY`.
- **Hors ligne** : fournir l'archive `harvester-ops-<version>.tar.gz` et sa
  `.sig` par le navigateur (écrites en flux sur le disque, jamais en mémoire).
- **Installer** : la console confie la version à l'**agent de mise à jour**
  de l'hôte (`harvester-ops-update.path` et `.service`, posés par
  `install.sh`). L'agent, root, revérifie la signature avec les clés de
  confiance de l'hôte, garde les fichiers et l'image en place, lance
  l'`install.sh --upgrade` de la version (scripts, image, fournisseurs
  embarqués, unités ; jamais la configuration, les comptes ni les
  certificats), redémarre la console et attend que la nouvelle version
  réponde. Sinon, il **remet la version précédente tout seul**. La page suit
  le redémarrage et se recharge ; l'issue reste dans l'Activité
  (`console-update`) et le journal de l'agent dans
  `/var/log/harvester-ops/update-*.log`.

Le redémarrage rend l'interface indisponible quelques secondes ; les clusters
ne sont pas touchés. L'installation est refusée tant que des actions tournent
(elles s'arrêteraient avec le redémarrage), sauf confirmation.

**Revenir en arrière (2.0.2).** La carte **Versions précédentes** du même
onglet revient à une version plus ancienne. Elle liste les archives préparées
signées et plus anciennes que la version qui tourne. Pour revenir en arrière,
fournir l'archive plus ancienne et sa `.sig` (page de publication de cette
version) comme pour une mise à jour hors ligne. **Revenir à x.y.z** ouvre une
fenêtre qui dit ce qui est gardé (configuration, comptes, certificats,
historique, dossiers et le reste de l'état ; les clusters) et ce qui est perdu
(tout ce qui a été ajouté ou corrigé après cette version, correctifs de
sécurité compris). Le retour ne part qu'une fois la version visée saisie. Il
suit ensuite le chemin d'une mise à jour : l'agent vérifie la signature, garde
les fichiers et l'image en place, installe la version plus ancienne, et remet
la version en cours tout seul si l'ancienne ne répond pas. La demande est
tracée dans l'Activité (`console-update:rollback`) ; l'API est
`POST /api/update/rollback` avec `{"archive": ..., "confirm": "<version>"}`
(administrateurs). L'agent efface sa sauvegarde après une mise à jour réussie :
une archive signée préparée est donc le seul chemin de retour. Deux limites :
avant 2.0.0, lire d'abord la note 2.0.0 « Rolling back to 1.101.x » du
CHANGELOG ; avant 2.0.2, la console ne tourne pas sous Docker, donc sur un
hôte Docker l'agent remet la version en cours.

**Revenir sous la 2.9.0 avec OpenBao.** Un retour arrière (ou une
installation qui autorise une version plus ancienne) vers une version
antérieure à la 2.9.0 est refusé avec `secrets-in-openbao` tant que le
magasin de secrets n'est pas local, qu'une classe est dans OpenBao ou qu'un
état OpenTofu est chiffré. Ramenez d'abord toutes les classes en fichiers
locaux, remettez en clair les états chiffrés et désactivez le magasin
([secrets.md](secrets.md#désactiver-changer-de-mode-revenir-à-une-console-plus-ancienne)).
`install.sh` lancé à la main avec une version plus ancienne n'est pas
gardé.

**Revenir sous la 2.10.0 avec B1.** Refusé avec `secrets-person-token-b1`
tant que B1 porte une méthode `jwt` d'un Rancher, un groupe, l'écouteur ESO
ou un cluster ESO : lancez d'abord `harvester-secrets person-token disable
--remove` et `harvester-secrets eso remove --all`. Permis avec un
avertissement en mode A.

**Revenir de la 2.6.0 à la 2.5.0.** La 2.5.0 ne connaît pas les registres.
Elle liste comme **invalides** un plan enregistré avec une phase Registre
active ou des `registries` sur une entrée de cluster (« coming in 2.6+: set
enabled: false », « unknown key »), et un modèle de cluster avec
`spec.registries`. Rien ne plante, mais ces plans et modèles ne se lancent
plus tant qu'ils ne sont pas corrigés. Avant de revenir, désactivez la
phase Registre et retirez les clés `registries` (ou gardez une copie de
ces plans pour les remettre après une nouvelle mise à jour). Les
répertoires `artefacts.d`, `artefacts` et `registries.d` sont ignorés par
la 2.5.0 ; un registre d'amorçage continue de tourner sur son cluster,
sans plus être montré (le supprimer d'abord depuis la 2.6.0 s'il n'est pas
voulu).

**Confiance.** L'agent n'installe qu'une archive signée par une clé de
`/opt/harvester-ops/update-signers` (livré avec la version installée), ou de
`/etc/harvester-ops/update-signers` si vous en écrivez un (il prévaut alors :
y mettre votre propre clé pour signer vos propres constructions). Une archive
non signée n'est acceptée que si root a écrit `allow_unsigned=true` dans
`/etc/harvester-ops/update.conf`. C'est la signature qui protège l'hôte :
l'agent exécute en root l'installeur de la version.

**Première fois.** Une console d'avant la 1.82.0 n'a pas d'agent : installer
la 1.82.0 avec `sudo ./install.sh` comme avant, ou `sudo ./install.sh
--upgrade` (non interactif, garde la configuration). Les versions suivantes
s'installent depuis l'interface. Une console lancée depuis les sources n'a pas
d'agent ; l'onglet le dit.

**À la main.** `sudo ./install.sh --upgrade` depuis une version extraite fait
la même installation sans l'interface ; `sudo harvester-ops-update.py
--status` montre la dernière issue de l'agent.

**Mises à jour de sécurité (1.98.1).** Chaque image est construite sur la
base SUSE BCI Python du moment (tirée à neuf à la construction) et son magasin
de certificats. La 1.98.1 est une version de sécurité : elle retire les
autorités eMudhra compromises en octobre 2026 (emSign ECC Root CA - G3, emSign
ECC Root CA - C3, emSign Root CA - C1) et met à jour OpenTofu et kubectl. Elle
s'installe comme toute autre version. Le CHANGELOG donne, pour chaque version
de sécurité, l'empreinte de l'image de base et les composants qui attendent
encore un correctif amont. Pour vérifier soi-même une image construite :
`python3 tools/release/check_image_trust.py localhost/harvester-ops:<version>`
(depuis les sources).

**Correctif de sécurité (2.8.3).** L'agent de mise à jour et
`install.sh --upgrade` travaillent en root dans `/var/lib/harvester-ops` et
`/var/log/harvester-ops`, qui appartiennent au compte de la console. Depuis
la 2.8.3, ils n'y suivent plus aucun lien : les fichiers s'ouvrent par
descripteur sans suivre de lien, s'écrivent sous un nom neuf puis sont
renommés, et changent de propriétaire sur leur descripteur. `status.json` et
le journal `update-*.log` de l'agent restent à root et la console les lit par
le groupe `harvester-ops`. Un lien trouvé à la place d'un répertoire dont
l'installeur a besoin est retiré et le répertoire recréé. La mise à jour
vers la 2.8.3 est encore faite par l'agent déjà installé : pour appliquer le
correctif tout de suite, installer la 2.8.3 avec `sudo ./install.sh
--upgrade`. Revenir à une version plus ancienne réinstalle son agent et son
installeur, sans ce correctif.

**Correctif de sécurité (2.11.1).** Lancés par root (avec `sudo`),
`harvester-shutdown.sh`, `harvester-startup.sh`, `harvester-status.sh` et
tous les outils qui lisent des déclarations de clusters ou d'hôtes se
relancent sous le compte `harvester-ops` avant de les lire : un kubeconfig
écrit par la console peut demander à `kubectl` de lancer une commande. La
relance ne garde aucune capacité (vérifié après le changement de compte),
a sa propre session sans le terminal de root comme terminal de contrôle,
un environnement minimal et aucun descripteur au-delà des trois standard.
Les signaux restent bloqués jusqu'à ce que le parent root puisse les
relayer ; Ctrl-Z est ignoré. Le port, l'utilisateur et la clé SSH sont
vérifiés et passés en arguments séparés. `python3` 3.6 (SLES 15, RHEL 8)
suffit à la relance des scripts. Ce qui change quand on lance un outil en
root :

- il n'utilise que ce que la console peut lire : donner un kubeconfig ou
  une clé lisible par root seul au groupe `harvester-ops` ;
- il n'utilise plus l'agent SSH de root, ses clés SSH par défaut, son
  `TMPDIR`, ni les variables d'environnement comme `DRY_RUN`, `VERBOSE` ou
  `KUBECONFIG` : passer l'option à la place (`--dry-run`, `--verbose`,
  `--kubeconfig`). Les réglages `HARVESTER_OPS_*`, la langue, le terminal
  et les mandataires sont gardés. Un script lancé avec `DRY_RUN` posé et
  sans `--dry-run` s'arrête (code 2) au lieu de s'exécuter pour de vrai ;
- les chemins relatifs donnés aux options de fichier (`--config`,
  `--spec`, `--spec-file`, `--kubeconfig`...) sont rendus absolus par
  rapport au répertoire courant avant la relance. L'outil travaille ensuite
  dans ce répertoire, ou dans `/` si `harvester-ops` ne peut pas y entrer :
  les autres chemins relatifs demandent cet accès, sinon les donner en
  chemin absolu ;
- le journal, le verrou du cluster et le marqueur Longhorn sont créés par
  `harvester-ops`, comme quand la console lance l'outil. Ils restent ouverts
  par descripteur sans suivre de lien : une défense en profondeur si un
  script tournait un jour en root sans la relance ;
- quand le script ne pose aucune question (`--yes`, pas de
  `--interactive`, ou une entrée standard qui n'est pas un terminal), son
  entrée standard est `/dev/null`. Les outils Python gardent la leur (`-`
  et les options `--*-stdin` y lisent des données). La sortie reste le
  terminal de root : poser `Defaults use_pty` dans le sudoers pour qu'un
  processus resté en arrière-plan ne puisse plus s'en servir une fois la
  commande terminée ;
- le trousseau de session du noyau reste celui de la session root ; les
  outils n'y rangent rien.

`install.sh` (installation et `--upgrade`) ajoute `harvester-ops` à
`/etc/cron.deny` et `/etc/at.deny` quand ces fichiers existent (il ne les
crée jamais : sur certains systèmes, cela ouvrirait cron ou at à tous les
autres comptes), prévient si un fichier allow le cite et désactive le
linger de ce compte : rien de lancé sous ce compte ne survit à l'outil.
Code de sortie 77 : le compte manque ou le changement de compte n'a pas pu
aller au bout. Revenir sous la 2.11.1 réinstalle les scripts sans ces
correctifs.

## Agent du magasin de secrets et OpenBao (2.9.0)

`install.sh` (installation et `--upgrade`) installe l'agent du magasin de
secrets : `harvester-secrets-agent.path` et `.service` (root, liste fermée
d'opérations, `ProtectHome=read-only`, `PrivateTmp=yes`) et
`harvester-secrets-rotate.timer` (toutes les heures : fichier de santé,
rotation du `secret_id` tous les 30 jours, rétention des anciennes clés et
des anciens volumes). Sans OpenBao, ils ne font que rafraîchir
`secrets-agent/health.json`. L'unité de la console crée
`/var/lib/harvester-ops-snapshots` à chaque démarrage s'il manque (au compte
de la console, avant le conteneur) et le monte dans le conteneur de la console pour les
instantanés de B1.

Pour le mode B1, construisez le paquet OpenBao avec votre compte de service
de l'Application Collection (`harvester-secrets bundle`, voir
[secrets.md](secrets.md#construire-le-paquet-b1)). Placez-le avec son
`.sha256` sous `bundles/openbao/` de la version avant de lancer
`install.sh` : il est vérifié et placé dans
`/var/lib/harvester-ops/secrets-agent/staged/`. Mise à jour ultérieure de
l'image OpenBao : `sudo /usr/local/bin/harvester-secrets upgrade-b1 --bundle
<file>`. Quand B1 est posé, `install.sh --upgrade` met en file un
rafraîchissement des politiques de l'agent et du jeton d'OpenTofu
(Paramètres > Magasin de secrets le montre fait).

Sur openSUSE, `sudo harvester-secrets` est introuvable (`secure_path` ne
contient pas `/usr/local/bin`) : employez `sudo
/usr/local/bin/harvester-secrets`.

### 2.10.0 : jetons personnels et écouteur ESO

La mise à jour vers la 2.10.0 ne change rien tant qu'un administrateur
n'allume pas les jetons personnels ou External Secrets. Avec B1 posé,
`install.sh --upgrade` met en file `b1-policies`, qui élargit la politique
de l'agent (méthodes jwt de la console, ses politiques de personne, de
groupe et ESO, ses groupes) sans redémarrer OpenBao, et lie le rôle de jeton
d'OpenTofu à `127.0.0.1/32`.

Pour External Secrets en B1, préparez l'écouteur ESO avant de l'allumer :

- une adresse IPv4 **statique** de l'hôte, joignable depuis les réseaux des
  nœuds des clusters enfants (l'unité se replie sur la boucle locale quand
  l'adresse manque au démarrage, et la console le dit en moins d'une
  heure) ;
- le port 8212 (par défaut) ouvert dans le pare-feu de l'hôte à ces seuls
  réseaux, par exemple
  `sudo firewall-cmd --zone=public --add-rich-rule='rule family=ipv4 source address=<réseau des nœuds enfants> port port=8212 protocol=tcp accept'`
  et la même avec `--permanent` ; la console ne modifie jamais le pare-feu ;
- un paquet B1 construit avec la 2.10.0 ou plus récente (un paquet plus
  ancien n'a pas l'écouteur dans son modèle et `upgrade-b1` le refuse tant
  que l'écouteur est allumé).

## Déplacer harvops vers un autre hôte

La console sépare deux répertoires, et les copier tous les deux suffit à
la déplacer :

- **La configuration de l'opérateur**, `/etc/harvester-ops/`, en lecture
  seule pour le service : `config.yaml`, `env`, `htpasswd`, et les
  kubeconfigs et clés SSH que l'opérateur y a posés pour les clusters de
  `config.yaml`.
- **L'état de la console**, `/var/lib/harvester-ops/`
  (`HARVESTER_OPS_STATE_DIR`) : tout ce que la console écrit d'elle-même.
  Les comptes de la console (`accounts.json`), les notes, l'historique des
  actions (`actions.db`), les clusters déclarés depuis la console
  (Paramètres > Clusters, installations bare-metal) avec leurs clés et
  kubeconfigs (`clusters.d/<nom>.yaml`, `ssh/`, `kubeconfigs/`, fichiers
  en 0600 dans des répertoires en 0700), les Rancher réglés dans
  l'interface (`rancher.d/`, 1.79.0), et les magasins (exports,
  archives VDDK, paquets Cluster API, inventaires de découverte).

Les chemins écrits dans `clusters.d/` et `rancher.d/` sont relatifs au répertoire d'état :
la copie fonctionne sur un autre hôte ou sous un autre chemin sans rien
réécrire. Un chemin absolu écrit par l'opérateur dans `config.yaml` reste
tel quel : garder les fichiers qu'il désigne au même endroit.

```bash
# ancien hôte
sudo systemctl stop harvester-ops
sudo tar -C / -cpzf harvops-move.tgz etc/harvester-ops var/lib/harvester-ops
# nouvel hôte, après install.sh de la même version
sudo systemctl stop harvester-ops
sudo tar -C / -xpzf harvops-move.tgz
sudo chown -R harvester-ops:harvester-ops /var/lib/harvester-ops
sudo systemctl start harvester-ops
```

Un cluster déclaré dans `config.yaml` l'emporte sur une déclaration de la
console du même nom (celle-ci est ignorée, avec un avertissement dans le
journal). Dans le service packagé, la console ne peut pas écrire
`config.yaml` : ses clusters portent une pastille `config.yaml` dans
Paramètres > Clusters et se modifient dans ce fichier ; les clusters
déclarés depuis la console y restent modifiables.

## Désinstallation

```bash
sudo /opt/harvester-ops/uninstall.sh
```

Supprime les binaires, l'unité systemd, l'image conteneur. Préserve `/etc/harvester-ops/`, `/var/log/harvester-ops/`, `/var/lib/harvester-ops/` et le compte `harvester-ops` sauf si `--purge` est passé.
