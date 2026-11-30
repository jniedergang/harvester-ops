# harvester-ops

**A modern console to run a set of SUSE Harvester clusters: every cluster
in one interface, everyday operations automated, every event on record.**

English · [Français](README.fr.md)

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/jniedergang/harvester-ops)](https://github.com/jniedergang/harvester-ops/releases/latest)
[![Tests](https://img.shields.io/badge/tests-2500%2B_passing-green.svg)](tests/)

> Independent open source project. Not affiliated with, endorsed by, or
> supported by SUSE.

https://github.com/user-attachments/assets/ab427a38-bc0a-4dbe-a5c9-2113cb5fdc0a

*A tour of the console, going down the left-hand menu (2:23). [Download](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/tour-en.mp4) · [en français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/tour-fr.mp4)*

## Why

Harvester's own interface works one cluster at a time. Running several
means going from one interface to the next, to `kubectl` and to scripts,
and nothing keeps track of who changed what, on which cluster, and when.

harvester-ops brings them together in one console built for day-2 work:
every cluster seen and operated from the same place, the everyday
operations turned into guided, repeatable actions, and every change
recorded, whether it was made from the console or somewhere else.

## What it is for

### Every cluster in one modern interface

- **All your hosts, one console.** Harvester clusters and KVM hypervisors
  are listed side by side in the menu, each with its state, its VM count
  and its own page; every screen has an address you can bookmark or share.
  A host that is powered off or unreachable says so within two seconds, and
  the others keep working.
- **Every VM of the fleet in one view, filed in shared folders**: VMs,
  containers and hosts go into folders written on the objects themselves,
  with the checks shown before each move, and Undo.
- **Views laid out one block per object**: hosts and the VMs they run,
  networks and what is attached to them, storage classes, volumes and the
  space really left on each disk, network cards, bonds and virtual
  switches.
- **The Harvester interface, and more.** Every Harvester menu is here,
  section by section: storage, networks and kube-ovn VPCs, add-ons,
  security, monitoring and logging, advanced settings, PCI/USB/SR-IOV
  devices, upgrades and VM imports, each with create, edit and delete in
  windows. A [parity table](docs/en/harvester-parity.md) tracks it
  function by function.
- **A console that stays live**: views refresh on their own, long
  operations stream their steps, consoles and editors open as windows kept
  in a bar, and a VM's VNC console can be watched by several people at
  once.
- **Five languages** (English, French, German, Spanish, Italian), light and
  dark themes, and a tooltip on every control.
- **Sign-in, roles and identities**: sign-in is required, with a console
  account or through Rancher, where each person acts with the rights
  Rancher gives them. Viewer, operator and admin roles, denied by default;
  Rancher projects, quotas and members managed from the console.

### Automation made simple

- **Virtual machines**: guided creation that checks the space left as you
  type, templates, several machines in one go, a cloud-init assistant,
  bulk start, stop and run strategy, snapshots and restore, live migration.
- **A VM moved to another cluster**, or exported to a file and imported
  elsewhere: a pre-check says what would block, networks and storage are
  mapped, Harvester's backups are used when both clusters share a backup
  target (with a short-stop mode), a copy through the console otherwise,
  anything left half-done is undone, and the transfer shows its
  throughput and time left, with a speed choice that says what it costs.
  An archive is downloaded from the window that made it, and added to
  another console's store from the browser, checked before it is kept.
- **Disaster recovery between two clusters**: VMs are replicated
  asynchronously to a second Harvester cluster through the backup target
  both share, with an RPO objective per plan. A measurement phase
  recommends the interval, a follower applies each backup on standby
  volumes and shows the RPO really held, and a planned failover (no loss)
  or an unplanned one (source lost, loss stated per VM) brings the VMs up
  on the other site. Command line and console API in this release.
- **VMware migrations with Forklift**: the console installs Forklift on a
  cluster, builds the VDDK image from VMware's archive and pushes it to
  your registry, connects vCenter servers (reusing those already declared
  for VM imports) and shows their inventory, with the VMs that can move
  warm. VMs are then migrated warm in waves: disks copied while the
  sources run, a switchover now or at a set time, rollback to the source,
  and one view of every migration across the clusters.
- **Node maintenance, guided**: a pre-check says which VMs will migrate,
  which would stop and what would hold the drain, then the drain is
  followed to the end.
- **A whole cluster shut down and started in order**: eight steps down,
  five back up, each one checked before the next, and only the VMs that
  were running come back.
- **Infrastructure as code and provisioning**: saved Terraform
  declarations, each with its own state and a plan read before it is
  applied, and the Harvester provider installed from the console; the
  Cluster API stack, RKE2 clusters created from a window and services
  deployed on them; Harvester
  installed on a blank machine over Redfish virtual media, with the
  complete installer configuration (bonds, VLAN, data disk, NetworkManager
  files...) or an existing configuration file imported as is.
- **KVM hosts next to the clusters**: libvirt hosts declared with a
  pinned host key, their VMs, storage pools and networks in one view, and
  the lifecycle gestures (start, shut down, reboot, force off, suspend,
  resume) followed until the real state is reached. The VNC console of a
  VM goes through the SSH connection of its host, password included;
  internal snapshots, full clones and deletion with proof that no other
  VM uses a disk. VMs are created and edited in the window of the
  Harvester VMs (UEFI, Secure Boot, TPM, linked or copied images,
  cloud-init), with each change applied now or at the next boot as libvirt
  allows, and the hot gestures of the VM menu. Images (upload, download,
  checksum), volumes, pools and networks are managed with guards. No
  agent on the hosts: `virsh` over SSH, also from the command line.
- **Audit reports across clusters**: a read-only audit of the VMs of one
  or several clusters (emulated hardware, Windows settings, guest agent,
  placement, network, node overcommit), read with your own rights and kept
  as one report with a part per cluster; what could not be read is shown,
  never counted as compliant. HTML in an isolated frame, JSON and CSV
  downloads, also from the command line and offline on a support bundle.
- **Scriptable**: the power sequencing also runs from the command line,
  for pipelines and airgapped sites, and every operation has a dry run.

### Every event on record

- **Every change is an action**: it gets an id the moment it starts, its
  steps stream live to the dock at the bottom of every page, and its full
  log is kept. The history is searchable by cluster, state, kind or any
  word.
- **Changes made elsewhere show up too.** Namespaces, images and their
  uploads, networks, volume claims and VMs are watched on each cluster;
  what was changed from the Harvester interface, `kubectl` or Rancher is
  recorded the same way, including what changed while the console itself
  was stopped.
- **Nothing is anonymous**: every log line names its cluster, and a failed
  action keeps the underlying error rather than a bare exit code.
- **Shared context**: collaborative notes on clusters, nodes and VMs,
  Prometheus metrics broken down by cluster, and an anonymised support
  bundle in one click.

## Watch it work

Short clips filmed on a real three-node cluster, with captions. Waits are
sped up, with the factor shown on screen; nothing is cut. The tour is at
the top of this page; every clip also exists in French.

### VMware to Harvester, warm (2:55)

A VM running on VMware, its guest system alive on screen; the vCenter source,
the wave copied while the VM keeps running, the lanes, a real switchover;
then the same system alive on Harvester, its write counter carrying on.

https://github.com/user-attachments/assets/434ce128-b815-4239-876c-42da9698c53d

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.83.2/vmware-migration-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.83.2/vmware-migration-fr.mp4)

### Several clusters (1:16)

Switching clusters, one that is powered off, cluster declarations and accounts.

https://github.com/user-attachments/assets/964161b5-ab87-4239-a723-e306a750760b

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/multi-cluster-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/multi-cluster-fr.mp4)

### Activity (1:12)

Every action on record with its log, and a support bundle.

https://github.com/user-attachments/assets/b2160f56-898c-43a5-bd64-9bd9ddd069e2

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/activity-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/activity-fr.mp4)

