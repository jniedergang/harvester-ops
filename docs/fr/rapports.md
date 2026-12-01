# Rapports : audits des VMs d'un ou de plusieurs clusters

Depuis la 2.11.0, la console a une section de premier niveau **Rapports**,
entre Migrations et Ressources partagées. Elle lance un audit en lecture
seule des VMs d'un ou de plusieurs clusters avec l'outil public
[harvester-reports](https://github.com/jniedergang/harvester-reports)
(0.3.0 depuis la 2.11.1, 0.2.0 en 2.11.0), et garde le résultat en un seul rapport combiné : une partie par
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
Windows). Les rapports rangés par la 2.11.0 s'ouvrent et se téléchargent
comme avant. Rien n'est écrit sur les clusters.

## Lancer un audit

1. **Rapports > Nouveau rapport** ouvre une fenêtre avec les clusters que
   vous voyez. Cochez-en un ou plusieurs (20 au plus).
2. La console vérifie aussitôt chaque cluster coché, sans rien lancer :
   joignable ou non, ce que vos droits permettent de lister (**droits
   complets**, **droits partiels**, **injoignable**) et combien de règles ne
   seront pas évaluables. Un cluster partiel ou injoignable peut quand même
   être audité : le rapport dira ce qui n'a pas été lu.
3. **Informations invitées** (cochée par défaut) demande à l'agent invité de
   chaque VM en marche son système : une requête de plus par VM en marche,
   à décocher pour une grosse flotte. **Libellé** est facultatif
   (80 caractères), montré dans la liste.
4. **Lancer** démarre une action suivie `report-run:<id>` : elle apparaît
   dans le dock et dans l'Activité avec une étape par cluster (lecture,
   modèle, règles, fin). Les clusters sont lus l'un après l'autre.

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
elle-même). Le champ de filtre des VMs de la page de harvester-reports est
donc absent dans la console ; il marche dans le HTML téléchargé. Les liens
de documentation s'ouvrent dans un nouvel onglet, sans accès à la page de la
console.

Téléchargements : **HTML** (page autonome), **JSON** (toutes les données,
version de schéma 1 de harvester-reports), **VMs (CSV)** et **Constats
(CSV)**, tous deux avec une première colonne `cluster`.

## Droits : ce que voit un lecteur

L'audit lit chaque cluster avec **vos** droits, comme toutes les lectures de
la console :

- connecté par Rancher : votre session Rancher (le mandataire Rancher du
  cluster) ;
- compte local avec délégation d'identité (`roles.yaml`) : le kubeconfig de
  la console qui usurpe votre identité de cluster (`as` / `as-groups`) ;
- sinon : le compte de la console.

harvester-reports liste chaque sorte d'objet dans tous les namespaces. Une
personne dont les droits s'arrêtent à certains namespaces ne peut pas les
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
demandent Prometheus. La console ne passe pas d'adresse Prometheus en 2.11.0 :
elles sont toujours comptées non évaluables.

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
`report.json`, `report.html`, `vms.csv`, `findings.csv`, mode 0600,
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
accepte les connexions mais ne répond jamais coûte jusqu'à six fois
`kubectl_timeout_s` (une par sorte d'objet lue) : 6 minutes avec le défaut.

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
| `vm_parse_failed` | une VM n'a pas pu être analysée | vérifier sa définition |
| `metrics_failed`, `metrics_timeout` | une requête Prometheus a échoué | pas employé par la console en 2.11.0 |
| `bundle_no_yamls`, `bundle_file_unreadable` | paquet de support inutilisable | produire un nouveau paquet |
| `kubectl_missing` | pas de kubectl là où tourne l'audit | l'installer dans l'image |
| `config_invalid` | `reports-config.yaml` invalide | le corriger |
| `audit_crashed` | la bibliothèque a échoué ; un rapport simplifié est rangé | relancer, lire le journal de la console |
| `run_timeout` | plus long que `run_timeout_min` | auditer moins de clusters à la fois |
| `report_too_large` | rapport de plus de 64 Mio, non rangé | auditer moins de clusters à la fois |
| `partial_rights` | (vérification) certaines sortes ne se listent pas | des règles ne seront pas évaluables |
| `check_timeout` | (vérification) pas de réponse avant l'échéance | lancer l'audit quand même |

Le rapport HTML montre le message de chaque erreur, pas son code ; la page
de la console et le JSON donnent les deux.

## Ligne de commande

`harvester-audit` (dans l'image, et installé par `install.sh`) fait la même
chose sans la console et range au même endroit : ses rapports apparaissent
dans la section, auteur `cli:<utilisateur>`.

```
harvester-audit check  --cluster harv1 [--kubeconfig FICHIER] ... [--json]
harvester-audit run    --cluster harv1 [--kubeconfig FICHIER] --cluster harv2 ... \
                       [--no-guest] [--config FICHIER] [--label TEXTE] [--out DIR] [--no-store]
harvester-audit run    --bundle supportbundle.zip --cluster-name harv1
harvester-audit list   [--scope PORTEE] [--json]
harvester-audit export --id ar-... --file report.html|report.json|vms.csv|findings.csv --out FICHIER
harvester-audit delete --id ar-...
```

- `--kubeconfig` suit le `--cluster` qui le précède ; sans lui, le
  kubeconfig de la console pour ce cluster (`HARVESTER_OPS_CONFIG`).
  `KUBECONFIG` et `~/.kube` ne sont jamais lus.
- `--failed NOM=CODE` note un cluster non lu avec un code de la console (la
  console s'en sert pour un kubeconfig qu'elle n'a pas pu résoudre). Il est
  refusé avec `--bundle` et pour un nom absent des `--cluster`.
- `--out DIR` y écrit aussi les quatre fichiers (vérifié avant toute
  lecture) ; `--no-store` (avec `--out`) ne garde rien dans le répertoire
  d'état.
- `run --bundle` audite un paquet de support Harvester (zip ou répertoire)
  hors ligne. En 2.11.0, les paquets de support s'auditent par la ligne de
  commande seulement ; le dépôt par l'interface viendra plus tard.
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
changer les trois, puis lancer `./package.sh` : il télécharge la roue depuis la release GitHub
(ou prend `HARVESTER_REPORTS_WHEEL=<fichier>`), vérifie la somme et refuse
de construire au moindre écart. Rien n'est téléchargé quand la console
tourne. Voir [Installation](installation.md).