### Virtual machines (1:17)

The VM list, guided creation, and the built-in console.

https://github.com/user-attachments/assets/93eb79ae-f273-4680-838f-bb8b63b1e331

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/vms-console-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/vms-console-fr.mp4)

### Snapshots (1:50)

A VM snapshot taken, the VM changed, and restored.

https://github.com/user-attachments/assets/7a941e36-4a9f-44b5-8685-88a6eea3afba

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/snapshots-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/snapshots-fr.mp4)

### Node maintenance (1:43)

The pre-check, a host drained while its VMs live-migrate, then a VM moved by hand.

https://github.com/user-attachments/assets/dd1f9be7-ad56-41c7-9b14-56b22d0061f8

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/cluster-maintenance-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/cluster-maintenance-fr.mp4)

### Storage (0:54)

Space really left, and a degraded volume explained while it rebuilds.

https://github.com/user-attachments/assets/c9140310-0b35-4464-bc39-1b0c4b960876

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/storage-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/storage-fr.mp4)

### Network (1:12)

Networks, the physical fabric, and the path of a VM.

https://github.com/user-attachments/assets/35013956-4e3d-4811-a6e1-96f5b92485c9

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/network-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/network-fr.mp4)

### Shutdown and startup (2:16)

A whole cluster powered off in order, then brought back.

https://github.com/user-attachments/assets/ab02921e-259e-426b-aad1-f5e4a328877d

Download: [English](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/shutdown-startup-en.mp4) · [Français](https://github.com/jniedergang/harvester-ops/releases/download/v1.44.10/shutdown-startup-fr.mp4)

## Screenshots

| | |
|---|---|
| [![Cluster view](docs/assets/cluster.png)](docs/assets/cluster.png) | [![Activity](docs/assets/activity.png)](docs/assets/activity.png) |
| Cluster view, with a node maintenance pre-check | Activity: every action and its log |
| [![Virtual machines](docs/assets/vms.png)](docs/assets/vms.png) | [![VNC console](docs/assets/console.png)](docs/assets/console.png) |
| Virtual machines of a namespace | Built-in VNC console |
| [![Storage](docs/assets/storage.png)](docs/assets/storage.png) | [![Network fabric](docs/assets/fabric.png)](docs/assets/fabric.png) |
| Storage, with a volume being rebuilt | Physical fabric of the cluster |
| [![Graceful shutdown](docs/assets/shutdown.png)](docs/assets/shutdown.png) | [![Bare-metal](docs/assets/baremetal.png)](docs/assets/baremetal.png) |
| The eight shutdown steps | Bare-metal: Redfish discovery and unattended install |
| [![VMware migration lanes](docs/assets/lanes.png)](docs/assets/lanes.png) | [![Update](docs/assets/update.png)](docs/assets/update.png) |
| VMware migration waves on one time axis | Updating the console, online or from a signed archive |

## Quick start

```bash
# On the operations workstation
tar xzf harvester-ops-<version>.tar.gz
cd harvester-ops-<version>
sudo ./install.sh                      # interactive installer
xdg-open https://localhost:8090        # the console
```

Declare your clusters in the console (Settings, Clusters: a kubeconfig and,
for power operations, an SSH key), or in `/etc/harvester-ops/config.yaml`.

The power sequencing also runs from the command line, which is what scripts
and airgapped sites use:

```bash
harvester-status   --cluster prod
harvester-shutdown --cluster prod --dry-run
harvester-startup  --cluster prod
```

See [install](docs/en/install.md) and the
[operating procedure](docs/en/operating-procedure.md).

## How it is built

- **One engine, two ways in.** The operations that must work without the
  console (power sequencing, status) live in auditable bash scripts
  (`bin/`) needing only `kubectl` and `ssh`. The console (Flask, plain
  JavaScript, no framework) runs those same scripts and never goes around
  them.
- **Offline by design**: one tarball with its SHA-256 checksum, the Python
  wheels and the container image inside; nothing is fetched at run time.
- **Installed as a systemd service** that runs a read-only container, built
  on SUSE BCI, under an unprivileged account.

## Tested on real clusters

Unit and browser tests run on every change (over 2,100 backend tests and
390 browser tests). Each feature is also exercised on a real cluster
before release: a single-node production cluster, a three-node test
cluster for what needs several nodes (maintenance, migration, a full
shutdown and startup), a second test cluster for moves between clusters,
and a nested VMware lab (ESXi and vCenter) for migrations. The clips above were filmed on that test cluster,
and filming them found and fixed defects that no single-node cluster could
show; the [changelog](CHANGELOG.md) tells each story.

## Documentation

[Capabilities](docs/en/capabilities.md) ·
[Operating procedure](docs/en/operating-procedure.md) ·
[Architecture](docs/en/architecture.md) ·
[Install](docs/en/install.md) ·
[Bare-metal](docs/en/bare-metal.md) ·
[Artefacts and registries](docs/en/artefacts.md) ·
[Secret store](docs/en/secrets.md) ·
[Reports](docs/en/reports.md) ·
[Sizing](docs/en/sizing.md) ·
[Troubleshooting](docs/en/troubleshooting.md) ·
[Changelog](CHANGELOG.md)

<details>
<summary>What the tarball contains</summary>

```
harvester-ops/
├── README.md, README.fr.md, VERSION, CHANGELOG.md, LICENSE
├── install.sh, uninstall.sh        interactive installer
├── web/                            the console
│   ├── app.py
│   ├── templates/, static/         plain JavaScript interface
│   └── vendor/                     Python wheels (harvester-reports included), for airgapped sites
├── bin/
│   ├── harvester-shutdown.sh       shutdown engine (8 steps)
│   ├── harvester-startup.sh        startup engine (5 steps)
│   ├── harvester-status.sh         cluster state (text or JSON)
│   ├── harvester-audit.py          VM audit reports (harvester-reports)
│   └── lib/common.sh               logs, dry run, live step events
├── container/Containerfile         FROM registry.suse.com/bci/python:3.11
├── images/harvester-ops-ui.tar     OCI image (podman load)
├── config/                         example config, systemd unit
└── docs/en/, docs/fr/
```

</details>

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the layout, the setup and the
release flow. Every change comes with a test, a `VERSION` bump and a
`CHANGELOG.md` entry.

## License

Apache License 2.0, see [LICENSE](LICENSE).
