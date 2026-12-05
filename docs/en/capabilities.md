# Capabilities

harvester-ops is a modern console to run a set of SUSE Harvester
clusters. It rests on three things: **every cluster in one interface**,
**everyday operations automated** (VMs, node maintenance, ordered shutdown
and startup, Terraform, Cluster API, bare-metal installs), and **every event
on record**, whether it was made from the console or elsewhere. This page
tours each capability area, what it does, and where it lives (command line
or web console).

Everything is **multi-cluster** (one `config.yaml` declares N clusters)
and every mutating operation is **tracked as an action** with live logs
and a retained history.

---

## 1. Power sequencing (CLI + console)

The original core, and the only part needed for a pure shutdown/startup
deployment. Available as auditable bash and mirrored in the console.

- **Graceful shutdown** — 8 ordered steps: pre-flight → etcd snapshot →
  optional VM snapshot → ordered VM stop → Longhorn maintenance → cordon
  → shutdown workers → shutdown control-plane. A failed safety check
  (etcd snapshot failure, VM volumes still attached) **aborts** the
  sequence in non-interactive mode; pass `--force` (or tick Force in
  the console) to continue past it. The Longhorn wait only tracks
  VM-attached volumes — volumes held by pods (monitoring, upgrade
  logs) stop with the node and are listed as ignored.
- **Startup** — 5 steps: power on first control-plane → power on the rest
  → wait for nodes Ready → restore cluster state → restart VMs in
  reverse-group order (parallel within a group). Nodes with a
  `wol_mac` in the config are powered on by **Wake-on-LAN** (no
  operator prompt); and only the VMs the shutdown actually stopped are
  restarted, each with its original run strategy — VMs deliberately
  stopped before the shutdown stay stopped. "Running" is read on the VM
  instance, not only on the run strategy (1.48.1): a VM powered off from
  its own system keeps `RerunOnFailure`, Harvester's default, and is no
  longer restarted; a running `Manual` VM is started again through the
  `start` subresource, restoring its strategy alone does not start it.
- **Longhorn replica rebuild restored to its own value (2.11.1)**: the
  shutdown records `concurrent-replica-rebuild-per-node-limit` before
  setting it to 0; the startup waits for Longhorn in a bounded window
  (`--longhorn-timeout`, `longhorn.restore_timeout`, 1200 s by default)
  and puts that value back, read back. When Longhorn is still not ready,
  the marker stays: the console completes the restore by itself once
  Longhorn is ready on the restarted cluster (tracked action
  `rebuild-restore`, under the cluster lock, kill-switch
  `longhorn.auto_restore_rebuild: false`), or an administrator does with
  **Re-enable replica rebuild** in the overview, or
  `harvester-startup.sh --restore-only`. The overview and the host menu
  say when rebuild is disabled, including a 0 set by someone else (never
  changed by the console on its own; a startup still puts back 5). Run as
  root on the host, the shutdown and the startup never open the marker,
  the cluster lock or their log by path (security fix of 2.11.1).
  Verified by tests against a simulated cluster; a real cold boot was not
  replayed for this release.
- **VM ordering groups** — VMs stop/restart in configurable groups:
  sequential *between* groups, parallel *within* a group, with per-group
  priority.
- **Invariants enforced**: no Longhorn data loss, no etcd quorum loss
  mid-shutdown, graceful ACPI stop before storage detaches.

→ Full step-by-step reference: [operating-procedure.md](operating-procedure.md).

```bash
harvester-status   --cluster prod
harvester-shutdown --cluster prod --interactive
harvester-startup  --cluster prod
```

## 2. VM lifecycle (CLI partial, console full)

Manage KubeVirt virtual machines without leaving the console.

- Per-namespace VM list with `runStrategy` and VMI phase.
- Bulk start/stop via `runStrategy` (single VM or whole namespace).
- **Snapshots** — create a `VirtualMachineBackup` (type=snapshot) per VM.
  **Guided restore**: restoring offers to take a safety snapshot of the
  current state first and to stop the VM automatically (both on by
  default), so the whole "snapshot the live state, stop, roll back" is
  one tracked action — and if the rollback was a mistake, the safety
  snapshot brings back exactly where you were.
- **Create virtual machines**: a Create button on the VM tab opens an
  overlay carrying *every* setting a VM has, because it replays the eight
  sections of the editor rather than offering a reduced form: anything you
  can edit, you can set at creation. Name, namespace, how many (above one,
  names are numbered web-01, web-02, and each instance gets its own PVCs),
  and whether to start once created. "Validate only" asks the cluster to
  check the manifest without creating anything, and the configuration can be
  saved as a reusable Harvester template. The disk editor shows the room
  left per storage class, which is not the "available" figure Longhorn
  displays: its scheduler applies two constraints at once and the tighter one
  decides, replicas included, and what the other disks of the same VM already
  request is subtracted. Disk sizes are proposed from the image's virtual
  size, and creation can start from an existing Harvester template. A new
  disk starts as a bootable one from an image (the next ones as blank data
  disks), never as an existing volume to attach, which is the rare case and
  the only one with no size and no storage class to choose. For an image
  disk the storage class is shown but locked: it is the image's own class
  that carries the backing image, and picking another would give an empty
  disk. Blank disks let you choose it freely.
- **Is this VM on the right network, through the right card?** The VM
  editor's Network section has a Connection path tab beside the interface
  editor. It draws the chain from the VM down to the copper: vNIC, the
  attachable network, the bridge, the bond, the physical card, each hop
  carrying what is known of it, with what is declared kept apart from what
  is running because a gap between the two is what you are looking for. Two
  probes run only when asked, since each is an SSH round trip: one resolves
  the exact host port carrying this VM by matching its MAC inside the pod
  network namespaces, the other listens briefly on the physical card for an
  LLDP advertisement and reports which switch and which port answered. A
  stopped VM shows its declared path, labelled as such.
  The LLDP probe reports the switch name, the port (description and
  identifier), the switch's management address, its chassis and its
  description, one per line. Verified against real frames on the
  three-node test cluster, whose host bridge emits LLDP; the production
  LAN switch emits none, and the probe says so after listening.
- **Migrate** (1.45.0): one window, three destinations. **Another node**
  of the same cluster is the live migration (the VM keeps running, with
  pre-flight migration-info checks); **another cluster** and **a file** are
  described below.
- **VNC console** — full graphical console in the browser (noVNC over a
  WebSocket relay to the KubeVirt `vnc` subresource). Shows the whole
  boot — firmware, GRUB, kernel — thanks to an auto-retry loop that
  attaches as soon as qemu exposes the display; keyboard/mouse,
  Ctrl-Alt-Del and fit-to-window/1:1 scaling included; the console
  title bar also carries VM power controls (start / graceful stop /
  hard reset, through the VM's `restart` subresource like `virtctl restart`,
  so it restarts VMs whatever their run strategy) and shortcuts to the
  snapshot manager and VM settings. Consoles open on a VM that is reset
  reattach by themselves once it is back. Access is
  gated by short-lived single-use tickets issued by an authenticated
  endpoint; the kubeconfig needs `get virtualmachineinstances/vnc`
  (checked by the permissions matrix).
  **Several people can use the same console at once.** KubeVirt accepts
  a single VNC connection per VM and closes the previous one when another
  arrives, so the console holds one connection per VM and shares it
  between every browser: everyone sees the same screen and can type and
  click, and the status line says how many people share it (and who,
  when accounts are configured). To make a newcomer able to join at any
  moment, the shared connection uses stateless encodings (Hextile, Raw);
  the QEMU keyboard extension is kept, so a non-US keyboard such as AZERTY
  still types right. When another client outside the console takes the
  display (the Harvester UI, for example), the console says so and stops
  instead of taking it back in a loop; **Take it back** reconnects on
  demand, and the other consoles of the session rejoin by themselves.
  With identity delegation on, every person joining is checked by the
  cluster under their own identity (`get virtualmachineinstances/vnc`),
  and the connection to KubeVirt carries the impersonation.
- **Inline edit** — change CPU / memory and the cloud-init payload,
  then apply. **Disks and network interfaces get visual editors**
  (v1.8.0): one card per disk/NIC with dropdowns fed by the live
  cluster (existing PVCs, Harvester images, storage classes, multus
  networks). New disks — blank or from an image — are created through
  Harvester's `volumeClaimTemplates` mechanism; bus, boot order,
  cdrom, bridge/masquerade binding, NIC model and MAC are all
  editable, with client-side validation plus server dry-run. A raw
  JSON fold remains for exotic specs. A **Firmware** tab covers boot
  mode (BIOS / UEFI / UEFI + Secure Boot, pulling in the SMM feature
  Secure Boot requires), TPM 2.0 with persistent state, machine type
  and firmware serial — what modern guests such as Windows 11 or
  SLE 16 refuse to boot without. **Compute** adds the hot-plug ceilings
  (max CPU sockets, max guest memory), the CPU model
  (host-model / host-passthrough) and, behind a fold, the scheduling
  reservations. **General** edits the guest hostname and the Harvester
  tags (`tag.harvesterhci.io/*`). Disks carry their fine options
  (serial, cache mode, shareable, read-only, dedicated I/O thread) and
  NICs a boot order for **PXE booting** — the boot sequence is shared
  between disks and NICs, and a clash is caught before it reaches the
  apiserver. A **Placement** tab pins the VM with a node selector,
  adds tolerations, and keeps it away from (or next to) VMs carrying a
  given tag; the node affinity Harvester manages for networking is shown
  read-only and left untouched, and CPU pinning (dedicated placement,
  isolated emulator thread, NUMA passthrough) sits in Compute. The
  Firmware tab also carries the
  **devices**: serial console, graphics, memory balloon, USB tablet
  pointer and watchdog — each written only when it differs from the
  KubeVirt default.

**PCI passthrough and SR-IOV**: the picker lists the devices Harvester
discovered as address, node and driver; only a device claimed in Harvester
(driver `vfio-pci`) can be used, and the console never claims one itself.
Verified on the three-node test cluster with emulated hardware (a virtual
IOMMU): a network card, and an SR-IOV virtual function of another card,
chosen in the editor, reached the guest's PCI bus. On Harvester, SR-IOV
goes through such a virtual function passed through as a PCI device. A real
GPU has not been tried. **Shipped but not verified** (stated in the UI, in
the warning style): the macvtap and SR-IOV interface bindings of KubeVirt,
which need components Harvester does not ship. Everything else on this page
was exercised for real. The Cloud-init tab gains an
  **assistant** (v1.8.1) that generates clean cloud-config and
  network-data v1 YAML into the editors — hostname, users (password,
  passwordless sudo, Harvester SSH keys or raw public keys), packages,
  run commands, DHCP or static addressing — review, then save.
  Common-value fields offer a dropdown of suggestions that never
  blocks free input, and added list items are auto-named to avoid
  duplicating a sibling (eth0 taken, next is eth1).

CLI exposes the start/stop subset via `harvester-status`/`-shutdown -N <ns>`.

### Every VM of every cluster in one list (1.85.0)

**Virtual machines** is a group of two entries: **Current cluster's VMs** (the
VMs of the cluster chosen at the top, by namespace, as before) and **All
clusters VMs**, every VM of every declared cluster in one table with a
**Cluster** column.

- Each cluster is read in parallel, with the identity of the person signed
  in. A cluster that is off, unreachable, refuses the read or has no access
  in this session is shown as such on its chip, without holding the others.
- A cluster that Rancher hides from the person gets no chip and its name is
  never shown. The view only says how many clusters are not shown
  ("Clusters not shown: 2"), like the hosts menu. The same rule holds for
  Containers, GPU and Migrations of the whole fleet.
- **Filters**: cluster chips (one or more, or All clusters), state (running,
  stopped, starting, paused, failed, other), namespace, and free text (name,
  IP, node, cluster, label `key=value`). **Sort** on any column, both ways.
  Filters and sort are remembered by the browser. The list refreshes every
  15 seconds while it is on screen.
- **Gestures**, with the cluster of the row: one **⋮** button per row
  opens the actions menu (start or stop, console, settings, notes, move to
  folder at the top, then the full Harvester menu). The
  **selection can span clusters**: start, stop, restart, force stop and
  migrate go cluster by cluster, each gesture a tracked action.

Checked for real on five clusters (two physical, two nested, one off): 19
VMs read in 40 ms from the shared reads, a VM of `harvlab` stopped from its
row, then started again from a bulk action, `kubectl` confirming each step.

### One row for Harvester and KVM VMs (2.0.0)

`GET /api/vms-all?kinds=harvester,kvm` lists the VMs of every cluster and
every KVM host in one list (without `kinds`, the answer is the one of
1.85.0). Each row keeps its own fields and gains the same common fields
whatever its family: `kind` (`harvester` or `kvm`), `source` (cluster or
host), `namespace` (null for KVM), `name`, `phase`, `cpu`, `memory_bytes`,
`node`, `ips`, `labels`, `uuid`, `key` (`harvester/<cluster>/<ns>/<name>`,
`kvm/<uuid>`: a renamed domain keeps its key), `folder` and `folder_source`
(`vm` when the object carries it, `console` when only the console keeps it,
null). libvirt states become phases: running, idle and blocked are
`Running`, shut off `Stopped`, paused and pmsuspended `Paused`, crashed
`Failed`, in shutdown `Stopping`, anything else `Unknown`. `sources` gives
one state per cluster and host; a KVM host whose folders could not all be
read says so in its `error`, and those VMs keep the folder the console last
knew. A folder annotation that is not a valid path is ignored and listed in
`folder_warnings`. Checked for real on harv1, gpudemo and node2: 21
Harvester and 16 KVM VMs, the UUIDs equal to `virsh list --all --uuid
--name`.

### Folders on the command line (2.0.0)

`bin/harvester-folders.py` creates, renames, moves and deletes folders and
files objects in them (VMs, container workloads, hosts). The windows of the
console (to come) launch it as a tracked action; it also runs alone, on an
air-gapped host, with the standard library only.

```
harvester-folders.py [--db F] [--json] [--as USER] [--role viewer|operator|admin] [--id=ACTION] COMMAND
  tree
  create --parent <id or /> --name N
  rename --id I --name N [--spec F]          renames, then rewrites every object inside
  move-folder --id I --parent <id or /> [--spec F]
  delete --id I [--spec F]                   refused while anything is filed inside
  assign --to <path or unfiled> --spec F     one journal line per object
  resume --action A --spec F                 lines not done yet (interrupted, host down)
  undo --action A --spec F                   back to the state before; conflicts said
  apply-rename --id I --spec F               objects left under the former path
  write-back --folder I --spec F             console-only filings the person may now write
  empty-into --folder I --to <id or unfiled> --spec F
                                             moves the content (objects, subfolders), then deletes
```

Before writing, the command reads the folder the object carries now
(`kubectl get`, `virsh metadata`, the declaration): the journal keeps that
exact value, which Undo puts back even when the object was filed outside the
console since the last read. Undo and Resume read the object again too:
when it now carries a folder that is neither the one the action left nor
its target (filed elsewhere outside the console, or its annotation
removed), it is left as is and counted as a conflict. An object the person
cannot read, or that no longer exists, is never filed (its line fails). `empty-into` moves the
objects of a folder to the target, its subfolders under it (under the root
for `unfiled`), then deletes the folder in the same action; nothing moves
when a subfolder cannot go there (name taken, limits), and the folder stays
while anything is left inside.

`delete` (2.0.2) purges the entries of objects proven gone before it
deletes: a KVM host or a cluster no longer declared, a domain its host says
is gone (`failed to get domain`), a VM or a workload the cluster answers
`NotFound` for, read with the person's identity. Each purge is a `done`
journal line (`to_path` empty, message `purged: <reason>`) and a step.
Any other entry blocks with its reason (object present, object the person
cannot see, host unreachable, read error, any other "not found" text such
as a missing kubeconfig context), and nothing is purged then. From the
console, the request carries the clusters the person sees and their
kubeconfigs: a cluster Rancher hides is never read, and never with the
console's own kubeconfig. A purged entry the person does not see (a cluster
removed from the configuration) is counted, not named. Undo creates the folder again and puts
everything back; when a folder cannot go back (its name taken since, its
former parent gone), its objects stay with it and are counted as
conflicts. Resume replays the folder lines not done yet: a subfolder move
cut by a console stop, or the final delete once the last object has moved. An object the person does not see (a cluster Rancher hides
from them, a namespace they cannot read) is never named in the steps, the
output or `--json` of a rename, move, emptying, undo or resume: such objects
are counted in one step ("2 other objects not shown to you: 0 done, 2
failed"). From the console, `visible` in the request lists the keys of the
person's own fleet reads (plus the objects they chose for `assign`); an
object the person could read during the action is named too. Without
`visible` (the command line of an operator), every object is named.

The request (`--spec`) lists the objects, each with `kind` (`harvester`,
`container`, `kvm`, `host`) and its fields (`cluster`, `namespace`, `name`,
`workload_kind`, `host`, `domain`, `uuid`, `family`), `write` (false when
the person may not write the object) and, from the console, the kubeconfig
prepared for the person per cluster. The write on the object: an annotation
patch checked first by the server in dry-run (a webhook refusal fails that
line and the others go on), `virsh metadata` with `--config` and `--live`
when the domain runs (a transient domain is written live and also kept by
the console), the `folder` field of the host declaration. When the person
may not write the object, or the RBAC refuses the patch (`cannot patch
resource`), the filing is kept by the console only; a webhook or quota
refusal, even with the 403 code, fails the line with its reason; an object that carries a folder the person cannot
change keeps it. While a rename or move still has objects to rewrite (in progress, or
failed for an object the person could not see), a fleet read shows those
objects under the new path and never recreates the former folder;
`apply-rename` rewrites them and removes a former folder left empty. A
viewer reads the tree and changes nothing; without `--role` the command runs as a viewer. Exit codes: 0
done, 1 refused or an object failed, 2 invalid request (name, path, depth,
length, unknown object). With `--json`, every error exit prints one object
`{"ok": false, "error", "kind"}` on stdout; an unexpected error is told by
its type only, without trace or path.

Checked for real: on harv1, a stopped then running VM and a Deployment
filed, moved, undone and unfiled (annotation read back by `kubectl`, VM
generation and VMI unchanged, no restart condition; a Deployment's
generation goes up by one on any annotation change, as Kubernetes does,
without a new ReplicaSet), a service account with the view role kept to
the console, then written back with an operator kubeconfig; on node2, a
diskless test domain filed while shut off and while running, the folder
kept through a restart and by a clone, then removed; the 15 other domains
byte for byte unchanged.

### Virtual machines view, folders and the Folders view (2.0.0)

**Virtual machines** (`#vms`) lists every VM of the fleet, Harvester and
KVM, from `/api/vms-all?kinds=harvester,kvm`: host, family badge,
namespace, state, CPU, memory, IP, node and folder, with a **console**
badge when only the console knows the filing (the person may not write the
object) and a **DR** badge linking to the replication contract that holds
the VM. Source chips, state, namespace and text filters and the column sort
are kept from 1.85. The table draws the first 300 rows of the filtered and
sorted list; **Show 300 more** adds the next ones. The selection, **Select
all** and dragging act on the whole filtered list, not only on the rows
drawn. The text filter applies 150 ms after the last key, and a refresh that
brings the same list redraws nothing (only the rows that changed are
redrawn otherwise). Each row has a single **⋮** button; the gestures that
were row buttons until 2.0.2 (start or stop, console, settings, notes, move
to folder) sit at the top of its menu, available before the VM state is
read, with the same roles and greyed reasons. The menu is one shared element
and works from the keyboard (Enter opens it, arrows move, Escape closes it
and gives the focus back to the button). Since 2.0.4 the **⋮** column stays
on the right edge of the table when the table scrolls sideways (a light
shadow shows that columns pass under it), here as in the VM list of a host
(Harvester or KVM) and in Containers. Names stay on one line: a host,
namespace or VM name longer than its column ends with an ellipsis and shows
in full when hovered. At 1,440 px with the menu pinned, Host to Folder fit
without scrolling. Measured in headless Chromium, a
full redraw of the 300 rows (new sort): 0.22 s with 2,000 VMs and 0.23 to
0.29 s with 10,000 (2.0.2: 0.5 to 0.57 s and 0.9 s, the cost being the six
icon buttons of each row; 1.x: 3.6 s for every refresh and every key at
2,000). A render without change takes about 0.05 s. The row menu follows
the family: the Harvester VM menu, or for a KVM VM the menu of its host
page (since 2.2.2): start, shut down, reboot, suspend, resume, force off,
console, snapshots, clone, delete and **Edit**, greyed with the same reasons
(role, state, transient VM), then **Move to folder** and **Open on its
host**. A gesture reports in the view, and force off asks for confirmation
there. Start, stop, restart, force stop and migrate of a
selection apply to its Harvester VMs.

On the left, a panel with two modes, like vCenter. **Folders**: All VMs,
Unfiled (both cannot be changed) and the shared tree with, per folder, the
VMs you see inside (subfolders included; a VM hidden by your rights is
never counted). A folder created again by a fleet read from the objects
that name it carries a **from objects** badge. **+ Folder**, **Rename** and
**Delete** edit in place (Enter confirms, Escape cancels, no browser
prompt). Deleting an empty folder asks in the panel; a non-empty one opens
**Move the content of...**: pick a target folder or Unfiled, its objects and
subfolders move there, then the folder is deleted, in one action that Undo
reverses. **Hosts**: VMs grouped by family then by host, read-only;
`#vms/host/<family>/<host>` opens it on one host. `#vms/host/kvm` keeps the
view of all KVM VMs with their gestures.

To file: drag one row, or a selection, onto a folder (Unfiled takes them
out), or use **Move to folder** on a row or on the selection, with a folder
search. The window shows the server's checks object by object before its
button: written on the object, kept by the console only, or will fail (the
reason is said); objects that would fail are left out. Filing a host (from
the hosts index) offers **Also file its N VMs**, unchecked: a host never
files its VMs by itself. Each gesture is a tracked action; the dock offers
**Undo** once it ends, and the Activity tab afterwards (greyed with the
reason for a viewer). A viewer sees the folders and their content, every
filing control is greyed with the reason, and rows are not draggable.

**Folders** (`#folders`, `#folders/<id>`, first entry of the side menu)
shows a folder's content in three groups (VMs, containers, hosts), each
opening its own view filtered on the folder: `#vms/folder/<id>`,
`#containers/folder/<id>` and `#hosts/folder/<id>`, subfolders included.
Containers and the hosts index have a Folder column and **Move to folder**
(container menu for Deployments, StatefulSets, DaemonSets and CronJobs; a
button per host).

Checked for real on harv1 and node2 with a console of the development tree
(own port, copied configuration, own state, temporary admin, operator and
viewer accounts): a stopped test VM filed by drag and drop, a test KVM
domain and a Deployment by the menu, then `/Essais` renamed `/Essais2`
(three objects rewritten), undone from the dock, and emptied into Unfiled
(its subfolder moved to the root) then deleted, that emptying undone (the
folder created again); an annotation set with kubectl behind the console's
back put back exactly by Undo; a host declared by the console and a
config.yaml cluster (console only) filed and put back; a viewer with every
control greyed and a 403 on a direct call. Each write read back with
kubectl and virsh; the VM's generation never changed, the Deployment's rose
by one per annotation change (Kubernetes behaviour), nothing else changed;
the other 15 domains of node2 byte for byte the same.

### Folder routes and checks before a gesture (2.0.0)

The console launches `harvester-folders.py` as a tracked action, with the
person's role (`--role`, never the default) and the kubeconfig prepared for
the person per cluster (impersonation and Rancher included; never in a
response nor in the command line shown). Routes are under `/api/folders`,
not under `/api/clusters` (admin only): every change needs the operator
role, reading is for everyone.

| Route | What it does |
|---|---|
| `GET /api/folders` | the tree, each folder with its `origin` (`console`, or `objects` when a fleet read created it from the objects naming it) and `counts` `{vms, containers, hosts}`, subfolders included, limited to what the person saw in their own latest fleet reads (`null`: not read yet) |
| `POST /api/folders` | create (`parent_id`, `name`); a sibling with the same name answers 409 `{conflicts}` before anything starts |
| `PATCH /api/folders/<id>` | rename (`name`) or move (`parent_id`, `null` for the root), one change at a time; its objects are rewritten in the same action. Folders are sorted by name: `position` is refused. A sibling with the same name (at the new name or under the new parent) answers 409 `{conflicts}` before anything starts |
| `DELETE /api/folders/<id>` | delete an empty folder; a non-empty one answers 409 with what the person sees (`count_visible`, `subfolders`, and `hidden` without a number). Since 2.0.2, entries of objects absent from the person's reads go to the action, which purges those proven gone (see below) |
| `POST /api/folders/<id>/empty-into` | `target_id` (a folder or `unfiled`): move the content, then delete, in one action; a subfolder whose name is already taken in the target answers 409 before anything moves |
| `POST /api/folders/assign` | `objects` (keys; a KVM VM also gives its `host`) and `to` (a folder id or `unfiled`) |
| `POST /api/folders/check` | the checks shown before a move, object by object, nothing written |
| `POST /api/folders/actions/<id>/undo` | undo a finished folder action |
| `POST /api/folders/actions/<id>/resume` | resume an interrupted folder action: lines not done yet (pending or failed) are written again, done lines never; 409 while it runs |
| `POST /api/folders/<id>/write-back` | write on the objects the console-only filings of the folder |

Every change answers `202 {"action_id"}` at once; the dock shows the action,
and a finished assign, rename, move, empty-into or undo offers **Undo**
(`undo.path` in the action), in the dock then in the Activity tab, also
after a console restart (`undo` kept in actions.db). Any operator may undo
another person's action; the undo says whose action it was and who undoes
it (first step, and `result` `{"undoes", "of", "by"}`). An action that
ended in error or was stopped by the console shutdown offers **Resume** in
the dock and in Activity (`resume.path` in the action, set by the server):
it finishes only the objects the action did not reach, and the resume of a
resume targets the original action. A KVM domain is designated by its UUID,
which virsh accepts, so a renamed domain is still found.

`POST /api/folders/check` answers `{"objects": [{"key", "write", "outcome",
"reason", "check"}]}`. `outcome` says what the move will do: `object` (the
folder is written on the object), `console` (only the console's filing
changes) or `fail` (the gesture will fail for this object, with the reason).
Harvester VMs and workloads: `kubectl auth can-i patch` with the person's
kubeconfig (a SelfSubjectAccessReview, `check: ssar`), asked once per
cluster, namespace and resource for several objects, then by name only when
that answer is not "yes"; a cluster that does not answer is said without
asking it. For a local console account without identity delegation, that
kubeconfig is the console's own: the reason then says that the console
writes the object with its own identity, not that the person may. The
window keeps each object's check while it is open: changing the target asks
nothing again. KVM: the host is reached and the
domain is persistent (one `dominfo` per domain in one SSH call per host,
`check: virsh`); a transient domain is kept by the console. Host: its
declaration (`check: decl`); a cluster of `config.yaml` is filed in the
console only.

Fleet reads also give the folder of container workloads (`key`, `folder`,
`folder_source` on `/api/containers/<cluster>` and `/api/containers-all`
for Deployments, StatefulSets, DaemonSets and CronJobs) and of hosts
(`/api/hosts`: the `folder` field of the declaration, else the console's
filing). A fleet read creates every folder named by objects, without a
cap; those folders carry the origin `objects`, shown in the panel with a
badge. Measured: 2,000 such folders created in one read in 0.3 s (0.08 s
for a read with no change), `GET /api/folders` with 2,044 folders and
2,000 objects in 0.05 s, the panel drawn in about 0.1 s in the browser.

### Container workloads (1.91.0)

Harvester 1.9.1 makes bare-metal container workloads generally available:
ordinary Kubernetes workloads deployed on the Harvester cluster itself, next
to the VMs (experimental since Harvester 1.2). **Containers** is a group of
two entries, right below Virtual machines: **Current cluster's containers**
(the cluster chosen at the top) and **All clusters containers**, every
declared cluster in one table with a **Cluster** column.

- **Gestures (1.93.0)**: create, scale, restart and delete, each a tracked
  action (dock, Activity) run by `bin/harvester-containers.py`. See below.
- **What is listed**: Deployments, StatefulSets, DaemonSets, Jobs, CronJobs
  and lone pods, read in one pass per cluster. **System namespaces are
  hidden**: `kube-*`, `cattle-*`, `harvester-*`, `longhorn-system`,
  `fleet-*`, `cluster-fleet-*`, `*-system` (Rancher Turtles and Cluster API
  controllers), `kubeovn-*`, Rancher's `user-?????`, `cdi`, `local`
  (`default` is shown). The pods of the VMs
  (`kubevirt.io=virt-launcher`) and of CDI imports are left out. A pod is
  shown under its workload (pod, ReplicaSet, Deployment; pod, Job,
  CronJob); a lone pod is a workload of its own.
- **One row per workload**: name, type, namespace, cluster, ready / wanted,
  images, GPUs requested (sum of `nvidia.com/*` and `amd.com/gpu` of the
  containers of a pod), age, state (`Running`, `Progressing`, `Degraded`,
  `Failed`, `Completed`, `Suspended`). **Unfold a row** to see its pods:
  node, state, restarts, age.
- **Row menu**: the YAML (read-only window, or download) and the **logs of
  a pod**, the last 500 lines at most, container of your choice. Since 2.0.3
  the **⋮** button is the only button of a row (the logs button moved into
  the menu), and the table draws the first 300 rows of the filtered and
  sorted list, **Show 300 more** adding the next ones: a full redraw takes
  about 0.2 s with 2,000 workloads (1.5 s before).
- **Filters and sort** as in All clusters VMs: text (name, image, pod, node,
  label), cluster, namespace, type, state; every column sorts both ways.
- A banner says, without alarm, that the feature is experimental before
  Harvester 1.9.1, that system namespaces are hidden and that containers go
  in other namespaces than the VMs.
- A cluster that is off, unreachable or refuses the read is said, never an
  empty list. A cluster that refuses one type only is listed with what was
  read, and the refusal is said.

API: `GET /api/containers/<cluster>`, `GET /api/containers-all`,
`GET /api/containers/<cluster>/<namespace>/pod/<pod>/logs?container=&tail=`;
the YAML goes through the generic `/api/yaml/<cluster>/<kind>/<name>` route
(kinds `deployment`, `statefulset`, `daemonset`, `replicaset`, `job`,
`cronjob`, `pod`, never writable). Command line:
`bin/harvester-containers.py list [--cluster NAME | --kubeconfig FILE] [--json]`
gives the same reading, every declared cluster by default.

Checked read-only on harv1 (Harvester 1.9.0): 118 pods read, the system
namespaces and VM pods left out, the four Cluster API controllers of the
console listed with their pod. The test with a workload deployed for the
purpose is left to the maintainer.

#### Gestures on container workloads (1.93.0)

- **Create**: the **Create** button of both views opens a window with two
  tabs. **Form**: cluster, name, namespace, type (Deployment or Job), image,
  number of pods (a Job runs them all in parallel), command, environment
  (one `NAME=value` per line), GPUs requested and their resource
  (`nvidia.com/gpu` by default), CPU limit, memory limit. **YAML**: paste
  the manifest of one Deployment, StatefulSet, DaemonSet, Job, CronJob or
  Pod. A box creates the namespace when it is missing; without it, a
  missing namespace is refused. The GPU field says how many container GPUs
  are free on the chosen cluster.
- **Every container gets a memory limit.** 256Mi when none is given, with
  matching memory and CPU requests (100m CPU by default). A pasted manifest
  keeps what it says and gets only what is missing.
- **Row menu**: **Scale** (Deployment, StatefulSet, ReplicaSet; 0 stops
  without deleting), **Restart** (rolling restart of a Deployment,
  StatefulSet or DaemonSet: the `kubectl.kubernetes.io/restartedAt`
  annotation, as `kubectl rollout restart` does), **Delete** (any type,
  after a confirmation in the page). An entry a type cannot take is greyed
  out and says why.
- **Safety**: system namespaces are refused, by the console and again by
  the script. The form is checked before anything is sent. The server
  checks each write first (`--dry-run=server`: webhooks, quotas, rights);
  nothing is written if that check fails, and a namespace created for a
  refused workload is removed again. Writes use your identity.
- When the action ends, the list is read again.

API: `POST /api/containers/<cluster>/create` (`{spec: {...}}` or
`{yaml: "..."}`, `create_namespace`), `POST
/api/containers/<cluster>/<namespace>/<kind>/<name>/scale` (`{replicas}`),
`POST .../restart`, `DELETE /api/containers/<cluster>/<namespace>/<kind>/<name>`.
Each answers `202 {action_id}` at once. Command line:
`bin/harvester-containers.py create|scale|restart|delete`, with `--cluster`
or `--kubeconfig`, `--dry-run` for the server check only, and
`create --file MANIFEST` or the form options (`--name`, `--namespace`,
`--kind`, `--image`, `--replicas`, `--command`, `--env`, `--gpus`,
`--gpu-resource`, `--cpu`, `--memory`, `--create-namespace`).

Checked for real on harv1 (Harvester 1.9.0), in a test namespace created
for the purpose and then deleted: a Deployment and a Job created from the
command line, a Deployment and a pod created through the console routes,
scale to 2 then 0, rolling restart (new pods, old ones gone), a create
refused by the server check (name already taken), a scale in
`kube-system` refused, then every workload deleted.

### The actions menu of a VM, as in Harvester (1.60.0)

Each VM row has a **⋮** button (the only button of the row since 2.0.3,
whose former row gestures open the menu: start or stop, console, settings,
notes, move to folder, and on a host page **Migrate or transfer**). It opens
a menu grouped the way Harvester's is, built from the VM's actual state (read when the menu opens): an action
that does not apply is greyed out and says why, instead of failing after the
click (a soft reboot without a guest agent, a migration with no other ready
node).

- **Power**: Restart (within the grace period), Soft reboot (the guest
  reboots itself, through the guest agent), Pause / Unpause, Force stop
  (the instance is cut without waiting for the guest).
- **Protection**: Take backup (to the backup target), Take snapshot.
- **Disks**: Add a volume while the VM runs (an existing volume of the same
  namespace that no VM uses, on scsi, virtio or sata), detach a volume that
  was plugged that way, eject a CD-ROM (and delete its volume once the VM
  is stopped).
- **Migration**: Migrate, to a node you choose or any ready one; Abort the
  migration in progress.
- **Copy**: Clone, with or without the data (with the data, each volume is
  a Longhorn clone of the original; without, volumes start again from
  their image, or empty); the MAC and IP addresses are not copied and the
  cloud-init is copied into a secret of its own. Generate a template, or a
  new version of an existing one, with or without the data (with the data,
  each disk is first exported to an image).
- **YAML**: Edit YAML, Download YAML (below).
- **Delete**: choose which volumes go with the VM (the system disk is
  checked, as in Harvester); its cloud-init secret goes too unless another
  VM uses it.

The list also offers **Restart**, **Force stop** and **Migrate** on the
selected VMs. Every action is a tracked action (dock, Activity), run by
`harvester-resources vm <action>`, which can be used alone.

### Changing a running VM, as in Harvester (1.61.0)

The VM menu also carries Harvester's live actions. Each one reads the VM's
state first and is greyed out, with the reason, when it cannot apply.

- **Edit CPU and memory** while the VM runs, up to the maximums set at
  creation ("Enable CPU and memory hotplug" in the compute settings: one
  core per socket, maximums four times the start values unless given,
  limits equal to the maximums, 1 GiB of memory at least). KubeVirt applies
  the change by moving the VM live; the console waits until the guest has
  the new CPUs and has taken the memory in (its kernel must support
  virtio-mem, as recent distributions do).
- **Insert an image** into an empty SATA CD-ROM drive, and **eject** it,
  while the VM runs; the drive stays, the image's volume is deleted.
- **Add a network interface** on a bridge VM network, and **unplug** it; the
  change is applied by a live migration, or at the next restart when there
  is no other node.
- **Migrate a volume** of the running VM to an existing, unused volume of the
  namespace (another class, a larger size); **cancel** while the copy runs.
  Once KubeVirt has switched to the target, the cancel is refused: going back
  would restart the VM on the old copy.
- **Create a schedule** for this VM (the Backups window opens on it) and set
  its **snapshot quota**.
- **Add an access**: a password for an account, or SSH keys for accounts,
  set in the guest by its agent at the next restart. The password goes
  through a private file, never on a command line or in a log.
- **Serial console** in a terminal, and **View logs** of the VM's
  virt-launcher pod (operators).

The VM list shows the CPUs, the memory, the IP addresses and the node, can
be sorted by each, and a filter keeps the VMs matching a name, an IP, a node
or a label (`key=value`). The settings window writes Harvester's own fields:
display name, description (the key Harvester reads), operating system,
maintenance strategy, reserved memory.

### More when creating and editing a VM (1.62.0)

- **Static IP** per network interface, written where Harvester reads it
  (`static-ip.harvesterhci.io/<interface>`); the VM list shows it first. On
  an overlay (kube-ovn) network Harvester turns it into the interface's
  kube-ovn address, and the guest receives it by DHCP when the subnet serves
  it (verified on harv1: 10.62.0.50 in the guest 41 s after the start); on a
  VLAN network it is only shown and must be set in the guest.
- **Labels, instance labels and annotations** in the settings window, each
  as key and value rows; the keys Harvester, KubeVirt and Kubernetes manage
  are hidden and left untouched.
- **Windows answer file** (autounattend.xml) at creation: kept in a Secret
  and given to Windows Setup on a SATA CD-ROM named `sysprep`, as Harvester
  does.
- **Filesystem volumes (virtiofs)** at creation: a ConfigMap, a Secret or a
  ServiceAccount of the namespace shared with the guest (one of each at
  most), mounted with `mount -t virtiofs <name> /mnt/<name>`. The guest
  kernel needs virtiofs (verified with a Tumbleweed image; a minimal Leap
  image lacks it).

### Edit YAML, Download YAML (1.60.0)

Every object Harvester lets you edit as YAML can be, from its row: VMs,
images, volumes, storage classes, SSH keys, secrets, VM networks, templates,
add-ons, schedules, backups and snapshots. The text leaves out the status
and the field history; **Check** lets the cluster judge it without changing
anything (Harvester's own checks answer); **Save** replaces the object. The
text keeps the object's version: if someone changed it since it was opened,
the cluster refuses instead of overwriting their change, and the window says
so. Secrets, settings and add-on configurations are read in YAML by
administrators only, since their text carries values. Command line:
`harvester-resources yaml`.

### Cloud-init when creating a VM (fixed in 1.60.0)

The Create window's Cloud-init section was lost: the VM was created without
it. The user-data and network-data now go into a secret per VM, referenced
by the VM as Harvester does, with two fields from Harvester's form: **SSH
keys** (their public key is added to `ssh_authorized_keys`, and the VM lists
them) and **Install the guest agent** (checked by default). In a VM's
settings, saving the cloud-init is a tracked action, and it now also works on
a VM that has none yet (a secret is created and attached) or an inline one
(moved into a secret).

### Backups, snapshots and their schedules (1.58.0)

The **Backups** button, right of the namespace selector in Virtual machines,
opens a window with the four tabs of Harvester's "Backup and Snapshots"
menu, for the chosen namespace or all of them. It stays open next to the
VMs, and comes back after a reload. The backup target is shown at the top
(type and endpoint; the keys of an S3 target never reach the page).

- **VM Schedules**: a VM backed up or snapshotted every hour, day or week
  (or a cron), how many copies are kept, and after how many failures in a
  row Harvester suspends it; the schedule is said in plain words ("every
  Sunday at 03:30"). Suspend, resume, delete (the copies stay). A schedule
  more frequent than once an hour is refused before Harvester refuses it.
- **VM Backups** (on the backup target) and **VM Snapshots** (in the
  cluster): state, size, target, the schedule that made them. Take one now,
  restore one into a new VM (optionally keeping the MAC addresses, which is
  refused on a network where the original still runs) or over the original
  VM (stopped; confirmation), optionally left stopped; delete.
- **Volume Snapshots**: restore one into a new volume; a volume snapshot
  taken with a VM snapshot is deleted with it, not alone.

Every gesture is an action followed in the dock, through
`harvester-resources backup|schedule|volsnap` on the command line. Verified
on harv1: a snapshot of a stopped VM (12 s), restored into a new stopped VM
(9 s), its volume snapshot restored into a new volume (bound), a backup to
the NAS (NFS), a weekly schedule created, suspended, resumed and deleted,
and everything deleted again.

Added in 1.68.0, what the window still lacked against Harvester:

- **Edit** a schedule: its frequency, the copies kept and the failures
  tolerated (the VM and the type stay, as in Harvester). The window starts
  from the current values; Harvester's own trigger follows the new rhythm.
- **File system freeze** when taking a backup or a snapshot: with the guest
  agent, Harvester freezes the VM's file systems during the copy, at most
  this long (5 s to 5 min; Harvester's default is 1 s). "0 s", no limit, is
  not offered: Harvester never calls the thaw itself, the deadline does.
  Harvester 1.9 and later; older versions ignore it, which the dock says.
- **Previous volumes** when replacing a VM from a backup: keep them, or
  delete them (confirmed separately: they cannot be recovered). A snapshot
  restore always keeps them, as Harvester requires.

Verified: on harv1 a snapshot with a 5 s freeze of a VM whose agent is
connected (Harvester froze its file systems, the VM did not stay frozen),
and a weekly schedule edited then deleted; on the three-node bench a VM
replaced from an NFS backup with its previous volumes deleted.

### Moving a VM to another cluster, exporting, importing (1.45.0)

The Migrate window of a VM (its migrate button, or `harvester-vm-transfer`
on the command line) moves or copies it to another declared cluster, or
exports it to an archive that can be imported later, elsewhere. Console and
command line run the same engine and write the same archive.

**The pre-check.** Before anything changes, both clusters are read and every
finding is shown in the interface language, blockers first; Start stays
disabled while one remains. It checks that the target answers and runs
KubeVirt, that the name is free and the namespace exists (or is to be
created), that every network and storage class of the VM has a counterpart
on the target, the allocatable Longhorn space (more replicas asked than the
target has nodes is a warning, not a lack of room: the volumes run
degraded), MAC addresses already used on the target (Harvester refuses a
duplicate even for a stopped VM), host devices and node pinning that cannot
travel, and an older Harvester version on the target.

**Two engines, chosen for you.**

- **Harvester backup**, when both clusters use the same backup target (NFS
  or S3) and the restore can succeed: every network keeps its name on the
  target and every storage class exists there. A `VirtualMachineBackup` is
  taken, the target is made to re-read the backup target (Harvester only
  does it when asked), and the VM is restored as a new VM; images the VM was
  born from come with it. Only this engine offers the **short stop**: a
  first backup while the VM runs, then a second one after the stop, which
  carries only what changed.
- **Copy through the console** otherwise. Each disk is frozen into a
  temporary image on the source (the VM is stopped for that, and restarted
  right away if it is to keep running), streamed, and imported on the
  target by a CDI `DataVolume` into an ordinary volume of the chosen
  storage class. The target's nodes fetch the disks from the console host
  over HTTP, on port 8094 by default: open it, or set `transfer:
  serve_address: host:port` in `config.yaml`.

Portworx-backed block disks are read directly by a temporary pod using the
source cluster's CDI controller image. The source VM stays stopped until the
disk transfer and reader cleanup finish. No source Longhorn volume is needed.
Portworx filesystem volumes are not supported.

**Final states, chosen by the operator.** The source is left running (a
copy, with new MAC addresses), stopped and annotated as moved, or deleted
with its volumes; the target is started or left stopped. The target is
verified (running, or its volumes bound) before the source is stopped for
good or deleted. Anything the transfer created carries the label
`harvester-ops.io/transfer`; a failure or a cancellation from the dock
removes it and puts the source back as it was. The target VM keeps an
annotation `harvester-ops.io/transferred-from`. The cloud-init secret a
console copy or an import recreates belongs to the target VM, as Harvester
does: deleting the VM deletes it (1.47.0).

**The export store.** The Exports button of the VM view lists the
archives: source cluster and version, date, size, and whether the archive
is complete. Download one to carry it to an isolated site, import it into a
declared cluster, or delete it. An archive (`.hvx`) is a plain tar: the
cleaned VM, the disks as Harvester serves them (gzip), and SHA-256 sums
checked during the import. It holds the VM's cloud-init secrets: it is
created with mode 0600 and must be kept like a secret.

**Getting an export back, and bringing it elsewhere (1.47.0).** When an
export ends, the Migrate window names its archive and its size, with three
buttons: Download (to this computer), Import into a cluster (opens the
import form for that archive), and Export store. On the site that receives
the file, the store's **Add an archive** button sends a `.hvx` from the
operator's computer into that console's store:

- the file travels as the request body and is written to disk as it
  arrives, never staged in memory, so a disk of tens of GiB goes through;
- before it is accepted, the archive is checked: complete, readable, and
  every member matching its SHA-256 sum. A copy damaged in transit, even at
  the right size, is refused with the member at fault, and nothing is kept;
- the store refuses a name that is already there, and says so before
  receiving anything when there is not enough room;
- the upload is an action like the others: throughput and time left in the
  window and the dock, then the checksum pass, and Cancel in the dock stops
  it and deletes the partial file.

Once added, the archive is imported like any other (import button of its
row). On the command line an archive is simply a file:
`harvester-vm-transfer import --in <file>.hvx`.

**Following a transfer, and its speed (1.46.0).** The pre-check announces
what there is to transfer (disks, size, space really used). Once started,
the Migrate window and the dock show the phase in progress (freezing the
disks, download, import, backup, images, restore), the amount done over the
total, the bytes actually sent, the throughput, the time left and the time
elapsed; each finished phase keeps its summary in Activity. When every byte
is sent but the target is still writing, it says so. For a backup, the
amount is the volumes' size: an incremental backup sends less.

A **Speed** choice says what it costs:

| Profile | What it does | Cost |
|---|---|---|
| Economical | one disk at a time | slowest, gentle on a busy cluster |
| Normal (default) | every disk at once (Longhorn compresses each download on one core) | CPU on the source, network |
| Maximum | also raises Longhorn's backup and restore threads from 2 to 8 for the transfer, put back at the end even on failure | CPU and network on every node of both clusters, shared with any other backup running meanwhile |

A **bandwidth cap** (MiB/s) limits what the console host sends, all disks
together, to spare a production link. A transfer rides out a cluster API
that drops for a while: waits retry, a broken download is served or written
again from its start, and a rollback retries its deletions and names what it
could not remove.

On the command line:

```bash
harvester-vm-transfer check   --from prod --vm default/web-01 --to dr
harvester-vm-transfer migrate --from prod --vm default/web-01 --to dr \
    --mode short --source stopped --target started
harvester-vm-transfer export  --from prod --vm default/web-01 --out /srv/exports/
harvester-vm-transfer import  --to edge --in /srv/exports/web-01-20260925-002842.hvx \
    --namespace apps --create-namespace --map-net default/lan=apps/vlan10
```

Exit codes: 0 done, 1 failed (undone), 2 refused by the pre-check,
3 cancelled (undone). Verified on real clusters (Harvester 1.8.2 and 1.9.0):
disks compared bit for bit after a copy, an export and an import across
versions.

## 3. Cluster observability (console)

### Hosts: side menu, index and host pages (2.0.0)

A host is a whole Harvester cluster or a KVM hypervisor. Since 2.0.0 the
console is organised around hosts instead of one selected cluster; the
correspondence of every 1.x screen with its new address is in the
CHANGELOG (2.0.0) and in the operating procedure.

- **Side menu.** Under **Hosts**, every Harvester cluster and every KVM
  host in two foldable families, each family with a one-line summary (`58
  ok, 2 in alert`). Each host has a state dot, its VM count, a star
  (favourites are kept per person by the console, found again from another
  computer) and, for a Harvester host, a badge of its Disaster Recovery
  alerts. There is no cap: every host is listed. A folded family shows no
  host line at all, not even a host in alert: its summary says the alerts,
  in the alert colour, and counts every host (`0 ok, 0 in alert, 1 unknown`
  when a host is not read yet), so the numbers always add up to the family
  count. The open host unfolds its sub-menu (Overview,
  Virtual machines, Containers, Imports and migrations, Parameters,
  Disaster Recovery). The search (`/`) filters hosts by name, label and
  family and offers the VMs already read. **Add a host** offers Harvester
  or KVM. Above and below: Folders, Virtual machines, Containers, Disaster
  Recovery, Migrations, Shared resources, Automation and Activity, all real
  links. Section titles (Shared resources, Automation) are bold, in the
  accent colour of the theme, under a thin rule; the families sit indented
  under Hosts and Links under Disaster Recovery, with a vertical guide line.
- **Hosts index** (`#hosts`, `#hosts/harvester`, `#hosts/kvm`,
  `#hosts/folder/<id>`): one table of every host with family, state,
  version, labels, VMs, folder and favourite; sort and filter on each
  column, **Move to folder** on a selection. The KVM family adds Declare a
  host, Test and Remove per row, and three tabs over all KVM hosts:
  Capacity, Pools and Networks.
- **Harvester host page** (`#harvester/<c>`): a one-line band (family, name,
  state, version, VM count, sub-menu, Activity of this host as an icon
  button) over the existing sections. Overview = metrics with the Events
  block below; Parameters = Nodes, Storage, Network, Add-ons, Security (with
  Cluster accounts), Monitoring & Logging, Advanced, Upgrade, Power (Startup
  and Shutdown in a selector inside the panel, one tab bar only) and
  Connection; Imports and migrations = VM Import and VMware migrations.
  Clicking another Harvester host keeps the screen.
- **KVM host page** (`#kvm/<h>`): see section 10.

Every screen has an address after `#`: a link opens the exact screen and F5
gives it back. The 1.x tokens (`#storage`, `#allvms`, `#kvmhosts`...) still
open their screen.

### The Harvester sections, one cluster at a time (1.57.0)

The sidebar groups, under Cluster, the menus operators know from Harvester,
for whichever cluster is selected (since 2.0.0: Parameters of each
Harvester host, see above):

- **Storage**: Volumes (the storage board: replicas, health, fixes),
  Images (source, size, state, storage class, the VMs using them) and
  Storage Classes (replicas, reclaim, binding, expansion, the image a class
  was made for, how many volumes use it).
- **Network**: VM Networks (one block per network), Cluster Networks,
  Load Balancers, IP Pools and Host Networks (1.65.0, see below), Overlay
  Networks (the kube-ovn VPCs and subnets, with their forms) and Underlay
  Networks (the fabric: physical cards, virtual switches, LLDP). These views left the
  Overview. Since 2.0.0 they sit in the host's Parameters tabs, and the
  Cluster board is Parameters > Nodes.
- **Add-ons**: every Harvester add-on, its chart and version, its state, and
  Enable / Disable for administrators, followed in the dock
  (`harvester-resources addon` on the command line). A refusal of Harvester
  is said plainly: on a single-node cluster, the descheduler "cannot be
  enabled as not enough nodes exist in the cluster". Verified on harv1:
  harvester-seeder enabled (deployed in 21 s), then disabled.
- **Security**: Secrets (type, key names, the VMs using them; values are
  never read into the page; the several hundred secrets the cluster uses
  for itself are hidden until asked for) and SSH Keys (fingerprint,
  validation, the VMs that received them).
- **Advanced** (1.67.0, see below): Settings (every Harvester setting,
  the backup target included), PCI Devices, USB Devices and SR-IOV Networks
  (1.68.0) and Support (Harvester's support bundles and kubeconfigs limited
  to a role).

Every list filters by words, sorts by any column (click the header, again to
reverse; the order is remembered), opens a row's details, and opens a VM
from its name. Lists refresh every 10 s while shown.

**Creating, changing and deleting (1.59.0)**, as Harvester's own menus
allow, each in a window that can stay open or be minimised, each gesture an
action followed in the dock (`harvester-resources create|delete|sc-default|
volume-expand|addon-values` on the command line):

- **Images**: a new image from an http(s) address, with its storage class
  (the default one proposed) and followed until imported; delete an image
  no volume uses.
- **Storage Classes** (administrators): a new class (replicas, stale replica
  timeout, data locality, disk and node tags, reclaim policy, binding,
  migration, expansion); make a class the default one (Harvester refuses a
  second default: the old one is unset first, and set back if the new one is
  refused); delete a class no volume or image uses.
- **Volumes**: a new volume, empty or from an image (its `lh-` class read
  from the image, the size at least the image's virtual size); expand a
  volume from its detail; the existing deletion of orphaned volumes stays.
- **VM Networks** (administrators): a new VLAN or untagged network on a
  cluster network, route automatic (DHCP) or manual; delete a network no VM
  uses, from the list of networks with no VM.
- **SSH Keys**: a new key, pasted or read from a .pub file, followed until
  Harvester validates it; delete.
- **Secrets**: a new secret with several keys; delete a secret no VM uses
  (the cluster's own secrets are never offered).
- **Add-ons** (administrators): the configuration (Helm values, YAML) in a
  window; saving redeploys an enabled add-on. Reading it is reserved to
  administrators too, since it can carry passwords.

Verified on harv1, each gesture checked with kubectl then undone: an image
imported by URL (28 s), a volume made from it and expanded from 1 to 2 Gi,
the image refused for deletion while used, then both deleted; a storage
class created, made default and back, deleted; an SSH key validated and
deleted; a secret with two keys (their names listed, never their values),
deleted; a VLAN 3999 network created and deleted; an add-on configuration
changed and restored.

- **The host network, one virtual switch at a time (Fabric).** The
  Network view below looks at the network from the VMs; this one reads it
  the way an ESXi operator reads a Standard Switch: one block per switch,
  left to right, with the networks and their VMs on the left, the switch
  in the middle, and the physical adapters on the right.
  - A **cluster network** is a switch named after its bridge (read from the
    attachable networks, not guessed from a naming convention). Its header
    carries the team policy from the VlanConfig (bond mode, MTU) and the
    number of workload ports; its uplink is the bond holding its cards.
  - A **kube-ovn provider network** is a switch too: its subnets sit on the
    left with their VLAN (VLAN 0 is shown as untagged), CIDR, gateway, VPC
    and the attachable network a VM uses to join them; its card on the
    right.
  - The **OVN overlay** is an internal switch: dotted, with no physical
    adapter, which is what it is. An overlay network bound to no subnet is
    flagged.
  - Every network lists the **VMs attached to it**, running ones first,
    the rest unfolding on demand. VMs on the pod network are listed apart,
    since that network has no bridge and leaves through the node routing.
  - Each card shows its state and, like ESXi, its speed and duplex
    ("1000 Full"). A card with no link is drawn red with a dashed cable.
    Cards on no switch are still shown, so nothing is silently missing.
  - Clicking a card or a bond opens its detail: MAC, master, speed,
    duplex, MTU, carrier changes, traffic and error counters, bond mode
    and miimon, plus the LLDP probe on a physical card. What only the node
    knows is read over SSH once per node and per session, not on every
    refresh.
  - Every name, address and CIDR has a copy button.
  Harvester does not publish its Open vSwitch bridges, so without help the
  workload ports on the kube-ovn side stay invisible. That is stated rather
  than guessed, and the view offers to install a read-only `LinkMonitor`
  that reveals them, through a tracked action and removable from the same
  banner. The view also works on a cluster without the kube-ovn add-on.

- **Cluster view, one block per host** (same layout as the other views).
  Each host shows its state (ready, cordoned, in maintenance), its roles,
  its address and two gauges: vCPU and memory given to its running VMs
  against what the host can give. Past 100 % the gauge says the host is
  overcommitted. Each VM is a card with what it consumes: vCPU, memory,
  disks ("20 GiB" or "2 disks · 60 GiB"), networks and first address.
  Hovering a card, or giving it the keyboard focus, shows the full detail:
  every disk with its size, storage class and boot order, every network
  card with its MAC and all its addresses, the guest OS and interfaces
  only the guest knows, the run strategy. Stopped VMs are grouped apart. A
  filter narrows the cards by name, namespace, address, MAC, network or
  guest OS. Clicking a VM opens its actions (notes, edit, console,
  snapshots, migrate, start, stop, delete behind the destructive lock).
  One grouped kubectl call per refresh, disk sizes included.
- **Cordon, uncordon and node maintenance**, from a host's panel. Cordon
  and uncordon set the node's `spec.unschedulable`, as Harvester does, as
  tracked actions with a confirmation. Harvester's admission webhook
  refuses to cordon, or put in maintenance, the last node still available
  (no other node that is neither cordoned nor in maintenance): the console
  applies the same rule beforehand, so on such a node the Cordon button is
  shown disabled with the reason, and the server refuses it with a 409
  instead of starting an action bound to fail. **Maintenance** is Harvester's own:
  the console asks for it the way the Harvester UI does (the
  `harvesterhci.io/drain-requested` annotation), and Harvester's controller
  drains the node. Before anything is asked, the console shows what would
  happen, with Harvester's own rules:
  - a node that is the only control plane is refused, as is a control plane
    node while another one is already in maintenance;
  - the VMs that **will migrate**;
  - the VMs that **cannot**, and why (the last healthy replica of one of their
    volumes is on this node, KubeVirt says they are not live-migratable, or no
    other node satisfies their placement rules). While there are any,
    maintenance is refused unless forced; forcing sits behind the destructive
    lock, shuts those VMs down, and they **stay stopped** afterwards;
  - the VMs the **drain will shut down**: KubeVirt live-migrates a VM on
    eviction only if its eviction strategy asks for it (`LiveMigrate` or
    `LiveMigrateIfPossible`, or the cluster default). The Harvester UI sets
    it, but VMs created with kubectl or Terraform often do not. For each one
    the console says whether it comes back on another node (run strategy
    `Always`: a restart, not a migration) or stays stopped, and how to make it
    migrate;
  - the VMs whose **volume is not healthy**: Longhorn does not migrate a
    volume while a replica waits to be rebuilt, and the maintenance can then
    take much longer;
  - the **attached volumes used by pods** whose only healthy replica is on
    the node: Longhorn will not let it go and the drain waits for ever (the
    Harvester check looks only at VM volumes);
  - the VMs labelled to be shut down during maintenance.
  The tracked action follows Harvester until the node is in maintenance (10
  minutes at most) and reports a refusal by its controller. Leaving
  maintenance makes the node schedulable again and restarts the VMs labelled
  to restart after it. Entering and leaving maintenance need the `admin` role.
  VMs created from the console now get `LiveMigrateIfPossible`, like those of
  the Harvester UI. **Verified on a three-node test cluster**: cordon and
  uncordon; the refusal to cordon the last available node (the console and
  Harvester's webhook refuse it alike); maintenance with and without forcing,
  where each VM ended as announced (migrated with the same instance,
  restarted elsewhere, stopped); the busy control plane refusal; leaving
  maintenance.
- **Network view, one block per network** (same layout as Fabric). On the
  left, every VM attached to that network with what it really has on it:
  interface name, MAC, addresses, the interface name inside the guest,
  link state, model and binding, running VMs first. Interfaces known only
  to the guest agent (docker0 and the like) are listed apart, since they
  leave through no cluster network. On the right, where the network goes
  out: the bridge, its bond and its cards; for a kube-ovn underlay, the
  subnet, its gateway and its card; for the overlay and the pod network,
  nothing physical, which is said. Networks with no VM are listed at the
  bottom. It reads the same data as Fabric, so it costs no extra call.
- **kube-ovn networks: VPCs, subnets and overlay networks, with their
  forms (VPC tab, 1.49.0).** One block per VPC, in the same layout: on the
  left its subnets (range, gateway, overlay network, NAT, DHCP, address
  usage) and the VMs holding an address in each; on the right how the VPC
  leaves (outgoing NAT through the nodes in the default VPC, its static
  routes and peerings, or "isolated"). What goes wrong is said above the
  blocks: an overlay network no subnet serves (a VM attached to it gets
  no address), a subnet whose network is gone, overlapping ranges, a
  nearly full subnet.
  - **Forms** (administrators): a VPC (namespaces; folded, static routes
    and peerings) and a subnet (VPC, a free /24 proposed away from the
    nodes, pods and other subnets, gateway derived from it, overlay network
    created with the subnet or an existing one without subnet, outgoing
    NAT proposed in the default VPC only, DHCP for the VMs; folded,
    excluded addresses, private subnet and allowed networks, namespaces).
    A pre-check runs while typing; Save stays greyed out while something
    blocks. Changing a subnet keeps its range, VPC and network, which
    kube-ovn cannot change.
  - **Deletion** is refused while a VM or a pod still uses the subnet (the
    view says which, before sending anything) or while a VPC still has
    subnets; the overlay network goes with its subnet only if the console
    created it. The default VPC, its `ovn-default` and `join` subnets and
    underlay subnets are read only.
  - Every change is an action followed in the dock; the command line does
    the same: `harvester-network inventory | check | apply | delete`.
- **Storage view, read like a datastore**: one block per storage engine.
  On the left, each storage class with its policy (replicas, what happens
  on release, source image), the room it can still allocate (the same
  figure as the VM creation panel), and its volumes grouped by VM in boot
  order, CD-ROM and ISO disks marked. Volumes mounted by pods and volumes
  claimed by nobody are grouped apart. On the right, the node disks with
  a gauge of what is written and what is promised, the room left and the
  replica count. Clicking a volume or a disk opens its detail (claim, VM,
  pods, image, requested and written size, health, replica placement).
  An **orphaned volume** (claimed by no VM, mounted by no pod, known to
  Longhorn and not attached) can be **deleted from its detail**, behind
  the destructive lock and a confirmation, as a tracked action. When the
  last workload that used it may come back (a StatefulSet volume), the
  detail says so first. The server checks again before deleting and
  refuses a claim that any running pod mounts. One grouped kubectl call.
- **Degraded volumes, explained and fixed.** A banner at the top of the
  Storage view counts the volumes that need attention (faulted, degraded,
  at risk of starting degraded) with their main cause, and opens the most
  urgent one. Each volume's detail says why, from what Longhorn reports:
  no healthy replica left, rebuilding switched off (a graceful shutdown
  leaves it off if the startup could not restore it), a rebuild in
  progress with its percentage, a new replica being prepared, a failed
  replica waiting to be reused, not enough nodes for the replica count,
  no disk with room, a replica on a node or disk that is down. Each cause
  comes with what to do, and three of them with a one-click fix: lower
  the replica count to what the cluster can hold, switch rebuilding back
  on, rebuild a failed replica now. Every fix shows its equivalent
  kubectl command, asks for confirmation, and runs as a tracked action
  that watches for the effect for a minute and says so when nothing
  changed. The server reads the cluster again and redoes the diagnosis
  before acting, with values it computes itself; it never touches a
  faulted volume, never goes below one replica, never deletes the last
  healthy copy, and does not switch rebuilding on while a cluster shutdown
  or startup is running. A node that is **down, or back without its disk
  ready yet**, is not a missing node: its replicas are reported as
  unavailable with no one-click fix, since Longhorn takes them back when
  the node returns, and rebuilding now or lowering the replica count would
  turn a passing outage into lost data or lost redundancy. A detached
  volume with a replica on such a node is shown at risk. Verified on a
  three-node test cluster by cutting a node's power: a volume with no
  healthy copy left (shown faulted, no fix offered) came back on its own
  with the node; the rebuild-now fix was applied from the console to a
  replica failed on a healthy node, and Longhorn rebuilt a new one. Longhorn
  volumes whose claim was deleted are shown too, marked as such.
- **Overview metrics**: nodes, VMs running, Longhorn volume count and
  rebuild limit, node table; a banner when replica rebuild is disabled
  (2.11.1).
- **Prometheus `/metrics`** — action counters/durations, in-flight gauge,
  kubectl call outcomes **broken down by cluster**.
- **`/healthz/ready`** — readiness probe returning 503 when config,
  clusters, or the action DB are unhealthy (`/healthz` for liveness).

### Hosts, as in Harvester (1.62.0)

In the Cluster view, a host's detail panel has **Configure...**, which opens
Harvester's host settings in a window, one tab per topic. Every change is a
tracked action run by `harvester-resources host <action>` (administrators).

Since 1.68.1 the window also has the tabs of a host's page in Harvester,
read only: **Basics** (IP, role, state, OS, kernel, container runtime,
kubelet, clock sync with a warning when the host is not in sync, UUID,
manufacturer, model and serial number when known, and three gauges: CPU and
memory in use against what VMs and pods can get, Longhorn space promised on
the host against its disks), **Instances** (the VMs running there, opened
from their name), **Network** (the cluster network configurations applied
to the host with their VLANs and state, and its network cards with the bond
or bridge they belong to) and **Events** (what Kubernetes reported about the
host).

- **General**: the name shown for the host, its console address (a link
  opens it), its labels (the system ones, including `cpumanager`, Rancher's
  and Longhorn's, are hidden and never touched) and its **host tags**, which
  storage classes use to place replicas.
- **Disks**: the disks Harvester's disk manager found. A whole, active,
  unmounted disk can be **added** to the storage (formatted unless it already
  holds ext4 or XFS; Longhorn V1, V2 or an LVM volume group); a storage disk
  shows its free, maximum and promised space, takes **disk tags** and can
  stop accepting replicas; **removing** one lets Longhorn move its replicas
  away first (Harvester refuses when it holds the only healthy copy).
- **Huge pages**: transparent huge pages of the host kernel (enabled, shared
  memory, defragmentation).
- **KSM**: merging of identical memory pages between VMs (stop, run, prune;
  standard, high or customized parameters; free memory threshold; merge
  across NUMA nodes). ksmtuned starts merging only when free memory falls
  under the threshold.
- **Out-of-band**: the host's BMC through the harvester-seeder add-on
  (address, port, user and password kept in a Secret, certificate check,
  hardware events). As in Harvester, **power off, power on and reboot**
  through the BMC are offered only for a host in maintenance.
- **Actions**: **enable or disable the CPU manager** (the static policy,
  needed for dedicated CPUs; Harvester restarts the node's Kubernetes agent,
  the VMs keep running; refused while a VM with dedicated CPUs runs there),
  and **delete the host** after typing its name (never the last node).

The seeder reaches a BMC's **Redfish on port 443** whatever the port given
(that port is IPMI's, 623), and **IPMI accepts passwords of 20 bytes at
most**; the window says both, and shows the seeder's connection error when
it cannot reach the BMC.

Verified on the three-node test cluster: names, labels and tags; a virtual
disk added, tagged, taken out of scheduling and removed; huge pages; KSM
running; the CPU manager enabled then disabled; the out-of-band access
through an IPMI emulator (virtualbmc), the host powered off and on through
it while in maintenance; a host deleted, then installed again into the
cluster. A physical BMC (iLO, iDRAC) has not been tried through the seeder
yet.

### Namespaces (1.62.0)

**Namespaces**, next to the namespace selector of the Virtual machines tab,
opens a window with the namespaces of the cluster: description, VMs,
volumes, snapshot quota, age. System namespaces are hidden by default and
cannot be deleted. **New namespace** (name, description, labels); **edit**
(description, labels, annotations, and the **snapshot quota** of the whole
namespace, kept in Harvester's `default-resource-quota`); **YAML**;
**delete** after typing the name, the window saying what goes with it.

### Rancher projects and quotas (1.72.0)

The **Namespaces** window has a **Project** column and a **Projects** tab,
as Harvester's Projects/Namespaces page under Rancher.

- A namespace's project is read in its `field.cattle.io/projectId`
  annotation, and compared with the cluster: a namespace whose annotation
  names a project of another cluster (an earlier import of the cluster into
  Rancher: 17 of them on harv1 at the time of writing) is flagged, since
  Rancher treats it as not in a project and applies no quota to it.
- Signed in through Rancher, the console reads the projects with your token:
  their names, their quotas and how much is used, the namespace default,
  the VM default limit. **New project** and **edit**: name, description,
  resource quotas (each line a project limit and the share of each
  namespace; CPU in cores or millicores, memory and storage in Gi or Mi),
  and the default limit given to VMs that set none. Rancher's own rules are
  checked before writing (the project limit and the namespace default go
  together, on the same resources, the default within the limit; requests
  within limits). Rancher's Default and System projects, and a project that
  still holds namespaces, cannot be deleted.
- **Move** puts a namespace in a project, or takes it out of any project
  (Rancher then removes its quota). A new namespace can be created directly
  in a project. In a project with quotas, a namespace's **edit** shows its
  own quota, only for the resources the project limits and within its
  limit: above it, Rancher would set the quota to zero and no VM could
  start. The console waits for Rancher to apply it.
- Everything goes through Rancher with your token, so Rancher applies your
  rights there. Signed in with a console account, the window shows the
  grouping from the annotations but cannot change it.

On the command line, with the kubeconfig of a Rancher session:
`harvester-resources project create|update|delete|move|ns-quota`.

### Rancher members of the cluster and its projects (1.73.0)

Under the cluster accounts (the host's Parameters > Security > **Cluster
accounts** since 2.0.0, before that in Settings), **Members in
Rancher** lists who Rancher gives rights on the cluster, with the role and
the provider (local, Keycloak...); in the Namespaces window, **Members** on a
project does the same for the project. A member is added by searching the
users and groups Rancher knows, then choosing a role of the context (cluster
owner, member, read-only or a finer role). Removing a binding is refused for
the last owner. Rancher's API does not list the bindings of its system
accounts, so they are never offered. Everything goes through Rancher with
your token: Rancher checks that you may grant the role. Signed in with a
console account, the block says to sign in through Rancher.

On the command line, with the kubeconfig of a Rancher session:
`harvester-resources member add|remove [--scope project --project p-xxxxx]`.

### Dashboard events and usage (1.62.0)

The host's Overview shows an **Events** block under the metrics (a tab
before 2.0.0; `#harvester/<c>/overview/events` scrolls to it): the cluster
events, grouped as on Harvester's dashboard (hosts, VMs, volumes, images),
with counts, warnings marked, a "warnings only" filter and a search;
refreshed every 20 seconds. The metrics show **usage** gauges: CPU and memory measured now
(metrics.k8s.io) against the hosts' capacity, with what the pods and VMs
reserved; the Longhorn storage written, and what is promised to volumes
against what may be promised (over-provisioning included).

### Volume and image actions (1.63.0)

In the Storage section, a volume's panel has **Actions**, and each image row
has its own **Actions** button, with Harvester's menus. An action that does
not apply is greyed out and says why (a volume a VM uses, a cluster without
CDI, an image not ready or not on Longhorn v1). Each one is a tracked action
run by `harvester-resources volume|image <action>`.

- **Volume**: **clone** (with its data, Longhorn copies it; or an empty
  volume with the same size and class); **export to an image** (the volume
  of a running VM on Longhorn v1, otherwise stop it first); **take a
  snapshot** (with the class Harvester's `csi-driver-config` setting names,
  owned by the volume); **copy to another class** (Harvester's data
  migration: a CDI DataVolume, the original stays); **cancel an expansion**
  that cannot finish (the claim is recreated at its real size on the same
  volume, data kept); **description**; **delete** when no VM uses it.
- **Image**: **edit** its description and labels (Harvester fixes the rest);
  **clone** an image downloaded from a URL; **encrypt** into an encrypted
  storage class, or **decrypt**; **download** the file (gzip, as Harvester
  serves it; Longhorn v1 images); **create a VM** from it (the creation
  window opens with a disk made of the image, at the image's class and
  size).
- **Upload** an image file from the browser: the console keeps it, then
  offers it once to the cluster over HTTP (port 8092 by default, see the
  installation guide), whose nodes download it; the file is deleted
  afterwards. A **SHA512 checksum** can be given, here and when creating an
  image from a URL: Longhorn checks the file against it.

Verified on harv1: each volume action, an image edited, downloaded, cloned,
encrypted then decrypted with a throwaway encrypted class, a CirrOS image
uploaded from the browser (22 s), a VM creation opened from an image; the
cancel of a frozen expansion on the three-node bench.

### Templates, cloud configurations, storage classes, secrets, SSH keys (1.64.0)

- **Templates** (next to the namespace selector of the Virtual machines tab):
  each VM template with its versions, newest first, marked ready or not (its
  images imported) and default. **Launch** opens the VM creation from a
  version (its cloud-init is copied into a Secret of the new VM, never
  shared with the template, as Harvester does); **make default**; **delete
  a version** (not the default one) or the whole template; YAML. A version
  never changes: a new one is made from a VM's menu (Generate template).
- **Cloud configs**: Harvester's cloud-init templates (user-data and
  network-data, kept as labelled ConfigMaps): create, edit the text and the
  description, delete, YAML.
- **Storage classes**: the creation form offers the engine (Longhorn v1;
  Longhorn v2 when its data engine is enabled; LVM when its add-on is
  installed, with the node, the volume group and the type), **encryption**
  with the secret holding the passphrase (and online expansion of encrypted
  volumes), an allowed topology, the binding mode, the reclaim policy and a
  description. Encrypted Longhorn v1 classes were tried for real (a volume
  written and read by a pod); the LVM and Longhorn v2 choices were not, as
  neither is enabled on the test clusters.
- **Secrets**: created by type (Opaque, basic authentication, SSH key, TLS
  certificate, registry, and the **encryption** secret of the storage
  classes); **new values** for an existing secret (values are never shown;
  an empty field keeps the current one; an Opaque secret can lose a key).
  Values travel through a private file, never on a command line.
- **SSH keys**: **edit** the public key and the description; Harvester
  computes the new fingerprint.

### Networks, as in Harvester (1.65.0)

The Network section follows Harvester's Networks menu, in tabs: VM Networks,
Cluster Networks, Load Balancers, IP Pools, Host Networks, then the
kube-ovn Overlay and Underlay tabs. Every change is for administrators,
checked before it runs, and followed in the dock.

- **Cluster Networks**: one block per cluster network (its bridge, MTU,
  readiness) with its **configurations**: which NICs of which hosts form its
  bond (all hosts, one host, or hosts by labels), the bond mode, miimon and
  MTU, and the state on each host as Harvester's agent reports it. Only the
  NICs present and free on every chosen host are offered; the management
  NIC never is. A configuration can be edited, **moved to another cluster
  network** (Harvester's Migrate), or deleted; a cluster network is deleted
  once it has no configuration and no VM network. A running VM on the
  network blocks what Harvester would refuse (a new uplink, a host leaving),
  not a description change. The agent of a host may report a first error
  and then succeed: the console waits a minute before calling it a failure.
- **Storage, VM migration and RWX networks**: three tiles at the top of the
  tab, each on the management network or on a dedicated VLAN of a cluster
  network (range, excluded addresses; for storage, a VLAN kept for it; for
  RWX, shared with the storage network). The storage network is refused
  while a VM runs, as Harvester requires; the console then waits until
  Harvester says it is applied (it stops monitoring, waits for every volume
  to detach, and gives Longhorn the new network).
- **VM networks**: VLAN, untagged, and **trunk** (VLAN ranges like
  `100-199, 300`); a route (DHCP, or a manual network and gateway, with an
  optional DHCP server) and a description. **Edit** on a network's block
  changes its description and route, and its VLAN or trunk ranges while
  none of its VMs runs. Harvester probes the gateway of a known route; the
  result is shown.
- **Load Balancers**: in front of the running VMs of a namespace chosen by
  labels (`key=value[,value]` per line), with an address from **DHCP** or
  from an **IP pool** (fixed once created), listeners (port and port on the
  VMs, TCP or UDP), and an optional TCP health check. The list shows the
  address, the VMs behind and the state.
- **IP Pools**: ranges (subnet, first and last address, gateway), an
  optional VM network, priority and namespace (`*` makes the pool global).
  An address still held by a vanished load balancer is **released** from
  the pool's window.
- **Host Networks**: an interface `<network>-br.<VLAN>` on each chosen host,
  with DHCP or one static address per host (same subnet), optionally the
  underlay of the overlay networks. Harvester sets no route.

On the command line: `harvester-resources clusternetwork`, `netconfig`,
`vmnet`, `lb`, `ippool`, `hostnet` and `netsetting`.

Tried for real on the three-node bench: cluster network and configuration
created, MTU changed and restored, the configuration moved to another
cluster network and back, VLAN, trunk and untagged networks created and
changed (gateway probe answered), a static host network on the three hosts,
the migration network proven by a live migration, the storage and RWX
networks applied with the VMs stopped and restored, load balancers by DHCP
and by pool reached over SSH from outside, an orphan address released.

### Overlay and underlay networks: NAT, provider networks, policies (1.66.0)

Three windows complete the kube-ovn part of Harvester's Networks menu. Each
starts with the **health of kube-ovn**: the OVN database, the controller, and
the hosts where kube-ovn's network agent is not ready. (A host removed and
joined again once left the OVN database without quorum for hours, silently;
the windows now say so first.)

- **Provider networks** (Underlay tab, button of the same name): provider
  networks (kube-ovn takes a NIC of every host into a bridge `br-<name>`, with
  its addresses and routes; a NIC already bonded by Harvester, the management
  one included, is refused), their VLANs (0 is untagged), and **external
  networks**: the LAN side of NAT gateways, an underlay subnet at the real
  LAN prefix and gateway with a range of addresses nobody else uses. Only the
  first of the range can be picked by kube-ovn (the gateway's own address);
  external IPs take the next ones.
- **NAT & Internet** (Overlay tab): **NAT gateways** of a VPC (a pod in a VPC
  subnet at a LAN IP, going out through an external network; the console
  adds the VPC default route through it, which kube-ovn never does, and
  removes it with the gateway), **external IPs** (the next reserved address
  is proposed), **SNAT** and **DNAT** rules. kube-ovn freezes these objects
  once ready: they are deleted and created again, rules first, then the
  external IP, then the gateway, an order the console enforces.
  With kube-ovn before 1.16.1 (Harvester 1.8), a gateway's pod loses its
  own network to the tenant network and nothing comes back through it
  (kube-ovn issue 6632): the console repairs it when it creates the gateway,
  flags a gateway that broke again (kube-ovn rewrites it when its container
  restarts), and offers **Repair**. Harvester 1.9 ships a kube-ovn without
  the problem.
- **Policies** (Overlay tab): network policies aimed at VMs by name, with
  incoming and outgoing rules (anyone, a network, a namespace or some VMs,
  and ports), and a lax mode, on by default, that keeps kube-ovn's DHCP
  working. kube-ovn applies a policy to every kube-ovn interface of the VMs
  it targets, never to a NIC on a Harvester VLAN bridge. A policy written
  with selectors the form does not handle is changed in YAML.

On the command line: `harvester-network apply|delete --kind
provider|vlan|external|gateway|eip|snat|dnat|policy` and `harvester-network
state`.

Tried for real on the three-node bench: a provider network on each host's
second NIC, an untagged VLAN, an external network on the LAN keeping six
addresses; a VM in a VPC subnet reached over SSH from outside through an
external IP and a DNAT rule; a policy that cut it and, once changed, let it
through again; everything removed in kube-ovn's order.

### Harvester settings, support bundles and kubeconfigs (1.67.0)

The **Advanced** section, under Cluster, holds the rest of Harvester's
Advanced and Support menus.

- **Settings**: the forty-odd settings Harvester's UI shows, grouped
  (general, network, security, performance, backup, upgrade, support, UI),
  filtered by words or to the modified ones. Each row says whether the value
  differs from the default and whether Harvester **applied** it (for a
  setting with a controller: its hash annotation is up to date and its
  `configured` condition carries no error, which is shown). Edit opens a
  typed window (list, number with its bounds, yes/no, text, JSON, PEM); the
  value is checked beforehand as Harvester's webhook would (log level, hotplug
  ratio 1 to 20, overcommit of 100 % or more, NTP servers without `http://`
  and without duplicates, grace period, memory overhead ratio, Longhorn v2
  memory, JSON and PEM forms), then written and followed in the dock until
  Harvester applies it. **Reset** goes back to the default (value removed).
  Settings that can cut an access (automatic disk provisioning, which
  formats disks; proxy, registry and RKE2 certificate rotation, which
  re-apply the RKE2 plan on every node; the Rancher registration URL, whose
  removal deletes the Rancher agent; TLS certificate and options; external
  UI source) ask to tick "I understand the risk" first. The storage,
  migration and RWX network settings open Network > Cluster Networks, where
  their checks live; `server-version` is read-only. Since 2.10.1 the TLS
  settings follow the ingress controller read on the cluster (HelmCharts
  and services of `kube-system`), not the version: under Traefik
  `ssl-parameters` is marked as having no effect and
  `traefik-default-tls-options` is the one applied; under ingress-nginx
  the reverse; with both or an unreadable cluster, no mark. Read for real
  on 27/11/2026: harv1 and harvlab (1.9.1) run Traefik; a
  `traefik-default-tls-options` written on harvlab changed the
  `kube-system/default` TLSOption within 20 s (hash annotation and
  `configured` condition updated), an `ssl-parameters` left it untouched.
  Note: Harvester 1.9.1's Traefik refuses every TLS 1.2 handshake with its
  ECDSA certificate (default options included, seen on harv1 and harvlab):
  setting `maxVersion` to `VersionTLS12` makes the VIP unreachable.
- **Secrets never reach the page**: the TLS private key, S3 keys, registry
  passwords, proxy credentials and the token of the Rancher import URL (it
  gives the cluster agent's credentials) are shown as `•••`. Left as they are, the
  server puts the real ones back from the cluster when saving; S3 keys and
  registry passwords, which Harvester itself removes from the setting once
  applied, must be typed again.
- **Backup target**: an NFS or S3 form (endpoint, bucket, region, keys,
  virtual-hosted style, refresh interval) and **Test**, which asks Harvester
  whether it reaches the saved target (its own health check). Harvester
  connects to a new target before accepting it and refuses a change while a
  backup or a restore runs.
- **Support bundles** (Support tab): Harvester's own diagnostic archive.
  New asks for a description (required by Harvester), an issue link, extra
  namespaces and the timeouts; the collection is followed to its end, then
  the archive downloads through the API server and stays on the cluster
  until it expires or is deleted. The console's own anonymised bundle
  remains in the top bar.
- **Kubeconfigs** (Support tab): safer than Harvester's download, which
  hands out an administrator's credentials. Each kubeconfig is a service
  account bound to one chosen role (view, edit, admin, cluster-admin or
  Harvester's own roles), on the whole cluster or one namespace, with a
  token that expires (1 hour to 90 days). The form warns when the role
  reads Secrets: on Harvester, `view` does, because Harvester adds its own
  view rules to it, cloud-init data included. The file is downloaded once;
  the console keeps no copy and never logs the token. **Revoke** deletes
  the account: the token stops working at once.

Administrators only, for every change and for the whole Support tab (a
bundle holds the cluster's logs, a kubeconfig a token). On the command line:
`harvester-resources setting set|reset|test-backup-target`,
`harvester-resources supportbundle create|delete` and
`harvester-resources kubeconfig create|revoke --out <file>`.

Tried for real on harv1: the log level, the hotplug ratio (copied into
KubeVirt by Harvester) and the grace period changed and reset; the backup
target tested; a support bundle collected in under six minutes, downloaded
and deleted; a kubeconfig with `view` on `default` that listed the VMs, was
refused elsewhere, and stopped working as soon as it was revoked. On the
three-node bench: an NFS backup target set, reached by Longhorn, tested and
removed.

### PCI, USB and SR-IOV devices (1.68.0)

Three more tabs in **Advanced**, as in Harvester (they need the
`pcidevices-controller` add-on; without it the tabs say so and open
Add-ons):

- **PCI Devices**: every PCI device of every host, filtered by words, host
  or the ones in passthrough: address, description, vendor and device IDs,
  the driver in use (and the host driver it had), its **IOMMU group** (the
  whole group goes with it, said before enabling), the VMs using it.
  **Enable passthrough** detaches it from the host for VMs, **Disable**
  gives it back; one at a time or by selection. A device without an IOMMU
  group cannot be passed; one a VM uses cannot be given back.
- **USB Devices**: the same for USB devices (vendor, product, path).
- **SR-IOV Networks**: the SR-IOV network cards not taken by a cluster
  network, with the number of **virtual functions** they expose: enable
  with N, disable (refused while a virtual function is in passthrough); to
  change N, disable first. Each virtual function becomes a PCI device,
  marked as such, to pass like any other.

The VM editor offers PCI and USB devices in the same list, with their
passthrough state. A USB device takes the name of its USBDevice, which is
how Harvester knows a VM uses it.

A trap of Harvester 1.8, met on the bench: a device removed from a stopped
VM stays listed in the VM's allocation annotation, and Harvester then
refuses to give it back ("already in use with vm"). Harvester 1.9 rebuilds
that annotation from the VM; the console does the same before disabling,
and says so in the dock. A running VM's allocation always counts.

Since 2.11.2 the VM editor warns, on every section, when the VM sets a time
zone (`spec.domain.clock.timezone`) on Harvester 1.9.x: the virt-launcher
image of these versions has no time zone data, so the setting is ignored
and the guest clock runs in UTC (harvester-reports rule `WIN-CLOCK-UTC`).
The advice follows the OS of the VM (label `harvesterhci.io/os`): on
Windows, `RealTimeIsUniversal=1` in the guest; on Linux, keep the hardware
clock in UTC and set the time zone inside the guest (`timedatectl
set-timezone`); with no OS set, both. Other versions
show nothing; the version is read when the editor opens.

GPU pages (vGPU, SR-IOV GPU, MIG) are not shipped: no GPU Harvester
supports is on the benches, so nothing could be tried for real.

On the command line: `harvester-resources device pci-enable|pci-disable|
usb-enable|usb-disable --name <device> [--name ...]` and
`harvester-resources device sriov --name <card> --vfs N`.

Tried for real on the three-node bench (emulated devices: an e1000e card,
an igb card with SR-IOV, a QEMU tablet): the e1000e passed to a VM on its
host (the device is in the VM's libvirt domain), refused back while used,
given back to its driver after; two virtual functions created on the igb,
one passed then given back, SR-IOV refused off while it was taken, then
disabled; the tablet passed to a VM on another host and given back.

### GPU inventory (1.92.0, Shared resources since 1.93.0)

**Shared resources** is a top-level group of the menu, right after
Containers: what VMs and containers share. The GPUs of a node serve both
(passthrough, vGPU, MIG-backed vGPU for VMs; whole GPUs for containers).
Its first entry, **GPU**, lists the GPUs of every declared cluster. The
view does not follow the cluster chosen at the top: it shows the whole
fleet, with a **Cluster** filter (all clusters by default) and a Cluster
column. Since 1.93.0 it is no longer under Cluster > Advanced. It is
read-only. A unit is what a booking hands out (Bookings, 1.94.0):

- **Whole GPU**: a PCI device of class `0300` (VGA) or `0302` (3D) from
  NVIDIA (`10de`) or AMD (`1002`), given to a VM in passthrough. An Intel
  integrated GPU is not counted. The virtual functions of an SR-IOV GPU are
  not counted as whole GPUs.
- **vGPU**: a `VGPUDevice`, with its vGPU type (`NVIDIA A2-4Q`) and its
  parent GPU (the `harvesterhci.io/parentSRIOVGPUDevice` label, or the
  parent address and the node).
- **MIG instances**: one row per GPU with a `MigConfiguration`. It shows
  the instances created per profile, how many more are possible, and the
  sync state (`synced`, `out-of-sync` with Harvester's message, `disabled`).
  An instance is used through a MIG-backed vGPU: the used instances of a
  GPU are its used vGPUs.
- **Container GPUs**: the `nvidia.com/*` and `amd.com/gpu` resources of a
  node marked `harvesterhci.io/gpu-baremetal-workloads=true`. The resource
  names of passthrough devices and vGPUs, which nodes also announce for
  KubeVirt, are left out.

Each unit has a state: **free**, **used** or **disabled**. A whole GPU is
disabled when its passthrough is off, or when it is split into vGPUs,
partitioned with MIG or given to containers; the tooltip says which. The
consumer is a VM (its spec and the allocation annotation Harvester writes
when it starts) or a pod (its GPU requests). A VM opens its settings; a pod
opens All clusters containers, filtered on it. Pods of system namespaces
count too, marked, without a link (the Containers view hides them).

On top, one card per type: total, used, free. A disabled unit counts in the
total, not in the free ones. Filters: cluster, node, type, state, text. The cards follow the cluster and node filters.

Nothing is left silent. Without the `pcidevices-controller` add-on, the
view says so and links to Add-ons; container GPUs stay listed. A missing
vGPU or MIG resource type is said as "not available", never an error. A
cluster with no GPU says "No GPU on this cluster" when it is the chosen
filter. A cluster that is off, refuses the read or has no add-on is said.

API: `GET /api/gpus/<cluster>`, `GET /api/gpus-all`, read with your
identity. Command line:
`bin/harvester-gpus.py list [--cluster NAME | --kubeconfig FILE] [--json]`.

**What is verified, and what is not.** The vGPU, MIG and container GPU
cases are verified against the Harvester object shapes (the
`devices.harvesterhci.io/v1beta1` resources and controllers of
harvester/pcidevices), reproduced as test fixtures. They are **not
verified on real vGPU or MIG hardware**: our benches have none. The real
read was done on harv1 (Harvester 1.9.0, add-on on, every resource type
present, one Intel integrated GPU): the view says "No GPU on this cluster".

### GPU bookings (1.94.0)

**Shared resources > Bookings** books GPU units of a cluster on a time
slot, for a person or a group. **A booking reserves the slot in the
console; it is not yet enforced on the cluster**: nothing is attached,
nothing is stopped at the end of the slot. The view and the form say so.
Quotas (1.95.0, see below) are checked by the console when a booking is
created, not on the cluster.

What can be booked:

- one **specific unit** of the inventory: a whole GPU or a vGPU (one unit,
  one slot);
- a **number of units of a model** on the cluster: whole GPUs of a model,
  vGPUs of a type (`NVIDIA H100-20C`), MIG instances of a profile
  (`MIG 3g.40gb`), container GPUs of a resource (`nvidia.com/gpu`).

A booking has a holder (you by default, another console account, or a
group: a console role or a Rancher group name, free text), a start and an
end (the end after the start, 90 days at most, not already over), an
optional target (a VM or a container workload of the cluster) and a note.
Its state is computed: **upcoming**, **active**, **ended**, or
**cancelled**.

**Conflicts are refused at creation**, with the reason:

- the same unit booked on overlapping slots;
- at some instant of the slot, more units of a type and model booked than
  the cluster has. A booking of a specific unit counts in its model.

Slots are half-open: a slot that ends at 13:00 and one that starts at 13:00
do not overlap. The capacity comes from the GPU inventory of the cluster,
read with your identity: the units that are not disabled; for MIG, the
instances **created** for the profile (a possible instance that is not
created cannot be handed out); for containers, the allocatable resource of
the nodes that are not cordoned. "Free now" is the capacity minus the
larger of the units in use and the units booked now. A MIG-backed vGPU and
the MIG instance behind it are counted apart (known limit).

Views:

- **Calendar**: one row per bookable type and model of each cluster
  shown, booked or not (an empty row means nothing is booked that week),
  with how many units are free now ("1 of 2 free now"). Plus a row for a
  model that only has bookings left. The week from Monday, booked slots as
  bars (stacked when they overlap, yours outlined), a marker for now,
  previous and next week. The cluster filter applies to the rows.
- **My bookings**: those you created or hold.
- **All bookings**: every booking, with **Cancel** for those you may
  cancel, confirmed in the page.

**New booking** opens a form: cluster, type, what (any unit of a model, with
how many are free now, or one specific unit), count, holder, start and end
in your local time (default: in one hour, for four hours), target, note.
The slot is checked while you type and the form says why it would be
refused. Once the booking is accepted, the form closes: the action stays in
the dock and a notification says when it is done. A refusal keeps the form
open with the reason.

Elsewhere:

- **Shared resources > GPU** shows on each unit whether it is booked now or
  within a day, and a **Book** button that opens the form prefilled (the
  unit for a GPU or vGPU, the profile or resource otherwise). A booking of
  that very unit says "Booked by <holder> until <end>". A booking by count
  takes no unit in particular: every unit of the model says "1 of 2 booked
  now" (amber when the model is fully booked), the holders are in the
  tooltip.
- The container create form (container GPUs) and the VM settings
  (passthrough section: GPUs, vGPUs, MIG) show what is free now, what is
  booked now, whether you hold a booking, and a link to Bookings. These
  hints are read-only.

Rights: a viewer reads; an operator creates and cancels the bookings they
created or hold; an admin cancels anyone's. Creating and cancelling are
tracked actions (dock, Activity). A cancelled booking stays in the
history.

Storage: a SQLite database of the console, `bookings.db` next to
`notes.db` (or `HARVESTER_OPS_BOOKINGS_DB`), in WAL mode. The console
reads it; only the command line writes, and it checks the conflicts again
inside its write transaction, so two bookings started at once cannot both
pass.

API: `GET /api/bookings` (`?cluster=`, `?scope=mine`),
`GET /api/bookings/options/<cluster>`, `POST /api/bookings/check` (nothing
written), `POST /api/bookings` (202 with the action id, 409 with the
reasons), `POST /api/bookings/<id>/cancel`.

Privacy (2.0.2): a Rancher session sees no booking of a cluster Rancher
hides from it. The screen only says how many clusters are not shown
("Clusters not shown: N"), never their names.

Command line: `bin/harvester-bookings.py list|check|create|cancel`. The
console reads the GPU inventory with your identity and passes it in the
request (`inventory` in `--spec`), so the script does not need the
cluster. On its own, the script takes `--inventory FILE` (the JSON of
`harvester-gpus.py list --json`), or reads the cluster with
`--kubeconfig`, or the declared cluster of the same name.

**What is verified.** Checked for real on the simulated GPU cluster
`gpudemo` (kwok bench, real-shaped pcidevices objects): capacities read
from its inventory, a specific vGPU refused on an overlapping slot and
accepted back to back, three `MIG 3g.40gb` refused (two created), a
disabled vGPU refused, create and cancel as tracked actions. Bookings are
not checked against real GPU hardware.

### GPU usage and quotas (1.95.0)

**Shared resources > Usage** counts GPU-hours over a period (this week,
this month, last month, or a range of days) and sets quotas. Two measures,
side by side, per holder:

- **Booked**: units x duration of the bookings in the period, cut at its
  edges. A cancelled booking counts from its start until its cancellation
  if the slot had started, and not at all otherwise.
- **Consumed**: the GPU units really held, sampled by the console. A
  background sampler of the console reads the GPU inventory of every
  declared cluster every 5 minutes (`HARVESTER_OPS_USAGE_INTERVAL`, in
  seconds, 30 to 3600) with the console's own kubeconfig (read-only, like
  the cluster watchers, and with the same collector as the GPU view), and
  writes one sample per held unit into `usage.db` (next to `bookings.db`,
  or `HARVESTER_OPS_USAGE_DB`; samples kept 400 days). A sample counts the
  time since the previous sample of the same consumer on the same unit when
  that one is at most two intervals old, one interval otherwise: a longer
  gap (console stopped, cluster unreachable) is not filled. An unreachable,
  powered-off or unreadable cluster is noted and skipped. `HARVESTER_OPS_USAGE=0`
  turns the sampler off.

A consumer (a VM, or a pod) is tied to a person or a group by a booking
that **targets** it (the VM, or the container workload the pod belongs to)
on the same cluster at that time. Otherwise it stays **without booking**,
listed under its namespace. The gap between the two measures is shown:
**waste** is booked time left unused (booking by booking, on the part
already past), **out of rule** is use without a booking, or beyond the
number of units booked.

The view: four totals, a chart of GPU-hours per day (booked as outlined
bars, consumed as solid bars, days in your time zone), and a table per
holder (booked, consumed, the quota of the month with a progress bar and
what is left, waste, out of rule). A row unfolds into its detail per
cluster and unit type. **CSV** downloads the same report from the console
(one row per holder, then one per cluster and type). The view says when
the sampler last ran and which clusters it could not read, and says so when
nothing has been sampled yet.

**Quotas**, per person or group: a cap of **booked** GPU-hours per
calendar month (UTC) and, optional, a maximum of units booked at the same
time (all clusters). An admin sets them in the **Quotas** window of the
view (or the **Quota** button of a holder's row); viewers and operators see
them. They apply when a booking is created: it is refused, with the reason,
on the same path as the conflicts (the booking form says it while you type,
the command line checks again in its write transaction). Bookings already
made stay. Nothing is enforced on the clusters. The quota is the holder's:
an operator booking for a group uses the group's quota.

Known limits: a MIG instance is held by a MIG-backed vGPU, so its use is
counted as that vGPU (type `vgpu`); a unit used by a consumer the inventory
cannot name is not counted; the days of the chart use the time zone offset
of the browser at the time of the request.

Rights: everyone reads the report and the quotas; setting or removing a
quota needs the admin role and is a tracked action (dock, Activity).

API: `GET /api/usage?from=&to=&tz=` (ISO 8601 bounds, default this month
UTC; `tz` in minutes east of UTC), `GET /api/usage.csv` (same parameters),
`GET /api/usage/quotas`, `POST /api/usage/quotas`
(`{holder: {kind, name}, monthly_hours, max_units}`, 202 with the action
id), `DELETE /api/usage/quotas` (`{holder}`).

Privacy (2.0.2): for a Rancher session, the report, the chart, the CSV and
the sampler line leave out the clusters Rancher hides from it, and the
consumers without booking that only run there. The view says how many
clusters are not shown, never their names. The quota of the month still
counts every booking of the holder, as the check of a new booking does.

Command line: `bin/harvester-bookings.py usage [--from --to] [--tz]
[--json | --csv]` and `bin/harvester-bookings.py quota list|set|delete`
(`set --holder USER | --group NAME [--monthly-hours H] [--max-units N]`).

**What is verified.** The sampler ran for real against the simulated GPU
cluster `gpudemo` (kwok bench) with temporary databases: it recorded the
units held by the VMs `prod/train`, `ml/notebook`, `ml/big` and the pods
of the Deployment `ml/trainer` (two GPUs, workload resolved from the pod),
noted an undeclared kubeconfig as unknown, and the report tied
`ml/notebook` and `ml/trainer` to their bookings and the other two to
their namespaces. A booking over a group's monthly quota was refused with
its reason. Not checked against real GPU hardware.

### Upgrading Harvester (1.69.0)

**Upgrade**, in the Overview header (and on the `server-version` setting, as
in Harvester), opens a window per cluster. Since 2.0.0 the same content is
also the host's Parameters > **Upgrade** tab, and the Overview button leads
there.

- **Before**: the current version, and two ways to go:
  - **a version**: a Harvester `Version` object. The list says which ones
    this cluster can reach, with the reason Harvester would give; Harvester
    itself only checks that after downloading the 8 GB ISO. A version is
    added from its published `version.yaml` (the console reads it) or
    deleted. When Harvester's version checker is on, it deletes the versions
    it does not offer itself at its next hourly check: start soon after
    adding one;
  - **an ISO of the console** (the Bare-metal store): the air-gapped path.
    The console reads the Harvester version inside the ISO, checks its
    SHA-512 (Harvester does not; the published `.sha512` file is used when it
    sits next to the ISO), serves it to the cluster through its token
    counter, waits for Harvester to import it, then starts the upgrade.

  Options: collect the upgrade logs (Harvester keeps them in a 1 GiB volume
  until the upgrade is dismissed; without rancher-logging it deploys its own
  collector), skip the check of detached single-replica volumes. The checks
  Harvester's webhook would refuse on are listed beforehand (another upgrade
  running or cleaning up, hosts not ready or cordoned, degraded volumes on
  three hosts or more, backups running, schedules not suspended, add-ons
  changing state, Harvester's charts not ready). The release notes of the
  target are linked, and "I have read and understood the upgrade
  instructions" is required, as in Harvester.
- **During**: each step with its time (logs, ISO downloaded with its
  percentage, repository, images preloaded, system services, hosts,
  completed), the state of every host (a host paused by the manual mode of
  `upgrade-config` can be resumed), what the new version brings. The start
  is an action followed to the end in the dock; the cluster API disappears
  while Kubernetes and the hosts restart, and the console keeps following
  (up to 45 minutes without an answer). **Follow** attaches a new action to
  a running upgrade, after a console restart for instance.
- **After**: success, or the cause of the failure (Harvester puts it in the
  reason of the Completed condition, or in the first failed step, or in a
  host); **Logs** packages and downloads the upgrade logs; **Dismiss** lets
  Harvester remove the log collector and its volume. **Abort** deletes the
  upgrade while Harvester still accepts it, before its hosts are touched
  (Harvester then cleans up, its logs and ISO image included).

**Target v1.9.1 or later (2.10.1).** The checks below are judged on the
version read from the target (name of the `Version`, `harvester-release.yaml`
of an ISO), never on a file name, and only for a target of v1.9.1 or later:

| Code | Level | When |
|---|---|---|
| `lvm-pre-ga-volumes` | blocking, can be forced | LVM volumes made before the LVM driver went GA (the release notes say they cannot be recovered after the upgrade) |
| `lvm-striped-volumes` | warning | volumes of a class `type: striped` (deprecated in 1.9.1) |
| `rancher-vcluster-deprecated` | warning | add-on `rancher-vcluster` enabled (removed in v1.10.0, replaced by rancher-k3k) |
| `ingress-nginx-objects` | warning | your Ingresses of class nginx or with `nginx.ingress.kubernetes.io/*` annotations on a cluster still under ingress-nginx; Harvester's and Rancher's own Ingresses (`cattle-*`, `harvester-system`, `longhorn-system`, `kube-system`) are migrated by the upgrade and not counted |
| `vm-migration-failure-policy` | information | the choice below |

For every target, `console-ingress-expose-present` (warning) says the
console's `ingress-expose` stand-in for CAPHV v0.10.1 exists: Harvester
deletes it when its controller restarts under Traefik; since 2.11.0 the
console puts it back by itself after the upgrade (Troubleshooting).

**Shut down VMs whose migration fails** (`shutdownVMOnMigrationFailure` of
`upgrade-config`, new in Harvester 1.9.1 and not offered by its interface):
the box starts from the value in place. Ticked, the upgrade shuts down a VM
it cannot migrate instead of waiting for it; unticked on a value `true`,
the console writes `false`. The start action writes the value, keeps the
previous `upgrade-config` on the `Upgrade` object (annotation
`harvester-ops.io/upgrade-config-before`) and sets it back when the upgrade
is over: at the end of the start action, or, when that action was
cancelled, timed out, lost the cluster API or the console restarted, at the
end of a **Follow** of the running upgrade or at its **Dismiss** once it is
over. **Abort** sets the value back before it deletes the `Upgrade` (the
annotation goes with the object), and the start action sets back the value
it kept when the `Upgrade` was deleted elsewhere (Harvester's interface).
A new upgrade first sets back a value left by a finished one, so that value
never becomes the "previous" one. The window says when a finished upgrade
still has a value to set back, and shows the box only for a target that
reads the key (1.9.1 or later). Harvester 1.9.0 accepts the key (server dry-run on
harvlab2).

Harvester 1.9.1 also installs Kube-OVN v1.16.2, whose add-on pings
`1.1.1.1` and resolves `google.com` every minute
(`pingerExternalAddress`, `pingerExternalDomain`, read on harvlab): expect
that traffic in an egress capture, and change the add-on values for an
air-gapped site. A clean upgrade from 1.8 is not replayed by the console in
2.10.1: on harvlab2 (1.8.2 upgraded to 1.9.0 in September) the 1.9.0
upgrade left RKE2 switched to Traefik with the `rke2-traefik` chart never
installed (`chart-content-rke2-traefik` missing, Harvester issue #11741,
fixed in 1.9.1): no ingress controller runs and the VIP does not answer
HTTPS, while the Kubernetes API (and so the console) works.

Administrators only. On the command line: `harvester-resources upgrade
version-add|version-delete|start|follow|logs|dismiss|abort|resume-node`
(`start --shutdown-vm-on-migration-failure` or
`--no-shutdown-vm-on-migration-failure`, `--force-lvm-pre-ga`).

### Monitoring and logging (1.70.0)

**Monitoring & Logging**, in the Cluster menu, gathers what Harvester spreads
over its Monitoring and Logging pages, in four tabs.

- **Metrics**: without rancher-monitoring, what the cluster knows right now
  (metrics-server): each host's CPU and memory, and each running VM's CPU in
  cores and as a share of its vCPUs, and its memory. With rancher-monitoring,
  Prometheus adds the cluster's CPU, memory, disk and network, and per VM its
  CPU share, memory used, network and disk traffic. The VM CPU from Prometheus
  is the time the guest spends on its vCPUs (Harvester's own VM dashboards
  divide it by 1000 and show near zero); the current view counts the VM's
  container, QEMU included, and reads higher (on harvlab, 0.2 % against 3.8 %
  for idle VMs). The add-ons are one click away when monitoring is off.
- **Alerts**: the AlertmanagerConfig objects of the namespaces, with their
  receivers (webhook, Slack, email, PagerDuty, Opsgenie, Microsoft Teams) and
  their route (grouping, delays, matchers). A receiver's secret values are
  typed in the form and become a Secret of the namespace; only the reference
  is kept. The events Kubernetes records against a configuration (Alertmanager
  refusing it, for instance) are shown with it.
- **Flows**: Flow (one namespace) and ClusterFlow (whole cluster) objects of
  the logging operator, of three kinds as in Harvester: logging, audit (the
  API server's audit log, through Harvester's `harvester-kube-audit-log-ref`)
  and event (the Kubernetes events collected by Harvester's event tailer).
  The form only offers the outputs a flow may use (its namespace's outputs,
  the cluster outputs, audit outputs for an audit flow), with selection rules
  (labels, hosts, namespaces, include or exclude) and filters in YAML.
- **Outputs**: Output and ClusterOutput objects, with a form per target
  (Elasticsearch, OpenSearch, Loki, Splunk HEC, syslog, Kafka, forward, S3,
  HTTP, file, null). Secret fields work as for receivers. An output used by a
  flow cannot be deleted until the flow changes. A file output's path must
  contain `${tag}` (fluentd splits its buffer by tag); the form proposes one.

Every object shows the state the logging operator gives it: applied,
inactive (no flow uses it yet), problems (with the operator's words), pending.
Saving waits for the operator, then for fluentd's configuration check: when
fluentd refuses the new configuration, it keeps the previous one and nothing
changes in the log flow, so the console says it with fluentd's own error
instead of "saved". A failed check of a Logging is also shown above the
lists. Saving an unchanged object writes nothing.

Reading is open to every role; changing is for administrators. On the command
line: `harvester-resources monlog output-apply|output-delete|flow-apply|
flow-delete|amc-apply|amc-delete`.

### Importing VMs from VMware, OpenStack or an OVA archive (1.71.0)

**VM Import**, in Imports and migrations of a Harvester host since 2.0.0
(`#harvester/<c>/imports/vmimport`; VM Import / Export section of the menu
from 1.77.0, under Cluster before), drives Harvester's vm-import-controller
add-on (enable it in Add-ons first; the section says when it is off).

- **Sources**, one tab per provider:
  - **VMware**: the vCenter SDK address (`https://vcenter/sdk`), the exact
    datacenter name and an account allowed to export VMs;
  - **OpenStack**: the Keystone address, the region, the project's user,
    password, project and domain, and the upload retries;
  - **OVA**: the address of an `.ova` file over HTTP or HTTPS, with an
    optional user, password or CA certificate, and the download timeout
    (600 s by default, it covers the whole download: raise it for a large
    archive, 0 for no limit).

  Typed credentials become a Secret of the source's namespace (named
  `<source>-creds` unless you name it), with the key the controller expects
  for each type (the CA certificate key differs between the three); an
  existing Secret can be used instead. Each source shows whether the
  controller reached it (ready), could not (not ready), or never checked
  it (missing Secret, refused login). Harvester keeps the reason only in
  the controller's log: **Why** shows its error lines for that source. A
  ready source is never checked again by Harvester: **Check again**
  recreates it. A source used by an import in progress cannot be changed
  or deleted; deleting a source also deletes the Secret the console
  created for it.
- **Imports**: the VM to import (its name in vCenter, the server's name or
  ID in OpenStack, the name to give it for an OVA), the target namespace,
  the storage class of its disks, and the mapping of the source's network
  cards to VM networks. A card without a line is dropped; with no line at
  all the VM gets a single card on the pod network. Advanced: default card
  model and disk bus, skipping the checks on the source, and for VMware the
  folder, the guest shutdown timeout and a forced power-off (needed without
  VMware Tools). The form shows the name the VM will get in Harvester.

  What the controller would loop on without saying anything is refused
  before writing: a VM name that is not valid in Harvester, image names
  over 63 characters (`vm-import-<import>-<disk>`), a network mapped twice
  or to a network that does not exist, a VM of the same name not created
  by an import. Each import shows its step (checks, export from the
  source, images, VM created, VM running), the progress of each disk's
  image and a link to the VM once created. An import is followed to the
  running VM in the dock; one blocked without changing state for five
  minutes is ended with the controller's reason. Deleting an import once
  done leaves the VM and its images; before that, its images go with it
  and a VM already created stays.

Verified for real: an OVA imported end to end on harv1, and VMware sources
against vcsim (the vCenter simulator of the controller's own tests). The
export of a VM from a real vCenter or OpenStack is not verified: none is
available on the test benches.

Reading is open to every role; changing, and the controller's log, are for
administrators. On the command line: `harvester-resources vmimport
source-apply|source-recheck|source-delete|import-create|import-follow|
import-delete`.

### VMware migrations with Forklift: installation, VDDK image, vCenter provider (1.75.0)

Harvester 1.9 does not ship Forklift. `harvester-forklift install` puts
cert-manager (from the console's own Cluster API bundle), the experimental
forklift-operator add-on (chart 1.9.0, images `v1.8.2` by default,
`--image-tag` for another) and the ForkliftController on the cluster, in
that order; images are pulled from `registry.rancher.com/harvester` (plan a
mirror in airgap). If Harvester itself already carries a forklift-operator
add-on (expected from 1.9.1), the console enables it as it ships and never
rewrites its chart or its values. That path is not verified for real yet:
no bench runs a Harvester that ships this add-on.

**VMware migrations**, in Imports and migrations of a Harvester host since
2.0.0 (`#harvester/<c>/imports/forklift`), right after VM Import, opens
three tabs:

- **Preparation**, three steps in the order they must be done, each with
  its state and its button: Forklift (install or resume, with the parts
  read back: cert-manager, add-on, operator, controller, components, and
  the inventory access, the service account `harvester-ops-inventory`
  through which the console reads Forklift's inventory; it is set at the
  end of the installation, so an installation stopped earlier, or a
  Forklift installed another way, shows it missing and offers Resume); the
  VDDK image (VMware's archive is given once to the console's own store and
  serves every cluster; the target image is proposed from Harvester's
  `containerd-registry` setting, and Harvester's own credentials for that
  registry are reusable without being shown, Harvester 1.9 keeping them in
  a fleet-local secret, or credentials can be typed instead; the cluster
  remembers the last image pushed and the form offers it again); and
  vCenter sources, with a count of how many are ready and a link to the
  next tab. What is being typed in the VDDK step (image, registry account,
  archive choice) and an upload in progress are kept while the tab refreshes
  itself; Refresh reads everything again. A link from VM Import > VMware
  opens this tab.
- **vCenter sources**: one block per vSphere provider, its state
  (checking, ready, or refused with Forklift's message), its VDDK image if
  any, and how many migration plans use it. Adding a source can take a
  vCenter already declared in VM Import without retyping its password,
  read on the server; typing one instead asks for the address, a user, a
  password, and a certificate (CA certificate, or insecure). Changing a
  source never asks for the password again unless one is typed, and keeps
  the TLS setting unless it is changed. Deleting is refused while a
  migration plan uses the source. A new source never replaces an existing
  provider of the same name: the window says the name is taken. Every
  provider made by `harvester-forklift`, from the tab or on the command
  line, carries the console's label `harvester-ops.io/managed` and can be
  changed; a vSphere provider made by another tool is never changed (its
  Change button is disabled and `provider-apply` refuses its name), it can
  only be read and deleted. A window stays tied to the cluster it was
  opened for, even if the tab moves to another cluster before Save.
- **Inventory**, read-only: pick a source, then VMs, networks or
  datastores, search by name, and for VMs a filter on the ones that can
  move warm (Changed Block Tracking on). Each VM shows its CPUs, memory,
  disks, whether CBT is on, and Forklift's concerns translated to plain
  text (critical, warning, information).

On the command line: `harvester-forklift status|install|vddk-image|
provider-apply|provider-delete|inventory`. `install` takes
`--chart-version` and `--image-tag`, and either `--cert-manager-manifest`
or `--cert-manager-from-bundle` (the console's own Cluster API bundle).
`vddk-image` builds the init image from VMware's archive and pushes it,
registry credentials on stdin or in a private file (`--spec`); with
`--cluster` or `--kubeconfig` it also records the pushed image on the
cluster (ConfigMap `forklift/harvester-ops-vddk`), so a later form offers
it again. `provider-apply` reads its request as JSON (`url`, `user`,
`password`, `insecure` or `cacert`, `vddk_image`) from stdin or `--spec`,
sets the inventory access if it is missing, and refuses a name already
taken by a provider it did not make (another tool's vSphere provider, or
Forklift's own `host` provider); `provider-delete` refuses a provider that
is not a vCenter, and one a plan uses; `inventory` reads `vms`, `networks`
or `datastores` as Forklift sees them.

**Airgap.** The console pulls the VDDK base image
(`registry.suse.com/bci/bci-busybox:16.0`) itself, from its own host: in
airgap, set `HARVESTER_OPS_VDDK_BASE` in `/etc/harvester-ops/env` to a
mirror of it (`--base` on the command line). That base image, or its
mirror, is always pulled anonymously over HTTPS, trusted through the
system certificate authorities of the console's image: a mirror served
in plain HTTP, or one that needs credentials, is not supported yet. The
target registry (where the built VDDK image is pushed) is trusted the
same way through those authorities: a registry signed by an internal one
is not supported yet, but plain HTTP and credentials both work there.
Only the cert-manager manifest comes from the console's Cluster API
bundle; its images, like Forklift's, are pulled by the cluster: mirror
them. The cluster must also be able to pull from the registry the VDDK
image is pushed to (Advanced > containerd-registry).

Checked for real on the harvlab2 bench, against the nested vCenter of
vmwlab, from the tab: this was also the first real check of a VM Import
VMware source against a real vCenter, not only vcsim. Warm migration
waves, cutover, rollback and the global view came in 1.76.0 (next
section).

Reading is open to every role; changing is for administrators, and every
write (Forklift installed, the VDDK image pushed, a source added, changed
or deleted) is a tracked action, in the dock and in Activity.

### Warm VMware migrations: waves, cutover, rollback, global view (1.76.0)

A **wave** is a batch of VMs from one vCenter source migrated warm
together: Forklift copies their disks while they run, then takes
incremental copies (Changed Block Tracking) until the **cutover**, where
each source is shut down, the last copy made and the VM started on
Harvester. The downtime is limited to that last step.

**Preparation**, two more steps:

- **Disk importer (CDI)**, as step 2. The CDI importer shipped with
  Harvester (`registry.suse.com/suse/sles/16.0/cdi-importer:1.65.0`) lacks
  nbdkit's VDDK plugin: every VMware disk copy fails
  (harvester/harvester#11773, still there in 1.9.1-rc1 and rc2). The step
  says which image the cluster uses (SUSE without VDDK, upstream, or
  other) and offers to switch to the upstream importer of the same
  version (`quay.io/kubevirt/cdi-importer:v1.65.0`, or its mirror in
  airgap). The setting lives on the `harvester-system/cdi-operator`
  deployment (`IMPORTER_IMAGE`, `OVIRT_POPULATOR_IMAGE`); the original
  image is recorded once, as an annotation, and "Back to the original
  image" puts it back. A Harvester upgrade may bring its own importer
  back: check this step again after every upgrade.
- **Interval between incremental copies**, below the steps: in minutes,
  from 5 to 1440 (60 by default in Forklift). It applies to the whole
  cluster and every open wave (`controller_precopy_interval` of the
  ForkliftController); saving it restarts the Forklift controller, and a
  copy already scheduled is not rescheduled.

**Inventory**: a VMware Tools column (running or stopped) and a "Warm
migration" column saying whether the VM is eligible and, if not, why (CBT
off, VMware Tools stopped: without them the cutover cannot shut the
source down, VM already in another open wave). Eligible VMs can be
ticked, then **Compose a wave** opens the compose window.

**Compose a wave**: a name (lowercase, digits and `-`, 40 characters at
most), the target namespace, for each vCenter network these VMs use a
Harvester VM network or the pod network, for each datastore a storage
class, and two options: keep static IPs, and **raw copy** (no guest
conversion). Conversion is on by default; a raw copy shortens the
downtime but the guest must already have virtio drivers (most Linux
guests): it is ticked by default when every VM runs Linux. When a Windows
guest is selected, raw copy **in compatibility mode** (SATA disks, e1000e
cards, devices Windows drives without extra drivers) is ticked instead, the
path verified for real in 1.87.0: a Windows Server 2025 VM (40 GiB, BIOS, LSI
SAS, e1000e) moved warm from vCenter to Harvester 1.9 in 2 min 03 s of
switchover and booted, its MAC kept. The guest conversion of the Forklift
shipped for Harvester 1.9 (virt-v2v 2.7.7) fails on that Windows while
reading its registry (`Hivex.Error`), after the source was stopped; untick
raw copy to try it on an older Windows. With a raw copy Windows sees a new
network card: a static IP is not carried over, the guest falls back to
DHCP. Install the virtio drivers later for better disk and network
performance. A VM already in an open wave, on
this cluster or on another cluster declared in the console, is refused
(a VM is identified by its vCenter and its `vm-NN` id); an unreachable
cluster is named in the answer without blocking the compose.
The disks must also fit (1.87.0): for each target storage class, the
console adds up the disks of the wave and compares them with the room
Longhorn's scheduler gives a new volume: the over-provisioning margin, as long
as each disk stays above the minimal free space (a new volume holds no data
yet, its size is not taken from the free space), one replica per node, a
degraded volume when there are fewer nodes than replicas. A wave that does not fit is refused with the
figures, at composition and again when its first migration starts. During
the copy, a disk still at 0 % because Kubernetes or Longhorn cannot provide
its volume shows **Disk copy waiting for storage**, with the reason read in
the events of the volume and of the import pod, instead of an endless
"copying disks".

**Waves**, a new tab: one block per wave, with its state (ready to start,
validating, refused by Forklift, copying, cutover scheduled, cutting
over, migrated, failed, back on the source, closed), its target
namespace, its VMs, the next copy and the scheduled cutover. The
actions:

- **Start**: a first full copy of the disks, then incremental copies at
  the set interval.
- **Cut over now** or **Schedule the cutover** (browser time); copies go
  on until then, and a scheduled cutover can be brought forward.
- **Back to the source**, for the whole wave or one VM, only once that
  VM's cutover has started: the console first checks it can reach the
  vCenter, stops the Harvester VM (found by its name, or by the `vmID` and
  `plan` labels Forklift sets), then powers the source on through the
  vCenter. Run again, it does not redo what is already done. If VMware
  stops the source on a question at power-on (for example a serial port
  file that already exists), the console says so with the question and its
  choices instead of calling the source powered on, and leaves that VM not
  rolled back: answer it in vCenter, then run the rollback again (1.84.0).
- **Close**: ends the wave, so its VMs can join another one; neither the
  Harvester VMs nor the sources are touched. When ticked, it also removes
  the `forklift-migration-precopy` snapshots Forklift leaves on the
  sources after a failed attempt (also possible later on a closed wave).
- **Delete**: removes the plan, its migrations and its maps; migrated
  VMs stay.
- **Follow** opens one window per wave: for each VM, the step
  (translated), the disk progress, the number of copies, how long the
  last one took and the time until the next, and the error with a hint
  when it is known (importer without VDDK, wrong VDDK image, VMware Tools
  missing).

A wave's objects (NetworkMap, StorageMap, Plan with `warm: true`,
Migration) live in the `forklift` namespace, labelled
`harvester-ops.io/managed` and `harvester-ops.io/wave`.

**Migrations (all clusters)**, the fleet entry **Migrations** of the side
menu since 2.0.0 (`#migrations`; third entry of the VM Import / Export
section from 1.77.0, next to Activity before): every VM of
every wave of every declared cluster, in one table (VMware VM, vCenter,
target cluster, wave, step, last copy, cutover), filtered by state and by
vCenter, with one block per cluster (Forklift installed or not, importer
image, sources, waves). An unreachable cluster is shown as such without
blocking the others; the view is read at most every 15 seconds per
person.

**Lanes** (1.80.0): the Waves tab switches between **Blocks** and
**Lanes** (the choice is remembered in the browser, Blocks by default).
Lanes put every wave of the cluster on one time axis, one lane per wave:
a line for now, a mark for each copy already made (the first full copy,
then the incremental ones; hovering a mark gives its start, end and
duration), the next copy, the scheduled cutover with its countdown, the
cutover window once it happened, and the wave state. The axis runs from
the start of the earliest wave to two hours from now (or 30 minutes
after the last scheduled cutover); the 6 h, 24 h, 7 days and Fit buttons
change the span. A maintenance window can be drawn on the axis (start
and end, kept in this browser only, per cluster): a visual aid, nothing
is sent to the cluster. Clicking a lane opens the wave's follow window.
Migrations (all clusters) offers the same lanes, one per cluster and
wave.

Before a wave is composed, started or switched over, the console checks that
no MAC address of its VMs is already carried by a VM of the destination
cluster (1.83.2). Harvester refuses a duplicate MAC even on a stopped VM, and
Forklift finds out only when it creates the VM, after the switchover has
stopped the source: the gesture is refused with the VM holding the address.
When the inventory cannot be read, the check is skipped and said so.

On the command line: `harvester-forklift wave-apply` (the wave as JSON on
stdin or `--spec`: `name`, `target_namespace`, `provider`, `vms`,
`networks`, `storages`, `skip_conversion`, `preserve_static_ips`),
`wave-start`, `wave-cutover [--at <RFC 3339>]`, `wave-status`, `waves`,
`wave-rollback [--vm vm-NN]`, `wave-close [--clean-snapshots]`,
`wave-delete`, `cdi-importer [--show|--upstream [--image <mirror>]|--original]`
and `precopy-interval <minutes>`. Rollback and snapshot removal talk to
the vCenter with the source's credentials (REST for power, SOAP for
snapshots, which the vCenter 8.0 REST API does not expose).

**Measured for real** on harvlab2, against the nested vCenter 8.0.1 of
vmwlab, Debian 11 with a 10 GiB disk: downtime of **6 min 24 s** with
guest conversion (about 4 min 30 of which is conversion), **1 min 44 s**
with a raw copy; rollback: 17 s to stop the Harvester VM, then the
source boot (about 5 min on this nested bench). Two waves run from the
console: immediate and scheduled cutover, raw copy and conversion, a VM
without VMware Tools and a VM already taken refused, rollback run again
with no effect, a close that removed three Forklift snapshots from the
real vCenter, the importer switched then recorded, the interval changed.

**Limits.**

- Without VMware Tools running in the guest, the cutover cannot shut the
  source down and fails; the inventory says so beforehand.
- The upstream CDI importer replaces a SUSE image: mirror it in airgap,
  and check again after every Harvester upgrade.
- The inventory reads Forklift at detail level 4 (tools, snapshots,
  UUID): heavier than before on a large vCenter.
- Refusing a VM already taken on **another** cluster is tested but not
  checked for real: only one bench runs Forklift.
- The cutover depends on the vCenter: on the nested bench a VM power-on
  took more than a minute to answer, hence a 5 minute wait before
  concluding it failed.

### LVM storage and downloading CDI images (1.74.0)

- **Images on a class outside Longhorn v1** (LVM, Longhorn v2, third-party
  storage) are now created as Harvester creates them: with the `cdi`
  backend. Until then the console asked for a Longhorn backing image
  whatever the class, and Harvester quietly put the image in a Longhorn
  class instead of the one chosen (seen for real on harvlab2 with an LVM
  class). Uploads from the browser follow the same rule.
- **Downloading a CDI image**: Harvester first copies the volume into a
  compressed qcow2 file, through a temporary downloader. **Download** says
  so, follows that preparation as an action, then fetches the qcow2 file;
  Harvester removes the downloader afterwards. A Longhorn v1 image is still
  downloaded straight away, gzip-compressed.
- **Verified for real** on harvlab2 (Harvester 1.9.0, Harvester's
  experimental LVM add-on, a spare virtual disk): a disk given to LVM from
  the host window (volume group active), an LVM storage class created by the
  form, an image imported on it as a CDI image with its LVM volume, and
  downloaded as qcow2.

On the command line: `harvester-resources image prepare-download|download`.

## 4. Cluster API: downstream RKE2 clusters (console + CLI)

Create and operate Kubernetes clusters whose nodes are Harvester VMs,
through Cluster API and the Cluster API Provider Harvester (CAPHV). The
console runs `harvester-capi` for every step, which the CLI can run too.

**Management cluster (2.0.0).** The Cluster API and Terraform pages say in
their header which cluster they work from (**Management cluster**): the last
Harvester host visited, unless you pick another one in the menu next to it.
That choice is kept per browser and does not change the host you have open.

**External Secrets tab (2.10.0).** Next to the other tabs: External Secrets
Operator on the child clusters (set up, team namespaces, state of the
`ExternalSecret` objects, values written with your own OpenBao token,
removal that keeps the Secrets). Also an option of the creation window and
of the clusters of a deployment plan (`external_secrets`). See
[secrets.md](secrets.md#external-secrets-operator-in-child-clusters-2100).

**Four tabs (2.2.0).** In the header, in this order: **Clusters** (default:
the clusters created by Cluster API, with **Create a cluster**, details,
kubeconfig, scale and delete), **Services** (Helm charts through CAAPH),
**History** (the Cluster API actions of Activity: clusters created, scaled or
deleted, services deployed or removed, stack installed or removed, bundles
built; running and past, each with a link to its log, read again every five
seconds while one runs and only while the tab is shown) and **Installation**
(the stack, its providers and the bundles; it was the first tab before
2.2.0). Addresses `#automation/capi/<tab>`; `#automation/capi` opens
Clusters. **Check before acting:** when the Cluster API stack is not
installed on the management cluster, Clusters says so, with what is
missing and a link to Installation (nothing is said when the cluster cannot
be read).

**Six tabs (2.6.0).** **Registries** and **Artefacts** come after Services:
Clusters, Services, Registries, Artefacts, History, Installation
(`#automation/capi/registries`, `#automation/capi/artefacts`). See
"Artefact packages and registries (2.6.0)" below.

### Installing the stack (1.48.0)

- **Harvester v1.9 and later** embed Rancher Turtles, which already runs the
  Cluster API core. The console declares the RKE2 bootstrap, RKE2 control
  plane and Harvester providers to Turtles (`CAPIProvider` objects) from the
  airgap bundle, without Internet access, and loads their images on the
  nodes over SSH. The Installation tab lists each provider with its version
  and state.
- **Compatibility fixes for CAPHV v0.10.1 on Harvester v1.9** are applied by
  the install and shown on the same tab: a `kube-system/ingress-expose`
  Service carrying the VIP (Harvester v1.9 removed it and CAPHV still reads
  it), a patch that keeps the Cluster API core reading the HarvesterMachine
  status the way CAPHV writes it, and generated templates moved to
  `v1beta1`. They go away once CAPHV ships the fixes. Harvester deletes the
  `ingress-expose` stand-in each time its controller starts under Traefik:
  since 2.11.0 the console recreates it by itself, traced in Activity
  (`capi-shim-auto-repair:<cluster>`), as soon as the CAPHV provider is
  installed (even before the first Cluster API cluster) and no Harvester
  upgrade runs, and removes it once CAPHV v1.10.0 is installed
  (kill-switch `capi.auto_repair_shim: false` in `config.yaml`). Since
  2.11.2 it judges the image of the running CAPHV controller first: it
  recreates the stand-in only for the published v0.10.1, and removes its own
  for a newer running version.
- **Leftovers of an earlier install** next to Turtles (a second Cluster API
  core, webhooks with expired certificates) are detected; an administrator
  can remove them from the Installation tab. Nothing that Turtles owns is
  touched, and the removal refuses while clusters other than the local one
  exist.
- **Older Harvester releases** keep the previous install: cert-manager,
  Cluster API core and providers, all from the bundle.
- **Uninstall on a Turtles stack (2.7.0)**: the Uninstall button of the
  Installation tab (admin) opens a window listing what goes, what stays and
  the refusals, and asks for the typed cluster name. It removes only the
  `CAPIProvider` objects the console declared (label
  `harvester-ops.io/managed`), in the order CAAPH, CAPHV, RKE2 control
  plane, RKE2 bootstrap, waits for their deployments to go, then removes
  the ConfigMaps of the bundle and the compatibility Service. Never
  `core/cluster-api` nor Turtles; the CRDs and the provider namespaces
  stay. Refused while a Cluster (other than `fleet-local/local`), a
  `HelmChartProxy` (when CAAPH goes), a `HarvesterCluster` left without
  its Cluster (when CAPHV goes: nothing would release its finalizer) or a
  plan run exists (`capi-clusters-present`, `caaph-services-present`,
  `capi-harvesterclusters-present`, `capi-plan-running`). Images on the
  nodes: optional, unticked. Since 2.7.1, `--remove-images` takes only the
  images the console loaded itself for the removed providers: Install with
  the images pushed to the nodes records them on each `CAPIProvider`
  (annotation `harvester-ops.io/loaded-images`). A stack laid without
  pushing images, or before 2.7.1, has none recorded, and nothing is
  removed (run Install again to record them). Before anything is removed,
  the pods and the pod templates (Deployment, StatefulSet, DaemonSet,
  CronJob) of the whole cluster are read: if any of them, other than the
  provider's own, uses one of these images, the uninstall is refused with
  the list (`capi-images-in-use`), and the window greys the option. Not
  verified for real. Since 2.7.1 the uninstall holds the cluster lock from
  start to end: no plan run, undo, cluster creation or deletion, or
  Install starts on this cluster meanwhile (`capi-uninstall-running`), and
  the uninstall does not start while one of them runs. Install lays the
  stack again. CLI: `harvester-capi uninstall [--dry-run]
  [--remove-images]`. The legacy uninstall stays for a stack made before
  Harvester 1.9.
- **Leftover HarvesterCluster (2.7.0)**: a `HarvesterCluster` left by an
  older `Cluster` blocks the creation of a cluster of the same name
  (`harvester-cluster-leftover`); Delete (or `harvester-capi delete`)
  removes it and names a finalizer that holds it, never removing one. A
  plain orphan without owner is only a warning (the next creation adopts
  it).

### Creating a cluster (1.48.0, window with menus in 1.53.0)

The **Create a cluster** button of the Clusters tab opens a window that
can be minimised to the window bar, to check a setting elsewhere, and
reopened as it was. It is organised in menus, like the creation of a VM,
and filled from the cluster itself:

- **Essentials**, the opening menu, enough to create: the name, the
  Kubernetes version (versions created for real with the bundle are marked
  "tested"), 1, 3 or 5 control plane nodes, the number of workers, a small /
  medium / large preset, the image (ISOs and images still downloading are
  left out, SUSE images first, the last one used is remembered), the key
  pair, the VM network with its VLAN and the IP pool with its ranges and
  free addresses.
- **Nodes**: custom CPU, memory and disk, the SSH user suggested from the
  image's system.
- **Network**: the gateway and mask taken from the pool (and marked as
  such until changed), the DNS server (remembered), extra IP pools and
  networks.
- **Storage**: a data disk and its storage class.
- **Kubernetes**: namespaces of the cluster objects and of the VMs, the
  CNI, pod and service CIDRs.
- **Integrations**: import into Rancher, Fleet add-ons with MTU,
  encapsulation and BGP.
- **Pre-check**: the details of the pre-check; each menu shows the number
  of findings that concern it, and the action bar sums them up whatever the
  open menu.

Every control explains itself on hover. A **pre-check** runs as you type
and lists, in the interface language, what blocks (not enough free
addresses, overlapping CIDRs, image missing or not ready, a namespace that
already holds a cluster, stack not installed...) and what deserves a look
(one or an even number of control plane nodes, memory or CPU running short,
a version never created with the bundle, an endpoint address that comes
from DHCP). Create stays disabled while something blocks. **Preview** shows
the manifests with the identity secret masked.

Creation is an action: the page and the dock follow it (infrastructure,
control plane a/b, workers c/d), and it ends with a kubeconfig download.
Cancelling it removes what it created.

### Operating clusters

- List, details (spec, conditions, machines), scale the workers, download
  the kubeconfig, delete.
- **Deletion leaves nothing behind (1.48.0)**: the VMs go first, then the
  objects the console generated next to the cluster (ClusterClass,
  templates, add-ons, and the identity secret, which holds a kubeconfig of
  the Harvester cluster) once no other cluster in the namespace uses them,
  then the namespace if the console created it.
- **Deletion of a cluster with a restricted identity (2.5.0)**: the
  `Cluster` goes first and the console waits until it is gone (CAPHV needs
  its identity to remove VMs, volumes, load balancer and pool). Then each
  identity object is read and deleted by its name, without any list across
  namespaces, and an object of the same name that belongs to another
  cluster is left alone. If one cannot be read or deleted, the deletion
  ends in error, keeps the namespace and the identity account, and a new
  deletion resumes there. The load balancer object of a DHCP endpoint is a
  known Harvester limit (harvester/harvester#11767).
- Kubernetes version upgrades are not implemented.
- Volumes that the new cluster's workloads claim are Harvester volumes
  (PVCs named `pvc-<id>` in the VM namespace). Deleting their claims in the
  cluster releases them; a cluster deleted with claims still bound leaves
  them behind.
- **SLES images need a registration or a local repository**: cloud-init
  installs `iptables` and `qemu-guest-agent` on each node, and without them
  pods that publish a host port (ingress-nginx) do not start. The
  pre-check says so. The openSUSE Leap 15.6 cloud image works as is.

### Restricted CAPHV identity (2.5.0)

Each new cluster, created from the window or by a deployment plan, gets
its own CAPHV identity instead of the console kubeconfig (which is
`system:masters`). The rights are those CAPHV v0.10.1 uses, read call by
call in its source at the tag (commit `734c983`), each with its source line
in `bin/lib/capi_identity.py`:

| Scope | Resource | Verbs |
|---|---|---|
| VM namespace | virtualmachines | get, create, delete |
| VM namespace | virtualmachineinstances | get |
| VM namespace | secrets, services | get, create, update, delete |
| VM namespace | serviceaccounts (`<name>` only) | get |
| VM namespace | persistentvolumeclaims | list, delete |
| VM namespace | loadbalancers | get, create, delete |
| image namespace | virtualmachineimages | list |
| image namespace | virtualmachineimages (the cluster image only, 2.10.1) | get: not a CAPHV call, the VM webhook of Harvester v1.9.1 requires it (`validator.go`, volume claim templates); a cluster made by 2.10.0 needs it added on 1.9.1, see Troubleshooting |
| key namespace | keypairs (the key only) | get |
| harvester-system | deployments (`harvester`) | get |
| kube-system | services (`ingress-expose`) | get |
| cluster | namespaces (its VM namespace) | get |
| cluster | ippools (the pools of the request) | get, update |
| cluster | ippools (`<ns>-<name>-ippool`) | delete |
| cluster | nodes | list |
| cluster | clusterrolebindings (`<name>`) | get |

- The VMs go to a namespace of their own, `<namespace>-vms`, created and
  deleted with the identity; a request that sets another VM namespace is
  refused, and so is a VM namespace that already exists and belongs to
  something else (`vm-namespace-taken`), or a namespace whose `-vms` name
  would pass 63 characters (`vm-namespace-too-long`). The VM namespace is
  deleted with all its content when the cluster is deleted: do not put
  anything else in it. Not the cluster namespace: there
  CAPHV would name the cloud provider token `<cluster>-token`, the name of
  the RKE2 bootstrap token, read the wrong secret, and the cluster would
  never be ready. Nothing is granted in the cluster namespace, which holds
  the secrets of the cluster (bootstrap token, kubeconfig).
- The cloud provider account `<name>` and its binding to
  `harvesterhci.io:cloudprovider` are created by the console beforehand, so
  the identity never needs `bind`. The token is a service account token
  Secret, deleted with the cluster. Since the identity may create secrets
  in the VM namespace, where that account lives, it can obtain a token of
  the account, and so the rights of `harvesterhci.io:cloudprovider`: CAPHV
  does exactly that to give the cloud provider its kubeconfig.
- The console creates these objects with the identity of the person who
  launches the creation. The pre-check of the window and of a plan asks the
  server, in one batch of `SelfSubjectAccessReview`, whether this person may
  create, update, read and delete each object and holds each right it
  grants (`rights-missing`, `rights-unchecked`).
- A CAPHV version whose source was not read has no rules: the restricted
  identity is refused (`identity-rules-unknown`), never guessed. Cluster
  names that would collide with the identity objects (`caphv-identity...`,
  `harvester-ops-caphv-...`), and a namespace ending in `-vms`, are refused
  (`identity-name-reserved`).
- Clusters created before 2.5.0 keep the console identity; the details say
  "Identity: console (all rights)".
- The Harvester address given to the identity is read from
  `kube-system/rke2-traefik` (fresh 1.9 install) or from
  `kube-system/ingress-expose` (cluster upgraded from 1.8).

### Services on the created clusters (1.52.0)

The Services tab deploys Helm charts on the clusters created by Cluster
API, through the Cluster API add-on provider for Helm (CAAPH v0.6.4):

- **The provider** is in the airgap bundle and installed from the
  Installation tab with the others. It is optional: without it clusters can
  still be created, and the Services tab says what is missing.
- **A catalog ready to use**: a DNS server (CoreDNS with upstream resolvers
  and local records, reachable on a load balancer address), a test
  application (podinfo, a page that tells which cluster serves it), and any
  Helm chart (repository, chart, version, values).
- **A form** fills in the settings, proposes the tested chart version and
  shows the values the chart will receive. The pre-check runs as you type:
  provider missing, cluster unknown, invalid name, namespace, repository or
  YAML, a version left floating, a service that exists and will be updated.
- **Deploying** declares a `HelmChartProxy` next to the cluster and labels
  the `Cluster` so that the service selects it; CAAPH installs the chart,
  and the action follows the release (one `HelmReleaseProxy` per cluster)
  until it is ready. **Removing** a service deletes it: CAAPH uninstalls the
  release from each cluster, and the label goes away.
- **The service address** is given to the load balancer of the created
  cluster by the DHCP of the VM network, or taken from a Harvester IP pool.
  It is announced by **kube-vip**, which CAPHV does not install: the
  console adds it to every cluster it creates (from the Harvester cloud
  provider chart, on the control plane nodes), and to an older cluster
  with its first service; the pre-check says so.
- **From a registry (2.6.0)**: a chart published from an artefact package
  in a registry attached to the cluster, pulled by CAAPH with the read
  account and the CA of the registry (next section). Otherwise charts and
  their images come from the Internet. DHCP and NTP servers are not in the
  catalog.

### Artefact packages and registries (2.6.0)

Deliver images and charts to child clusters that cannot reach the
Internet. Full reference: **[artefacts.md](artefacts.md)**.

- **Signed artefact packages.** `harvester-artefacts pack` builds a
  `<name>-<version>.tar.gz` on a connected machine, with the Python
  standard library only: charts (OCI or Helm repository), images in OCI
  layout (one platform, shared layers once, `as` to rename), manifests,
  and `SHA256SUMS` first. `sign` signs it with `ssh-keygen -Y` (namespace
  `harvester-artefacts`); `verify` and `inspect` read it without
  extracting.
- **Artefacts tab.** **Import** sends the archive and its `.sig`, shows the
  trust state, then imports. Permissive by default: an unsigned package,
  or one signed by an unknown key, is accepted after an explicit
  acknowledgement, written to the journal with the name of the person and
  kept in `trust.json`; a wrong signature or checksum is always refused.
  Each package shows a badge (Signed, Unknown key, Unsigned), its items,
  images and the registries it was published in.
- **Settings > Artefacts** (administrators): **Strict mode** (only
  packages signed by a trusted key; locked on by `artefacts: {strict:
  true}` in `config.yaml`, which locks the mode, not the keys) and the
  **Trusted keys** (lines of an OpenSSH `allowed_signers` file).
- **Registries tab.** The registries declared in the console, without any
  secret: **Declare a client registry** (address, CA, usage images and/or
  charts, the origin registries it mirrors), **Attach** to a Harvester
  cluster (write and read accounts posed as Secrets in
  `harvester-ops-registry`, never shown again), **Check** (probed from the
  console with each account), and **Bootstrap registry**: CNCF
  Distribution 3.1 (SUSE image, shipped in the release) posed on the
  Harvester cluster, Longhorn volume, address served by kube-vip, TLS
  always, read-only instance on 443 and write instance on 5443 in the same
  pod. Its details show the address, volume use, packages published and
  what uses it. Since 2.6.1, Check can also probe the registry from a VM
  network (a short-lived pod that takes an address there, then tests TCP
  and TLS), the child cluster and plan checks do it from the network of
  the cluster, and Settings > Registries reserves the write port 5443 to
  the networks of the console (a second LoadBalancer Service with source
  ranges at the same address).
- **Publish** on a package copies its images and charts layer by layer into
  a registry (`<registry>/<origin host>/<path>:<tag>`,
  `<registry>/charts/<chart>:<version>`): checks before any write, a tag of
  another content refused (`publish-tag-differs`), layers already there
  skipped, resumable.
- **Child clusters** get an ordered list of registries at creation (the
  **Registries** menu of the creation window, cluster templates, plans):
  RKE2 mirrors with a rewrite, the read account and CA of each registry.
  The fallback to the Internet is never cut by default; **No fallback to
  Internet** cuts it, and is refused while the RKE2 system images would be
  cut.
- **Services** can install a chart **From a registry** (above).
- **Registry phase** in the deployment plans, between Terraform and Cluster
  API: see section 6.
- **Artefacts on child clusters (2.7.0)**: **Apply** a chart, manifest or
  policy item from the Artefacts tab; Services lists charts, manifests and
  policies (column Kind, binding state, Remove); the console removes the
  objects of a manifest itself (Cluster API never does), only those that
  still carry its labels; a base of policies (quotas, limits, deny by
  default network policies with DNS, namespace and ingress opened),
  roles by group, automation accounts and **Issue a token** (600 to
  86 400 s, shown once, never stored). Operator plus the right to read the
  admin kubeconfig Secret of the child cluster. CLI: `harvester-capi
  manifest-check | manifest-deploy | manifest-remove | manifest-verify |
  manifests | policy-render | token`.
- Command line: `harvester-artefacts pack | sign | verify | inspect |
  import | list | remove | publish`, `harvester-registry declare | attach |
  check | list | show | forget | deploy | status | delete`.
- **Not yet**: a Harbor registry posed by the console, Argo CD, the
  Kubernetes upgrade of child clusters, garbage collection of a bootstrap
  registry.

### Child cluster access, GitOps, renewal, offline (2.8.0)

Full references: **[gitops.md](gitops.md)**, the Cluster API part of
**[operating-procedure.md](operating-procedure.md)** (section 18) and
**[artefacts.md](artefacts.md)**.

- **Import into the external Rancher of the session.** Access window of a
  child cluster (or `rancher_external: true` at creation): the generic
  import of Rancher, written with the token of your session; refused for
  a local account (`rancher-session-needed`) and together with the
  embedded Turtles import (`rancher-import-conflict`). The agent image is
  probed in the registries of the cluster first. The Members tab manages
  the members of the imported child. Removing the import removes only
  leftovers that carry a mark of Rancher (`kept-not-rancher` otherwise),
  and the Bundle `fleet-agent-<name>` Rancher leaves in `fleet-default`
  (2.8.2). Deleting an imported child removes it from Rancher without reading the
  child; `delete --forget-rancher` (admin) when that Rancher is gone.
- **OIDC of the child API.** Option `oidc` (issuer `https`, audience,
  claims, prefixes never empty nor `system:`, CA, `admin_group` bound to
  `cluster-admin` by `hops-oidc-admins`), written as an
  `AuthenticationConfiguration` (v1 on Kubernetes 1.34). **Download the
  OIDC kubeconfig**: kubelogin exec plugin, no credential. Rancher and
  OIDC together: warning `oidc-with-rancher`.
- **GitOps tab.** Flux (chart `flux2` from a package, service `flux` with
  imposed lockdown values) or Fleet (imported clusters, administrators
  only); sources `oci`, `git`, `chart`; objects in `hops-gitops`, aimed
  at a team namespace; Git credentials entered at launch, never stored.
- **Renew the machines.** `registries`, `oidc`, `ca`: only the templates
  that change are copied to `-r<N>`, only their machines are replaced; a
  mark on the Cluster, **Finish** (operator) and **Abandon** (admin); the
  renewal holds the lock of the Harvester cluster.
- **Without Internet.** Option `offline: true`: RKE2 fetched from the
  registry by digest (package kind `rke2`, `harvester-artefacts pack
  --rke2`), checked before `/opt/install.sh` is placed.
- **Registries finished.** Read password stored once (label on
  `<c>-registries`), CA key kept for bootstrap registries posed from
  2.8.0, **Renew the certificate** (same CA, or `--new-ca` in three steps
  for older registries), **Harvester nodes** (merge into
  `containerd-registry` and `additional-ca`; refused while another
  registry keeps a password in Harvester).
- **Roles.** Read: viewer. Import, remove the import, Flux entries,
  renew: operator **and** the right to administer the child cluster
  **and**, for Rancher, a Rancher session. Fleet entries, `privileges:
  cluster`, renew-cert, harvester-nodes, `renew --abandon`, `delete
  --forget-rancher`: admin.

### Bundles and CLI

- Timestamped airgap bundles with an active marker, inspect, upload,
  download, and a Harvester version compatibility check.
- `harvester-capi status | install | cleanup-legacy | inventory | check |
  render | create | delete | state | services | service-check |
  service-deploy | service-remove`, 2.7.0 `uninstall`, `manifest-check |
  manifest-deploy | manifest-remove | manifest-verify | manifests |
  policy-render | token`, 2.8.0 `rancher-import | rancher-unimport |
  rancher-status | oidc-kubeconfig | gitops-check | gitops-deploy |
  gitops-remove | gitops-status | renew`, each with `--cluster` or
  `--kubeconfig`; `create` and `service-deploy` exit 2 when the pre-check
  blocks. 2.5.0: `create --identity restricted|console` (restricted by
  default), `create --origin`, `check --many` (a JSON list of requests,
  checked together), `state --name ns/name`. The manifests are rendered by
  `caphv-generate`, shipped with the console (taken from CAPHV at a fixed
  commit, see `bin/caphv-generate.PROVENANCE`).

## 5. Terraform — infrastructure as code (console)

Drive the Terraform provider for Harvester from saved declarations.

- **Four tabs (2.2.0)** in the header, in this order: **Declarations**
  (default), **Resources** (was "Cluster resources"), **History** (the
  Terraform plans, applies and destroys of Activity, on every management
  cluster, each with a link to its log; read again every five seconds while
  one runs and only while the tab is shown) and **Installation** (OpenTofu,
  the embedded Harvester provider and its updates, the airgap bundle; the
  "ready" line moved here). Addresses `#automation/terraform/<tab>`;
  `#automation/terraform` opens Declarations. **Check before acting:** when
  the Harvester provider that declarations need, or the OpenTofu (or
  Terraform) command, is missing, Declarations says so with a link to
  Installation.
- **Targets: a Harvester cluster or a KVM host (2.3.0)**. One list of
  declarations for every target: each declaration chooses, at creation, a
  Harvester cluster (provider `harvester/harvester`) or a KVM host declared
  in the console (provider `dmacvicar/libvirt`, embedded). A family filter
  (all targets, Harvester clusters, KVM hosts) sits above the list; each
  card and the declaration header name the target. A KVM declaration offers
  libvirt resources (VM, volume, network) and the template "RKE2 on libvirt
  VMs", described in section 10; free code stays on Harvester targets. Plan, read, apply, destroy and history work
  the same way.
- **Private workspaces (2.3.0)**: a state can hold secrets, so every
  workspace directory is 0700 and its files (states, backups, plans, code)
  0600, whatever the umask; workspaces made before are repaired once when the
  console starts (logged).
- **Offline providers (2.3.0)**: every provider of a workspace comes from a
  local mirror laid out under both registry names (`registry.opentofu.org`
  and `registry.terraform.io`); since 2.3.1 the mirror is the only source
  (no direct downloads). Before, OpenTofu resolved `harvester/harvester` to
  `registry.opentofu.org` and fetched it from the Internet.
- **What a declaration may hold (2.3.1)**: OpenTofu runs code on the
  machine that launches it, so the console reads every declaration before
  each plan, apply or destroy, and refuses, naming the construct and its
  line:
  - `provisioner` blocks of any type (`local-exec`, `remote-exec`, `file`)
    and `connection` blocks, at any depth, `dynamic "provisioner"` included;
  - any resource or data source type outside the embedded providers:
    `null_resource`, `terraform_data`, `data "external"`,
    `terraform_remote_state`, `local_file`... and `harvester_bootstrap`
    (it writes a kubeconfig on the console host);
  - the `file_path` attribute of `harvester_image` (it uploads a file of the
    console host);
  - `module`, `terraform` (backend, cloud, required providers) and
    `provider` blocks: the console writes the providers itself, from the
    embedded mirror only;
  - functions that read files or evaluate templates (`file`, `fileexists`,
    `fileset`, `filebase64`, `filemd5`..., `templatefile`,
    `templatestring`, `pathexpand`), whatever the path, `core::` form
    included, and provider functions (`provider::...`);
  - code the console cannot read safely (a JSON body, an unterminated
    string or heredoc).
  Allowed: `resource`, `data`, `locals`, `variable` and `output` blocks with
  the resource and data source types of the embedded providers. The check
  sees through comments, string escapes (`"null\u005fresource"`), template
  sequences (`${...}`, `%{...}`, nested), heredocs and unquoted labels. The
  workspace itself is checked again right before every OpenTofu command,
  whatever wrote its files; a `.tf.json`, `.tofu` or `.tfvars` file there
  refuses the run.
- **Free code is for admins (2.3.1)**: a declaration that holds Terraform
  code written by hand can only be created, edited, planned, applied or
  destroyed by an admin (403 for an operator; the buttons say so).
  Declarations made with the forms stay at operator level. A form value can
  no longer become code: template sequences are neutralised and a heredoc
  delimiter is chosen absent from the value.
- **Blocked declarations (2.3.1)**: a saved declaration that breaks these
  rules is not deleted. The console logs it at startup, its card shows
  **Blocked** and the declaration lists each refused construct; plan, apply
  and destroy are refused until an admin fixes or removes the code.
- **Minimal environment (2.3.1)**: OpenTofu no longer inherits the
  console environment. It gets the language, path, proxy and certificate
  authority variables only, with `HOME` and `TMPDIR` inside the 0700
  workspace and the per-workspace CLI configuration: providers come from
  the workspace mirror and from nowhere else (no direct download, no plugin
  cache). Since 2.10.2 the providers' sockets go to a short private
  directory created for each command (`/tmp/hops-tf-*`, 0700, removed at the
  end, `PLUGIN_UNIX_SOCKET_DIR`): a long workspace path no longer breaks the
  provider handshake ("Failed to read any lines from plugin's stdout").
- **Networks, storage classes and IP pools (2.4.0)**: three more forms,
  with the fields of the embedded provider 1.9.0. **VM network**
  (`harvester_network`): cluster network, VLAN id from 0 to 4094, route
  mode, CIDR, gateway or DHCP server (the provider's exclusions are checked
  before the plan), labels with Kubernetes label keys. **Storage class**
  (`harvester_storageclass`): parameters as key-value pairs (`migratable`
  offered), reclaim policy, binding mode, volume expansion, default class
  (Harvester refuses a second one, the plan shows it), allowed topologies.
  **IP pool** (`harvester_ippool`): one or more ranges, each address
  checked, start before end, start, end and gateway inside the subnet, a
  subnet written without host bits, an optional selector (network,
  priority, scope). Cluster networks and VLAN configurations stay in free
  code: they touch the physical cards.
- **Admin-only kinds (2.4.0)**: VM networks, storage classes and IP pools
  change the cluster for everyone, so a declaration that holds one is
  created, edited, planned, applied and destroyed by an admin, as elsewhere
  in the console (403 `admin-kind` for an operator; the buttons say why).
  The same rule covers the deployment plans that create them.
- **Declarations made by a plan (2.4.0)**: a deployment plan instantiates
  its templates as ordinary declarations named `<plan>-<template>`, with an
  origin (plan, template, their revisions and who wrote the template). They
  stay editable here. The structure check above runs inside the launch
  itself, so a plan chain goes through it too, destroy included. See
  [bare-metal.md](bare-metal.md#deployment-plans-terraform-content-after-installation-240).
- **Declarations**: named groups of resources (VMs, VM images, SSH keys,
  Terraform code written by hand) applied together, each with its own
  Terraform state (1.54.0). They are kept by the console (shared between
  operators, backed up with it); those a browser still held are imported at
  the first visit.
- **One view (1.55.0)**: the list of declarations on the left, each with its
  state (never applied, up to date, N to apply, changed, error); the chosen
  declaration on the right, renamed in place (the name is unique in the
  cluster, nothing deployed moves) and described. Three tabs:
  - **Resources**: one card per resource with its summary, its Terraform
    address and its state (to create, deployed, N settings to change, to
    replace, removed and destroyed at the next apply, incomplete);
  - **Code**: the Terraform code the declaration produces, file by file,
    and an export as `.tf`;
  - **History**: its plans, applies and destructions, who ran them and
    what changed.
- **Forms in the view**: a resource opens section by section (General,
  Disks, Networks, First boot for a VM) with readable labels in the five
  languages, the Terraform name in small print and a tooltip on every
  field, and a check as you type. Saving does not touch the cluster.
- **A plan read before applying**: "Preview the plan" computes, on this
  declaration only, what would be created, changed (setting by setting,
  before and after), replaced (and why) or destroyed, sensitive values
  masked. "Apply this plan" applies exactly that plan; if the declaration
  changed since, the console refuses and asks for a new plan. The last
  plan stays available from the "Apply" button.
- A resource removed from a declaration is destroyed by its next apply
  (the plan says so); a resource destroyed on its own from the Resources
  tab leaves its declaration. Destroying a declaration asks for
  its name to be typed; a declaration with deployed resources cannot be
  deleted. Two operators editing the same declaration do not overwrite
  each other: the later one is told and sees the current version.
- A destroyed VM takes its disks with it unless "delete with the VM" is
  unchecked on the disk (1.52.1).
- **Resources**: everything Terraform manages on the cluster,
  declaration by declaration; a resource of the shared workspace (applied
  before 1.54) can be adopted into a declaration, which takes it over at
  its next plan without recreating it.
- **Provider updates from the console**: install a different build of
  `terraform-provider-harvester` without shell access to the host. Give a
  version (the official release is downloaded and checked against the
  published `SHA256SUMS`), a URL to an internal mirror, or upload the
  archive from a machine that has no outbound network at all. The
  Installation tab names the active binary, its version and where it came
  from, and one click reverts to the provider shipped in the package.
  Every workspace is re-initialised on its next apply; Terraform state is
  never touched. The same install runs from the CLI:
  `bin/harvester-provider-install.py 1.7.3 --dest <dir>`.
  Since 2.9.0 a version is only installed once its checksum is checked.
  Offline, or when GitHub cannot be reached, an update by version number
  fails instead of installing an unchecked build: upload the archive, or
  give `--sha256`. A mirror set with `HARVESTER_PROVIDER_BASE_URL` must use
  `https://` or `file://`; its own `SHA256SUMS` only shows the download
  matches the mirror, so the provider is recorded as not verified
  (`verified: false`, `reference: mirror`) unless `--sha256` is given. The
  provider embedded in the package is checked against the checksum pinned
  in `scripts/embedded-providers.env`.

## 6. Bare-metal (console)

Turn a blank server into a running Harvester node without touching it.
Full walkthrough in **[bare-metal.md](bare-metal.md)**.

- **Four tabs (2.1.0)**: **Machines** (default: the machines of the last
  discovery with their gestures, the discovery in its own window, the join
  banner and a "no ISO of version X" check before acting), **Profiles**,
  **Images** (the ISO store) and **History** (the bare-metal actions of
  Activity, with their logs). Addresses `#automation/pxe/<tab>`;
  `#automation/pxe` opens Machines. The console remembers the last
  discovery (read cache in the state directory, never the credentials):
  the list survives a reload, with its date and a **Re-read** button.

- **Deployment plans (2.4.0)**: a fifth tab, **Plans**, holds named plans
  (readiness, then Terraform templates; Cluster API, clusters, registry and
  artefacts shown as "coming in 2.5+") and declaration templates with
  `{{variables}}`. A plan is applied to an existing cluster from its host
  page (operator), or chained after an install or a batch (admin), as one
  tracked `deploy:<cluster>` action with stop, resume, dry run and no
  destruction. Command line: `bin/harvester-plans.py`.

- **Cluster API and child clusters in plans (2.5.0)**: the **capi** phase
  declares the Cluster API stack from the active bundle (Harvester 1.9 or
  later), the **clusters** phase creates up to 16 child RKE2 clusters one
  after another from named **cluster templates**, each with its own
  restricted CAPHV identity (section 4). Capacity, pool addresses and the
  rights of the person are checked for all the clusters together before
  anything starts. Child actions are nested under the `deploy:` action in
  Activity and in the dock.

- **Registry phase in plans (2.6.0)**: between Terraform and Cluster API,
  the **registry** phase poses a bootstrap registry on the Harvester
  cluster (admin) or checks a client registry, then publishes the chosen
  artefact packages; child clusters of the plan name these registries. A
  registry posed by a plan is adopted by its next runs, never deleted by
  the chain. Details in [bare-metal.md](bare-metal.md) and
  [artefacts.md](artefacts.md).

- **Artefacts phase in plans (2.7.0)**: the last phase applies package
  items to the child clusters of the plan or to existing ones: a base of
  policies (unticked by default), roles by group and automation accounts,
  then manifests and policies, then charts. The items of a cluster that
  failed are skipped, the others go on. Details in
  [bare-metal.md](bare-metal.md).

- **Undo a deployment (2.7.0)**: History > Undo (admin) removes, in
  reverse order, what a run and its resumes created: artefacts, child
  clusters, the bootstrap registry the plan laid (unticked by default, data
  kept unless its name is typed), the Terraform content; never Harvester
  nor the Cluster API stack. Destruction plan before, typed cluster name,
  tracked and resumable action `deploy-undo:<cluster>`. Only what still
  carries the run mark of the chain is removed; an object recreated since
  is left and named. A cluster or registry that could not be removed keeps
  the Terraform content. CLI: `harvester-plans undo`.

- **GitOps phase in plans (2.8.0)**: the last phase poses GitOps entries
  (16 entries, 64 items) on the child clusters; Git secrets entered at
  launch, never stored, asked again on resume. Cluster templates take the
  access options `rancher_external`, `oidc`, `offline`,
  `offline_artifacts`. Undo removes GitOps entries and imports too
  (order gitops, artefacts, rancher-import, clusters, registry,
  terraform). A plan chained to a Harvester install refuses an external
  Rancher import and Fleet (`rancher-session-in-chain`). Details in
  [bare-metal.md](bare-metal.md).

- **A machine that already carries a system is guarded (2.2.0)**: the
  install window lists what the BMC shows (UEFI boot entries of a loader
  on a disk partition, the head of the boot order, logical drives) and,
  when a system seems present, installing requires typing the machine name
  (serial number, or BMC address); the console checks again on its own
  Redfish read and refuses otherwise. "Unknown" is said plainly when the
  BMC tells nothing. **Profile batches too (2.2.1)**: the batch window
  checks every machine and needs the name of each one where a system seems
  present; the console reads every BMC again and refuses the whole batch
  (`409`, machine list) otherwise. Details in [bare-metal.md](bare-metal.md).

- **BMC / Redfish discovery** — point at one or many BMC endpoints and
  read back node profiles: model, serial, BIOS, memory, NICs with their
  MACs, power state, bootable disks, and whether the machine can be
  installed at all. Works on iLO 4/5, iDRAC 9 and standard Redfish; the
  system and manager paths are resolved per vendor rather than assumed.
- **Power actions** over Redfish, with the same dynamic path resolution.
- **Installation image store** — download a Harvester ISO server-side, as
  a stream, tracked with a percentage. The 7.6 GB image never passes
  through the browser and is not shipped in the tarball. Admin role;
  internal addresses are refused at every redirect unless allowed by
  `iso_fetch.allow_private` (see the bare-metal guide).
- **Unattended installation** — pick an ISO, fill in the node (hostname,
  install disk, management NIC, addressing, VIP, DNS, NTP, token, OS
  password; the browser's password manager never fills these fields), and the console remasters the ISO for zero-touch install,
  publishes it behind a one-off token, mounts it as virtual media, sets a
  one-shot `Cd` boot and powers the machine on. Tracked step by step in
  the dock, from preflight to the Harvester API answering on the VIP.
- **The complete installer configuration (1.77.0).** Beyond the basic
  fields, the window sets:
  - a management interface bonded over several NICs (discovered cards
    ticked by MAC, or names), the bond mode, miimon, and for 802.3ad the
    LACP rate; the transmit hash policy in 802.3ad, balance-xor,
    balance-tlb and balance-alb; an optional VLAN;
  - a data disk and "wipe all disks";
  - node labels (one `key=value` per line) and kernel modules;
  - an **advanced YAML** section for everything else the installer
    accepts: `os.write_files` (NetworkManager connections of the other
    networks, systemd drop-ins, sshd settings), `os.persistent_state_paths`,
    `os.sysctls`, `os.environment`, `system_settings`, and so on.

  **Import a configuration** reads an existing installer file: the fields
  the form knows fill it, the rest goes to the advanced YAML, the file's
  token and password stay on the server (the fields say "taken from the
  file"), and its `iso_url` is replaced by the image the console serves
  to the BMC. **Preview** shows the exact YAML the installer will get,
  secrets masked. Every key is checked against the installer's schema
  (Harvester v1.9) before anything is powered on, and refused with its
  path when it is unknown, badly typed, set twice (by the form and the
  advanced YAML), or owned by the console (`install.iso_url`,
  `install.automatic`, `install.mode`, `server_url`, `token`, `os.password`). A
  `system_settings.ntp-servers` is refused while the NTP field is set:
  the installer would replace it with the field without a word (seen on
  a real install).

  Checked for real on a nested node of Harvester v1.9.0 installed with a
  configuration shaped like an operator's: management bond of two NICs
  (active-backup), storage bond in MTU 9000 with a VLAN and a static route
  written by `write_files`, data disk taken as Longhorn's default disk,
  node labels, modules, a persistent path, a sysctl, all still in place
  after a reboot. Not checked for real: LACP (802.3ad, no switch on the
  bench negotiates it) and a tagged management VLAN.
- **Disks, chosen and checked (1.78.0).** A discovery boot reads what
  Linux sees on the machine (disks, stable links, partitions, NICs), even
  when the BMC publishes nothing (iLO 4); the window then shows a table of
  disks with a role each (system, data, pool, wipe, ignore), writes stable
  paths, and the server refuses a disk too small, holding data without its
  wipe, or used twice. Several **disk pools** (storage tiers) are created
  right after the install, each with its StorageClass, on any Harvester.
  The new cluster is **declared in the console automatically**, with its
  own SSH key. The installer powers off at the end and the console boots
  the disk itself, so a BMC that ignores one-shot boots no longer loops.
  Checked end to end on a nested node driven through a Redfish emulator
  (five disks on virtio, SATA, SCSI and NVMe); on a physical blade, the
  install path was last checked in 1.19 (iLO 4).
- **Preflight against stale inventory** — a powered-off BMC replays the
  inventory of its *last POST*, which can be months old. The install
  powers the machine on and reads the real hardware before deciding.
- **Extra kernel arguments** for the cases the defaults do not cover:
  skip the hardware preflight, or mirror the whole install onto the BMC
  serial console, which is the only way to watch an unattended install.
- **Credentials are never stored** — BMC username and password stay in
  the page for the session; the cluster token and OS password never
  appear in a response, an action label or a log line.

## 7. Operations support (CLI + console)

- **A cluster that is switched off says so.** A declared cluster whose API
  server does not answer is recognised in about two seconds, and the console
  says which address is unreachable instead of spinning for up to 75 seconds
  and then giving up silently. Responses that arrive after you have switched
  clusters are dropped, so a dead cluster's failure can never be displayed as
  the state of a healthy one.
- **Multi-cluster config** — declare clusters in `config.yaml`; add /
  edit / delete and upload kubeconfig + SSH key from the console;
  connection tests for kubeconfig and SSH.
- **Collaborative notes** — live-synced rich-text notes (Yjs + Tiptap)
  attached per cluster and per node, syncing across browser tabs and
  operators.
- **Support bundles** — collect logs and cluster state into a tarball
  with **anonymisation** (stable placeholders like `<<NODE-1>>`,
  `<<IP-NODE-1>>`); a separate de-anonymisation tool reverses it from the
  mapping for support hand-off.

## 8. Rights and roles

Until 1.30.0 the console authenticated a password and nothing more: any
account that got in could shut down a cluster, delete a VM or destroy a
Terraform workspace.

- **Three roles**, declared in `/etc/harvester-ops/roles.yaml`: `viewer`
  reads, `operator` performs the everyday mutating work (VMs, snapshots,
  Terraform applies), `admin` adds what cuts a service or changes the tool's
  own configuration: cluster power sequencing, node maintenance, cluster
  declarations, bare-metal, the ISO store, the Terraform provider,
  Terraform declarations that hold free code (2.3.1) and those that create
  VM networks, storage classes or IP pools (2.4.0), undoing a deployment
  and uninstalling the Cluster API stack (2.7.0). Applying an artefact to a
  child cluster, its policies and accounts, and issuing a token need
  operator **and** the right to read the admin kubeconfig Secret of that
  child cluster, checked by the server with the identity of the person
  (2.7.0). The same goes for importing a child cluster into Rancher (plus
  a Rancher session), Flux entries and renewals (2.8.0); Fleet entries,
  `privileges: cluster`, renewing a registry certificate, merging a
  registry into the Harvester nodes, abandoning a renewal and
  `delete --forget-rancher` are admin. Deployment plans and
  their templates are written by an admin; an operator applies a plan to an
  existing cluster unless it creates those admin-only objects.
- **Enforced centrally, deny by default.** Any request that changes
  something needs at least `operator`, and an explicit list of paths needs
  `admin`. An endpoint added tomorrow is protected without anyone having to
  remember; a test walks the whole route table to prove none escapes.
- **A refusal says what is missing**, naming the role required and the one
  you have, instead of a bare 403.
- **Roles need identities.** With no htpasswd nobody can be told apart, so
  nothing is restricted and the console says so rather than quietly putting
  everyone, including the operator, in read-only.

- **The cluster's own accounts** (the host's Parameters > Security >
  Cluster accounts, also reached from the account menu): the accounts
  declared on the selected Harvester cluster, whether each is enabled, and
  who holds cluster administration, in one view. Administration can be
  granted or revoked, and accounts enabled or disabled. Orphaned
  administration is surfaced: a subject holding cluster-admin with no
  account behind it means the account was deleted and its delegation was
  not, so recreating one with that id would silently give it back. Creating
  a local account with a password is deliberately not offered: Harvester
  stores it as a derived key whose scheme this console will not guess.

### The identity the cluster sees (1.32.0)

Roles above are enforced by the console. On their own they changed nothing
for the cluster: the shared kubeconfig is `system:admin`, group
`system:masters`, a hardcoded superuser in the apiserver that bypasses RBAC
entirely. Whoever was at the keyboard, the cluster applied no rule of its
own.

Each console account can now be mapped to a cluster identity, and every
kubectl call carries it, so Harvester's RBAC finally applies.

```yaml
# /etc/harvester-ops/roles.yaml
default_role: viewer
identity:
  delegate: true          # off by default: an upgrade changes nothing
  deny_unmapped: true     # an account with no mapping is refused (default)
users:
  alice: operator                     # short form, still valid
  bob:
    role: admin
    cluster_user: user-2fhwx          # the Harvester user id, not the login
    cluster_groups: [harvester-admins]
```

- `cluster_user` is the **id** of the `users.management.cattle.io` object
  (`user-2fhwx`), not the login. Parameters > Security > Cluster accounts
  of the host lists them.
- **Unmapped accounts are refused** while delegation is on, rather than
  falling back to the shared administrator kubeconfig, which is what
  delegation exists to remove. Set `deny_unmapped: false` to allow it.
- **A cluster refusal reads as a refusal**: 403, with the cluster's own
  reason and the identity that was refused, not an opaque server error.
- The role badge in the sidebar says which of the three states applies:
  delegated, not delegated, or delegated with no identity.
- **CLI parity.** The scripts take the same identity from the environment:

```bash
HARVESTER_OPS_AS=user-2fhwx HARVESTER_OPS_AS_GROUPS=harvester-admins \
  ./bin/harvester-shutdown.sh --cluster harv1 --dry-run
```

Check what a cluster actually grants an identity before relying on it:

```bash
kubectl --kubeconfig <kc> auth can-i list virtualmachines.kubevirt.io -A \
  --as user-2fhwx
```

**What this is still not.** The console HOLDS the administrator kubeconfig:
this is a boundary the cluster enforces, not a vault, and a flaw in this
layer would hand back full powers. The identity is declared locally rather
than proven by an identity provider; sourcing it from OIDC is the next step.

### Signing in through Rancher (1.50.0)

When the console is declared in Rancher Manager (2.12 or later, see the
install guide), its sign-in page offers **"Sign in with Rancher"** next to
local accounts. Someone already signed in to Rancher enters without typing
anything; otherwise Rancher shows its own sign-in page, local account or
Keycloak alike.

- **Rights come from Rancher, not copied**: every action on a cluster goes
  through Rancher's proxy (`/k8s/clusters/<id>`) with that person's own
  token, so Rancher applies their user, group and project rights. Verified:
  a Rancher "cluster member" was refused by harv1 itself
  (`User "u-t286c" cannot get resource "virtualmachines"`), the
  administrator was not.
- The console finds which Rancher cluster is which by comparing the UID of
  `kube-system` on both sides, or the UIDs of the nodes for someone who
  cannot read `kube-system` (a Rancher "cluster member", 1.56.0), or
  `rancher_cluster` in the configuration. Once a cluster is known, Rancher
  is still asked, account by account, whether that person may open it.
  Clusters Rancher does not show to that person are left out, and any
  request naming one is refused.
- **Console role**: administrator for Rancher administrators and the groups
  listed in `admin_groups`, `default_role` (operator) for the others.
- **Stays with local accounts**: starting and stopping a cluster (a stopped
  cluster no longer goes through Rancher, and Rancher may run on the cluster
  being stopped), and the support bundle for non-administrators (it reads
  every cluster with the console's own account).
- **Tokens never leave the server**: the browser holds a random session id
  (HttpOnly cookie); the access token is renewed before it expires and
  written to the session's token file, which its kubeconfigs point to
  (`tokenFile`). kubectl reads it at each call and a running client (the
  Terraform provider) rereads it every minute, so an apply that outlasts a
  ten-minute token keeps working (1.56.0).
  Signing out forgets the session; Rancher does not let an OIDC token revoke
  itself, it expires at the session length. Signing out of Rancher also
  ends the console session at its next renewal.

### Rancher set in the interface, direct sign-in, Harvester RBAC chart (1.79.0)

Settings > Sign-in through Rancher (administrators) sets one or more
Rancher, at once and without a restart; the `rancher:` section of
`config.yaml` still works and shows there read-only.

- **Test** reads Rancher's version (`/rancherversion`) and its
  authentication providers (`/v3-public/authProviders`), and says which
  ones take a password.
- **Direct sign-in**: user name and password of a password provider (local,
  LDAP, OpenLDAP, Active Directory, FreeIPA), sent to Rancher, never kept.
  The Rancher token obtained is used like the single sign-on one (Rancher's
  proxy, Rancher's rights, `default_role` in the console, administrators of
  Rancher are console administrators). It lasts the session length, is not
  renewed, and is deleted in Rancher at sign-out (`POST
  /v3/tokens?action=logout`: verified on Rancher 2.14.1, a token cannot
  `DELETE` itself). A refusal does not say whether the account exists.
- **Single sign-on registration**: with a Rancher administrator's
  credentials, asked once and not kept, the console creates its
  `OIDCClient`, reads the generated secret from
  `cattle-oidc-client-secrets` and keeps it (0600), then deletes the
  administrator's token. Unregistering deletes the client in Rancher.
- **Harvester RBAC chart**: state (absent, installed, version), and
  installation in Rancher's `local` cluster as a tracked action, refused
  with the reason when the chart's Rancher or Kubernetes requirement is not
  met. The new roles are listed at the end.
- Nothing secret is ever returned to the browser: no client secret, no
  password, no token, no file path.

### Signing in is mandatory (1.57.0)

There is no open console any more: without a session, every page leads to
the sign-in page (never a browser password prompt), and every API call is
refused. Local accounts sign in with a form (an HttpOnly session cookie,
twelve hours); a write carried by a session cookie must come from the
console itself. With no account at all, the first start creates the first
administrator with a token read on the server's disk (see the install
guide). Administrators manage the console accounts in Settings > Console
accounts (create, role, reset a password, delete; the last administrator
cannot be removed); everyone changes their own password from the account
menu; resetting a password or deleting an account closes its sessions.

### Your account and signing out (1.56.0)

The account button, top right next to the settings, opens a menu that says
who is signed in and how (Rancher, local account, or an open console with
no sign-in), the console role and what it allows, what the clusters see
(Rancher rights, a delegated cluster identity, or the shared kubeconfig),
when a Rancher session ends and its groups. It leads to the cluster
accounts, the language and the version history, and signs out:

- a Rancher session is forgotten by the console;
- a local account signs out too, although HTTP Basic authentication has no
  session: the browser keeps the password and resends it, so the console
  makes it remember a placeholder account instead, accepted on that single
  path (`/logout/local`). The next page asks for the password again.
  Verified in Chromium.
- an open console has nothing to sign out of, and the menu says so.

### What the cluster refused (1.56.0)

A view that a cluster (or Rancher) only partly lets someone read no longer
shows an empty list without a word. The reads that RBAC refused travel with
the answer (`X-Cluster-Denied` header, verb, resource, API group and
namespace) and a notice above the page lists them, grouped by resource,
with what to ask for: a role on the cluster or on the project from a
Rancher administrator, or a grant for the delegated identity. A Rancher
session also learns why a cluster of the console is missing: Rancher gives
the account no access to it, or no cluster Rancher shows the account is
that one. Seen for real with a Rancher "cluster member" on harv1: the
overview showed 0 nodes and the cluster list was empty; it now shows the
node, and says that virtual machines and Longhorn volumes are refused. A
refused kind no longer hides the permitted ones in the status of a cluster
either (the grouped read is retried kind by kind).

## 9. Cross-cutting

- **Version history.** Clicking the version number (sidebar, account menu,
  Settings > About) lists what each version brought, from the release
  notes shipped with the console: newest first, the installed one marked,
  filtered by words, or reduced to additions or to fixes.
- **Update from the interface (1.82.0).** The same window has an Update tab:
  check the online source (GitHub releases or an internal mirror) and
  download, or give an archive and its signature for an air-gapped site, then
  install. The host's update agent checks the signature, installs, restarts
  the console and puts the previous version back by itself if the new one
  does not answer. Since 2.0.2 the tab also goes back to an older signed
  release, after a window that says what is kept and lost and asks for the
  target version to be typed. See [install.md](install.md#updating-harvops-1820).

- **A sidebar that gives the screen back.** The left menu is a 56 px rail
  of icons that expands over the page while the pointer is on it, and
  collapses when it leaves. It is a layer, not a column: opening it never
  resizes the work area, so the topology detail panel, canvases and tables
  do not jump under the operator. Pin it open from its footer when you want
  the labels permanently: pinned, it becomes a column and the page, the dock
  and the window bar move over once to make room, so nothing stays hidden
  under it. The pin is remembered.
- **A window bar that lists every open window.** Consoles, VM settings,
  snapshots, migrations and notes each keep a chip above the dock for as
  long as they are open, not only once minimised. Clicking a chip sends its
  window away and brings it back; a window hidden behind another comes
  forward. Windows belonging to the same machine stack under its name,
  written once, so three windows on one VM cost one entry rather than three
  that all repeat `default/leap156`.
- **Loading states that look the same everywhere**: a slow tab (the
  Cluster API diagnostic queries the cluster and can take ten seconds)
  blurs its card behind a named loading veil instead of blanking it, with
  an anti-flash threshold so a fast answer shows nothing at all.
- **It stops asking the cluster the same thing.** Every kubectl invocation
  pays a full process start before it touches the network, so the console
  groups what it can: the cluster watcher polls its five resource types in
  a single call, and the status script makes two grouped calls instead of
  five. A hidden browser tab stops polling entirely (returning to it
  refreshes at once), and the watcher slows down after five minutes with no
  human request. Monitoring scrapes of `/metrics` and `/healthz` do not
  count as a human, or the console would never be idle. Tune with
  `HARVESTER_OPS_WATCH_IDLE_AFTER` (default 300 s) and
  `HARVESTER_OPS_WATCH_IDLE_INTERVAL` (default 120 s).
- **Shared reads and sizing (1.81.0)** - screens that refresh on their own are
  read once for everyone with the same identity and role, and forgotten at
  every write; measured figures and recommended resources in
  [sizing.md](sizing.md).
- **Action tracking + dock** — a persistent bottom dock shows in-progress
  and recent actions on every tab, with live step/log streaming over SSE
  (auto-reconnecting). Failed actions carry the underlying error (last
  `kubectl` / script stderr line) in the dock, the Activity table and the
  details panel — never a bare `exit 1`.
- **Changes made outside the console show up too.** A watcher polls the
  namespaces, VM images (with upload progress), networks, volume claims and
  VMs (with their state changes) of each cluster, and each change made
  elsewhere (Harvester UI, kubectl, Rancher) becomes a completed action in
  the dock and the Activity tab. Its last snapshot is kept on disk, next to
  the action history (`watch/` beside the actions database, or
  `HARVESTER_OPS_WATCH_STATE_DIR`), so what changed while the console was
  stopped, or while a cluster was unreachable, is reported at the first
  round after, marked as such; an image upload still running is followed
  again. Only what is needed to compare is kept (names and a few status
  fields), readable by the service account alone.
- **Filtered activity** — the Activity tab filters by cluster, status and
  kind of action, with a free-text search over ids, actions and error
  messages. The filters run against the whole history in SQL, not against
  the page already displayed, so a quiet cluster's failures are still
  found; the counter states how many entries are shown out of how many
  exist.
- **Durable action history** — the last 500 runs (with their step/log
  events) are persisted in SQLite and served back by the Activity tab and
  its details replay, across UI restarts. In-memory eviction only affects
  live SSE attachment, never the visible history.
- **Cluster switching that actually switches.** Picking another cluster
  blurs the page behind a named loading veil and reloads the view you are
  on, then hands the page back. It matters because the failure mode is
  silent: the previous cluster's numbers stay on screen and read as the
  new one's, which is how an operator acts on the wrong machine.
- **Every log says which cluster it is about.** CLI logs open with a
  header (version, action, cluster, host, user, kubeconfig) and prefix
  every line with `[cluster]`, so a line pasted into a ticket still says
  what it refers to. Server-side `kubectl` failures name the cluster too,
  and the metrics break down by it.
- **Slow views veil their own zone.** The same transition, scoped: a large
  cluster's topology blurs only its own panel while it loads, naming what
  it is fetching, with the rest of the page sharp and usable. Nothing
  shows below 250 ms, and never on a background refresh.
- **Internationalisation** — five complete languages (EN, FR, DE, ES,
  IT), with a parity test that fails the build on a missing key.
- **Icons** — one monochrome SVG set, [Lucide](https://lucide.dev)
  (ISC, vendored in the tarball, never fetched at runtime), inheriting
  `currentColor` so it serves every theme and both modes — including the
  topology canvas, where the same glyphs are drawn as node images. It
  replaced the emoji icons, which mixed full-colour images with thin
  glyphs, rendered differently per platform and read poorly at button
  size. `scripts/gen-icons.py` regenerates the set from the pinned
  release.
- **Theming** — 5 colour themes × dark/light. The default SUSE theme
  follows the suse.com identity — pine/jade palette and the official
  SUSE typeface, vendored in the tarball (airgap-safe, OFL licensed).
- **Accessibility** — keyboard-visible focus, dialog focus trap, tooltips
  on every control (globally toggleable), fully localised in **five
  languages** (EN, FR, DE, ES, IT) across every surface, advanced tabs
  included.

---

## 10. KVM hypervisors (console + CLI)

### Hosts, VMs, storage and networks (1.96.0)

The console also manages KVM hosts (libvirt), next to the Harvester
clusters. A KVM host stays what it is: it is not turned into a cluster,
and libvirt remains the only source of truth. No agent is installed on a
host. The console runs `virsh` on the host over SSH and reads what it
returns. **KVM** is a group of four entries in the sidebar, after Shared
resources. Since 2.0.0 the group is gone: these four views are the tabs
of the KVM family index (`#hosts/kvm`) and the KVM VMs list
(`#vms/host/kvm`), see "Views of all KVM hosts" below.

- **Hosts**: one block per host. Host name, `user@address`, CPU (count,
  model, frequency, sockets), memory (total, free, available), libvirt and
  QEMU versions, VMs by state, labels. A label filter. **Test** runs the
  connection test again, one line per check. **Remove** forgets the host
  after a confirmation in the page; nothing changes on the host.
- **Virtual machines**: every VM of every host in one table. Name, host,
  state, vCPU, memory, and a transient or autostart badge. Filters by host,
  state and text; every column sorts. **Unfold a row** for its detail:
  vCPU, memory, persistent or transient, autostart, CPU pinning, machine
  and firmware, disks, cards, displays.
- **Storage**: one block per host with its libvirt pools (state,
  autostart, capacity, allocation, available) and, unfolded, their
  volumes. An inactive pool says so.
- **Networks**: one block per host with its libvirt networks (state,
  forwarding mode, bridge, addresses with the DHCP range, autostart,
  transient).
- A host that is unreachable, refuses the key or the account is shown with
  the reason. The other hosts are still read, in parallel. The whole read
  has a deadline, 25 s by default (`HARVESTER_OPS_KVM_READ_DEADLINE`): a
  host that has not answered by then is shown as `timeout`, and the others
  are shown.
- **Refresh** reads the hosts again, at most once every 5 s for the same
  view: a second click within 5 s, or ten people on the same view, get the
  read that was just made. Storage and Networks read each host once.

**Declaring a host.** The **Declare a host** window takes the address and
the port, then reads the host key fingerprints from the host. You choose
the one to pin: nothing is preselected, and changing the address clears
the list. Then the name, the user, the private key file (without a
passphrase) and labels (`key=value`). The key is checked before any
connection. The connection test is shown check by check: SSH, `virsh`,
rights on `qemu:///system`, `qemu-img`, and VNC displays of running VMs
reachable from the network without a password. A display that listens on
`127.0.0.1` is not exposed. A failed declaration leaves nothing behind.

**The host key is pinned.** The console connects with
`StrictHostKeyChecking=yes` and the pinned line only. A host whose key has
changed is refused, never accepted in silence. One SSH connection per host
is reused for a short while, so a read does not pay a handshake per
command. A read cut by the connection itself (the shared connection
closed, ssh status 255) is tried once more, half a second later, on a new
connection. A write is never tried again: whether it happened is unknown,
and the action says the connection was lost.

**Reads in parallel (1.101.2).** A read of many objects (the definition of
each VM, each volume of each pool) runs 8 `virsh` commands at a time on
the host, each with its own output, status and time limit. Writes stay one
after the other, in order. On a host with 15 VMs and 63 volumes, the
storage survey went from 24.9 s to about 5 s. The image catalogue of the
Create and Edit windows no longer holds them: the window opens at once,
and the Disks tab says "Loading the host's images..." until the catalogue
arrives, or why it could not be read. Viewing the KVM section or a host
prepares the storage survey in the background, so the catalogue is
usually ready when a window opens. Nothing runs when nobody looks.

**Lifecycle gestures.** The menu of a VM offers **Start**, **Shut down**,
**Reboot**, **Force off**, **Suspend** and **Resume**. A gesture the state
does not allow is greyed out and says why. Each gesture is a tracked action
(dock, Activity) that follows the real state of the domain until it is
reached:

- **Shut down** asks the guest to stop (ACPI) and waits for `shut off`,
  120 s by default. A guest that does not stop in time makes the action
  fail, and the console offers **Force off**.
- **Force off** is confirmed in the page. It stops the domain at once, like
  pulling the plug.
- **Reboot** waits for the domain to run again. libvirt cannot prove that
  the guest restarted: the console says "reboot requested, the VM is
  running", and the result carries `confirmed: false`.
- A **transient** domain (created without a definition) disappears when it
  stops. Shut down or force off then reports it gone, as a success.
- **Resume** applies only to a paused VM, or one suspended by its guest.

**Cancel.** **Cancel** in the dock stops the script. A host declaration
cancelled while it runs is undone: no declaration, key or pinned line is
kept, and the action ends `cancelled` with "nothing saved". A cancelled
gesture may already have reached libvirt: the action says so and does not
claim that anything was undone. Cancelling an action needs the role that
started it: an operator cannot cancel a host declaration started by an
admin.

**Rights.** A viewer reads. An operator runs the gestures, force off
included, and tests a host. An admin reads host keys, declares and removes
hosts. The host name `scan` is reserved by the console.

**Storage of the declarations.** One file per host, `kvm.d/<name>.yaml`
in the state directory, written as JSON (valid YAML), 0600. The private
key is copied to `ssh/<name>_id` and the pinned line to `ssh/<name>_known`.
Paths are relative to the state directory. Removing a host deletes these
three files only.

**Prerequisites on a host**: libvirt (modular daemons or `libvirtd`), an
account in the `libvirt` group (or root) reachable over SSH with a key.
`qemu-img` is optional; the test reports it. OpenSSH 9.8 and later
penalise connections that do not authenticate (`PerSourcePenalties`), and
reading the host key is one. Right after a read, the host may drop new
connections for about 15 s. Declaring a host retries its SSH check once
after 20 s.

**Not in 1.96.0**: graphical console (VNC), snapshots and cloning, added
in 1.98.0, and creating and editing VMs, images, pools, volumes and
networks, added in 1.100.0 (below). Live migration between hosts, host
maintenance and monitoring are still to come.

API: `GET /api/kvm/hosts`, `GET /api/kvm/hosts/<host>` (VMs, pools,
volumes, networks), `GET /api/kvm/vms`, `GET /api/kvm/vms/<host>/<domain>`,
`POST /api/kvm/hosts/scan` (`{address, port}`), `POST /api/kvm/hosts`
(multipart, 256 KiB at most: `payload` with name, address, port, user,
fingerprint and labels, and `key`), `DELETE /api/kvm/hosts/<host>`,
`POST /api/kvm/hosts/<host>/test`,
`POST /api/kvm/vms/<host>/<domain>/<gesture>` (`{timeout}` optional, 1 to
3600 s). Writes answer `202 {action_id}` at once. `GET /api/kvm/hosts?declared=1`
lists the declarations without asking the hosts; `?fresh=1` on a read is
honoured once every 5 s per read.

Command line: `bin/harvester-kvm.py host scan --address A [--port P]`,
`host add --name N --address A --user U --ssh-key FILE --fingerprint
SHA256:... [--port P] [--label k=v]`, `host test N`, `host list`,
`host remove N`, `inventory [--host N] [--details]`,
`vm list [--host N]`, `vm show --host N --name D`,
`vm start|shutdown|reboot|destroy|suspend|resume --host N --name D
[--timeout S]`. `--json` on every command, `--state-dir` (default
`HARVESTER_OPS_STATE_DIR`). The console runs this script for every write.
Exit codes: 0 done, 1 failed, 2 refused before the host, 3 cancelled
(SIGTERM or SIGHUP; a host declaration is undone, a gesture may already have
reached libvirt).

**What is verified.** Checked for real on a lab host (openSUSE, libvirt
12.7.0, QEMU 10.2.2): declared from the window, its 15 existing domains,
9 pools and 3 networks read and left untouched. On a test domain created
for the purpose (cirros): start, suspend, resume, reboot, shutdown, force
off and start again through the console, each followed to the state seen
by `virsh domstate`. The guest ignored the ACPI request and the shutdown
offered force off. A transient domain forced off was reported gone, as a
success. With the test domain running, its VNC display on `127.0.0.1` was
reported not exposed. A second declaration of the same host was added,
tested and removed, with its files deleted. A SLES 16 guest that honours
ACPI reached `shut off` 2.4 s after the request (action done in 3.5 s). A
declaration cancelled from the console during its connection test, after
it was saved, was undone: no declaration or key file was left.

### The page of a KVM host (2.0.0)

Each KVM host has its own page, opened from the side menu of hosts or by
its address `#kvm/<host>`. A band shows the family (KVM), the name, the
state, the libvirt version and the VM count, the sub-menu of the host and
**Activity of this host**.

- **Overview** (`#kvm/<host>`): the host block (CPU, memory, versions, VMs
  by state, labels), with **Test**, **Create a VM** and **Remove**.
- **Virtual machines** (`.../vms`): the VMs table with this host only. The
  host filter is fixed and hidden; state, text, sort and every gesture are
  the ones of the fleet table.
- **Parameters** in five tabs. **System**: host name, libvirt URI, libvirt
  and QEMU versions, CPU, memory, domain count, from one read of the host.
  **Pools** and **Networks**: the storage and networks views with this host
  only. **Labels**: the labels of the declaration. **Connection**: address,
  SSH port and user, URI and the pinned host key fingerprint (never the key
  path); **Test** (operator) and **Remove** (admin, confirmed in the page,
  then the KVM hosts index opens).
- **Disaster Recovery** (`.../dr`): says that replication of KVM domains is
  not available yet.

A host that does not answer keeps a block in error, with the classified
reason. Labels and Connection read the declaration only, so they stay
readable. A KVM host and a Harvester cluster may share a name: the family
is part of the address, so they never mix.

**Views of all KVM hosts.** The 1.x KVM group showed every host on one
screen. Nothing of it is lost: the KVM family index (`#hosts/kvm`, the
KVM family of the side menu) has four tabs.

- **Hosts** (`#hosts/kvm`): the hosts table, with **Declare a host**, and
  **Test** and **Remove** per row.
- **Capacity** (`#hosts/kvm/capacity`): the block of every host side by
  side (CPU, memory, versions, VMs by state, labels), with the label
  filter.
- **Pools** (`#hosts/kvm/pools`): the pools of every host, one block per
  host, with the host filter and the **Images** sub-tab (catalogue of
  every host).
- **Networks** (`#hosts/kvm/networks`): the libvirt networks of every
  host, one block per host.

The name of each host in these views opens its page, on the matching tab.
Every gesture stays available in both places. The old addresses
`#kvmstorage` and `#kvmnetworks` open the Pools and Networks tabs, and
`#kvmhosts` opens the KVM hosts table.

**Editing labels** (admin). **Edit labels** in Parameters > Labels opens a
window with one row per label. Checks run before **Apply**: valid names,
no name given twice, values of at most 253 characters without control
characters, 32 labels at most, and the list of what is added, changed and
removed. Apply stays greyed with the reason while a check fails or nothing
changes. The whole set is replaced in a tracked action (dock, Activity),
which keeps the previous labels. Only the console's declaration changes:
nothing is asked of the host. The same from the command line:
`harvester-kvm.py host label --host <host> --label key=value ...` or
`--clear`. Other buttons follow the role: a viewer sees Test greyed, an
operator sees Remove and Edit labels greyed, each with the reason.

### Console, snapshots, cloning and deleting a VM (1.98.0)

The menu of a KVM VM gains a second group: **Console**, **Snapshots**,
**Clone** and **Delete**. Each entry is greyed out with the reason when
the role, the state or the definition of the VM does not allow it. The
reasons come from the server, not from the page.

**Graphical console (VNC).** **Console** opens the same window as for a
Harvester VM, with noVNC. The console does not open the display to the
network. It reaches the display through the SSH connection of the host
(`ssh -W`, on the pinned host key), so a display that listens on
`127.0.0.1` works. Several people watching the same VM share one
connection to the display; the window says who is watching. The tunnel
closes when the last window closes. The address and port are read again
at each connection, so a VM restarted with a new port is found again. A
stopped VM keeps the window waiting until it runs.
- **Password.** When the display has a VNC password, the console reads it
  from the definition and answers the challenge itself. The password never
  leaves that connection: no API answer, log, action step or browser
  receives it. The ticket only says that a password exists. A refused
  password is said and the window stops retrying.
- **Refusals, said and not retried**: a SPICE-only display (not supported
  in this version), a display on a UNIX socket (owned by root and qemu,
  the SSH user cannot reach it), no display, a display with no listener,
  and a display that listens on an address that is not one of the host's
  own. A display that offers only security types the console does not
  speak (VeNCrypt, SASL, TLS) is named and not retried.
- The window has **Start**, **Shut down**, **Force off** (confirmed in the
  page) and **Snapshots**. Reopening a console that is already open brings
  its window back instead of opening a second connection. This applies to
  Harvester consoles too.
- At most 8 console viewers at once in the whole console, Harvester
  consoles included (429 beyond). Removing a host closes its consoles.

**Snapshots.** The **Snapshots** window lists the internal snapshots of
the VM: name, current one, date, content (disks only, or disks and
memory), location and parent. **Create** proposes `<vm>-YYYYMMDD-HHMM`
and takes an optional description. On a running VM the snapshot holds the
memory too, and the guest is paused while it is saved: the window says
so, with the memory size. **Revert** asks for a confirmation that says
the unsaved state is lost. Reverting a running VM to a snapshot taken
shut off powers the VM off: the confirmation reads the state again and
says so. **Delete** names the child snapshots, which are attached to the
parent of the deleted one.
- Only internal snapshots, so every writable disk must be a qcow2 file or
  volume, and UEFI variables (nvram) must be qcow2 too. A raw, block or
  network disk, a transient disk or an attached PCI or USB device disables
  **Create** and says which disk. A paused or shutting down VM, a
  transient VM and an existing name are refused.
- External snapshots are shown as "not managed by the console", without a
  button. The console never reverts with `--force`: when libvirt asks for
  it, the console says so and stops.

**Clone.** A full copy of a shut off, persistent VM, on the same host.
The window previews the copy before anything is created: each disk with
its destination and the size to copy, the free space, the disks kept
shared, and what is regenerated. **Clone** stays disabled until the
preview matches the typed name and has no refusal.
- Each disk is copied **next to its source**: in the same storage pool,
  as a new volume, or in the same directory. The destination is
  `<new name>-<target>` with the extension of the source. It cannot be
  chosen in this version. The copy is flattened: it does not depend on
  the backing image of the source.
- The copy gets a new uuid, new MAC addresses, a new UEFI variables file
  (made by libvirt at the first start), a new VM generation id, and no
  disk serial, WWN or SMBIOS serial. A fixed VNC port becomes automatic.
  The UEFI boot entries and the vTPM state are not copied: the preview
  warns about them.
- Read-only disks and CD-ROMs are kept shared. A block or network disk, a
  shareable disk, a disk used by another VM, a PCI or USB device, a
  static security label and a vTPM with an external state are refused.
- An out-of-pool copy runs in the background on the host and shows its
  progress. **Cancel** in the dock stops the copy and removes everything
  created. A copy that fails is rolled back the same way, and anything
  that could not be removed is named.
- An in-pool copy (`vol-create-from`) goes on inside libvirt after a
  cancel, and libvirt refuses to delete it until it ends. Since 1.100.0
  the action stays running, with both names held, until the copy ends
  (up to 15 min); the copy is then deleted. Before, the action closed at
  once and the copy stayed.

**Delete.** **Delete** removes a shut off, persistent VM. It needs the
admin role. The window shows a preview first, then asks for the exact
name of the VM.
- Without **Also delete the disks this VM owns**, only the definition is
  removed, with its snapshot metadata, managed save and UEFI variables
  file. Disks stay.
- With it, a disk is deleted only when the console proves that no other
  VM uses it. The console reads every pool and volume of the host, the
  definitions and disk chains of every other VM, and compares files by
  device and inode, so a symbolic link does not hide a shared disk. A disk
  is kept, with its reason, when it is shared with another VM, the backing
  file of another VM's disk, read-only, a block device, on shared storage
  (NFS, Ceph, Gluster and similar: another host could use it), or
  missing.
- **Unreadable files.** When the SSH user cannot read a file of another
  VM (permission denied), the console cannot prove that the file does not
  depend on a disk of this VM. The delete is refused until you tick each
  such file in the window. Only a permission refusal can be acknowledged
  this way: a failed libvirt read or an I/O error still refuses.
- **The preview is what gets deleted.** The window sends a digest of the
  previewed deletion. If the host changed since (another VM now uses a
  disk, the VM was redefined), the delete stops with "the host changed
  since the preview" and shows the new preview. A disk that became shared
  meanwhile is kept and reported as skipped.

**One operation at a time per VM.** A gesture, a snapshot, a clone or a
delete on a VM is refused while another one runs on it (409 in the
console, exit 2 `busy` in the script). This lock now covers the 1.96
lifecycle gestures too. A clone also holds the name of the copy.

**Reads cut by the connection are retried once.** On a lab host with
OpenSSH 10.2p1, the SSH server sometimes aborts when several sessions
run at the same time over one shared connection (its log says
`mm_request_receive: read: bad msg_len` and `rtype N != type 115`). The
shared connection drops, and every command in flight ends with ssh status
255. The console replays a read once on a fresh connection. It never
replays a write: a snapshot, clone or delete cut that way says "connection
lost", and you check the result before trying again. The previews of a
clone or a delete are limited to 20 per minute and 2 at once per host.

**Rights.** A viewer reads the snapshots and the previews. An operator
opens the console, creates, reverts and deletes snapshots, and clones. An
admin deletes a VM, and only an admin can cancel a delete.

API: `POST /api/kvm/vms/<host>/<domain>/console-ticket` (`{ticket,
ws_path, expires_in, password}`; 409 when the VM is not running, 422 with
`reason` for a display the console cannot open),
`GET /api/kvm/vms/<host>/<domain>/console-status`, websocket
`/ws/kvm/vnc/<host>/<domain>?ticket=...`;
`GET /api/kvm/vms/<host>/<domain>/snapshots`,
`POST /api/kvm/vms/<host>/<domain>/snapshots` (`{name, description}`),
`POST /api/kvm/vms/<host>/<domain>/snapshots/<snapshot>/revert`,
`DELETE /api/kvm/vms/<host>/<domain>/snapshots/<snapshot>`;
`GET /api/kvm/vms/<host>/<domain>/clone-plan?name=C`,
`POST /api/kvm/vms/<host>/<domain>/clone` (`{name}`);
`GET /api/kvm/vms/<host>/<domain>/delete-plan?remove_storage=1&acknowledge=PATH`,
`DELETE /api/kvm/vms/<host>/<domain>` (`{confirm, expect_delete,
remove_storage, acknowledge_unreadable}`, `expect_delete` is the
`digest` of the preview). Writes answer `202 {action_id}`. `/api/kvm/vms`
gives each VM an `operations` table (role, states, persistence) for the
menu.

Command line: `vm display --host N --name D` (address, port, whether a
password exists, and the `ssh -L` command for a local viewer),
`snapshot list|create|revert|delete --host N --name D [--snapshot=S]
[--description=T] [--timeout S]`, `clone --host N --name D --new-name=C
[--dry-run] [--timeout S]`, `vm delete --host N --name D
[--remove-storage] [--acknowledge-unreadable=PATH ...]
[--expect-delete=DIGEST] [--dry-run] [--timeout S] [--survey-timeout S]`.
Give values as `--opt=value` when they may start with a dash. Exit codes
as above, plus `busy` (exit 2) when another operation holds the VM and
`plan-changed` (exit 1) when the host no longer matches the preview.

**What is verified.** On the lab host (libvirt 12.7.0, OpenSSH 10.2p1),
on test domains made for the purpose (cirros, `qemu-img`), each step
checked with `virsh`: console opened through the tunnel, shared by two
browsers with one tunnel, closed with the last window; real QEMU VNC
password answered by the console, the password found in no API answer,
console log or Activity; snapshots taken shut off and running, reverted
both ways (a running VM reverted to a shut off snapshot is shut off),
parent deleted with its child attached to the grandparent; raw disk
refused with its reason; UEFI VM snapshot; clone in a pool and out of
pool, with a new uuid, no backing chain, a new UEFI variables file and
generation id, started and opened in the console; a cancelled 7.4 GiB
copy left nothing; delete refused with an unreadable file of another VM,
then done after acknowledging it; a disk shared through a symbolic link
and a backing file of another VM kept; a changed host refused with
`plan-changed`. Under 8 parallel readers for 60 s, the SSH server crash
above happened 2 to 4 times a minute, and no read failed. Not verified:
a host that demands `--force` to revert.

### Creating and editing VMs, images, pools and networks (1.100.0)

**Nothing is installed on the host.** The console builds the domain XML,
the volume, pool and network definitions and the cloud-init seed ISO
itself, in Python, and sends them to `virsh` on standard input
(`define --validate`, `attach-device`, `vol-create`, `net-define`,
`pool-define`). No `virt-install`, `genisoimage` or `cloud-localds` on the
host. Prerequisites stay libvirt, `qemu-img` and an account in the
`libvirt` group.

**Create a VM.** **Create a VM** in the KVM VMs toolbar, on a host card,
or on an image of the catalogue opens the window of the Harvester VMs:
the same tabs (General, Compute, Firmware, Disks, Network, Cloud-init,
Review), the same icons and the same cloud-init assistant.
- Header: host, name, number of instances (1 to 20, named `<name>-01`,
  `-02`...), start after creation, guest agent, SSH keys (the KeyPairs of
  the clusters you can read, grouped by cluster, plus pasted keys) and a
  template.
- The choices come from the host (`virsh capabilities` and
  `domcapabilities`, per machine family): q35 or pc, BIOS or UEFI, Secure
  Boot, TPM (emulated by `swtpm`), CPU mode (host-model, host-passthrough,
  custom with the usable models), disk buses, video models. A choice the
  host cannot give is greyed out with its reason ("the host has no TPM
  emulator (swtpm)", "Secure Boot needs the q35 machine type").
- vCPU and memory can be left below their maximum for later hot changes
  (one socket per vCPU, as in Harvester). Free PCIe slots for hot-plug on
  q35: 4 by default, 0 to 16.
- Disks: blank, from an image (linked by default: a qcow2 overlay on the
  image of the same pool; or a full copy, resized to the asked size), an
  existing volume, an ISO, or an empty CD-ROM drive. The free space of the
  pool is shown under the cards. Cards: libvirt network, host bridge, or
  macvtap on a host card with its mode. The console draws the MAC of each
  card left empty (`52:54:00:...`, checked against every card of the
  host) and writes it in the definition. A card added later gets one the
  same way.
- VNC display, with a password drawn by the console (8 characters, the
  VNC limit). The password is never shown.
- Cloud-init: user-data and network-config written by hand or by the
  assistant, guest host name, seed pool. The guest agent and the SSH keys
  are added to a `#cloud-config` (top-level `ssh_authorized_keys`,
  `packages` and `runcmd`); anything the console cannot merge safely
  (flow lists over several lines, anchors, several documents) is refused
  with its reason and left untouched. The seed is a NoCloud ISO (label
  `cidata`, Joliet) made by the console, its instance id is the VM uuid.
- The assistant writes a network-config version 2 that finds each card by
  its MAC (`match: macaddress`). Each entry names a card of the Network
  tab (1 = the first). The card is renamed in the guest (`set-name`) only
  if you give a name. So the name the image gives the card (`eth0`,
  `enp1s0`) does not matter. **Generate network-data** draws the MAC of
  the cards that have none and writes it in their card. It is refused
  for several instances, which cannot share a MAC: create them on DHCP,
  then set each VM with Cloud-init. In the Edit window the entries name
  the existing cards.
- **Review** asks the server for the plan: refusals, warnings, volumes to
  create, seed, and the XML with `passwd='***'`. **Create** then runs the
  steps: volumes, seed, `define --validate`, autostart, start, check.
  The plan is computed again at that moment (the preview is never
  trusted), and the pools are read again before each instance. A failure
  removes what the console created for that instance and names what could
  not be removed; instances already created stay and are listed.
- Cancelling a creation or a clone waits for the tool: a full copy that
  libvirt is still building is waited for (up to 15 min) and then
  deleted.
- Templates keep the form (not the XML) in the console, shared by all
  hosts, with an owner. Passwords, keys and user-data are removed when a
  template is saved, and the window says so.

**Edit a VM.** **Edit** in the menu of a KVM VM opens the same window,
filled from the inactive definition. Each field shows before you send
what will happen on this VM in its current state: applied now, at the
next boot, or refused. **Review** shows the server's exact
classification. Only the changed fields are sent.

| Change on a running VM | When | Command |
|---|---|---|
| vCPU count up to the maximum | now (a decrease that QEMU refuses waits for the next start, and it is said) | `setvcpus --live --config` |
| Current memory up to the maximum | now, through the guest balloon; `dommemstat` is read back | `setmem --live --config` |
| Maximum vCPU and memory, topology, CPU mode and model, machine type, firmware, Secure Boot, TPM, video, VNC and its password, OS preset, hot-plug slots, guest agent, tablet, RNG, power actions, bus, cache, serial, boot order of a disk, model, kind and source of a card | next boot | targeted `define` |
| Add a virtio disk, or scsi with a controller | now if a PCIe slot is free on q35, else next boot with the reason | `attach-device --live --config` |
| Add a SATA disk or a CD-ROM drive | next boot (no SATA hot-plug on QEMU) | `attach-device --config` |
| Remove a virtio or scsi disk | now; if the guest does not release it within 30 s, it leaves the definition and is gone at the next boot. Its volume is kept | `detach-device --live --config` |
| Remove a disk or card added for the next boot only | now, in the definition only | targeted `define` |
| Change or eject the media of a CD-ROM | now | `update-device`, `change-media --eject` |
| Add a card | now if a PCIe slot is free (q35), else next boot | `attach-device --live --config` |
| Remove a card (by MAC) | now | `detach-interface --live --config` |
| Title, description, autostart | now | `desc`, `autostart` |
| Cloud-init | the new seed is read at the next start | new seed volume + `update-device` |
| Rename | shut off VM without snapshots only | `domrename` |

- On a shut off VM everything goes through one targeted `define`.
- The current memory never shows as waiting for the next start. QEMU
  starts at the maximum, and a guest without a balloon driver stays
  there, so the live value can differ from the definition for good.
- "Next boot" means a shutdown then a start: a reboot inside the guest
  does not recreate the QEMU process. The window and the VM list show
  **restart needed** with the waiting fields, and **Shut down and start**
  does it.
- The edit carries a digest of the whole definition read when the window
  opened. If the VM was changed elsewhere since, the change is refused
  (`changed`); **Reload** refreshes the untouched fields and keeps what you
  typed.
- What the form does not manage stays byte for byte: CPU pinning,
  `<cputune>`, real-time scheduling, `<numatune>`, `<hostdev>`,
  `<qemu:commandline>`, metadata of other tools, `<seclabel>`, controllers
  added by hand. The window lists them read-only ("kept as is").
- Balloon on or off, serial console, watchdog, firmware serial and disk
  I/O threads are set at creation only. A transient VM opens read-only.
- **One editing entry in the menu (1.101.3).** Below the power, console,
  snapshot, clone and delete entries, the menu of a KVM VM has a single
  editing entry, **Edit**. Hot changes are made in this window: CPU and
  memory, add or remove a disk, insert or eject the media of a CD-ROM,
  add or remove a card, cloud-init (with a new run). Each field says
  now, next boot or refused before you send, and the result says it per
  change. The `/hot/<op>` routes and `harvester-kvm vm <gesture>` stay
  for scripts.
- **Cloud-init** of an existing VM: the seed is read back (operator role),
  regenerated as a new volume and swapped in; **Run cloud-init again at next boot**
  gives it a new instance id. An empty user-data that would erase the
  current one needs **Clear user-data**.

**Images.** **Storage > Images** lists, per host, the volumes of the
declared image pools, or without them the volumes no VM uses as a disk
(an image that linked disks are based on stays listed). Columns: name,
pool, format and ISO badge, virtual size, use ("base of N disk(s)",
"used by N"), SHA-256, origin URL (without credentials, query or
fragment).
- **Upload** from the browser: the file is received once by the console
  (progress, rate, time left), its SHA-256 compared with the one you give,
  its qcow2 header read, then sent to one or several hosts over a fresh
  SSH connection (`vol-upload` on standard input, optional Mbit/s limit)
  and checked on each host with `sha256sum`. **Cancel** works in both
  phases and leaves nothing.
- **Download from a URL**: by the console, with the address guard of the
  ISO store (every redirect checked again, internal addresses refused
  unless `iso_fetch.allow_private` allows them, cloud metadata addresses
  always refused). A plain `http` URL needs a SHA-256.
- Uploads and downloads are capped by `iso_fetch.max_bytes` (20 GiB by
  default), checked on the announced size and on the bytes received.
- Refused before anything is written: a qcow2 that names a backing file
  or an external data file, or that announces more than 16 TiB.
- **Verify** recomputes the SHA-256 on the host. **Create a VM from this
  image** opens the creation window with the image as first disk.
  **Delete** is refused while the image is a backing file or used.
  **Image pools** (admin) sets which pools hold images.

**Volumes.** Create (blank or linked to an image of the same pool),
resize up (refused while a running VM uses the volume), delete (admin).
Delete and resize use the 1.98 proof that no other VM uses the volume,
and the delete carries the digest of its preview. Volumes of an NFS
(`netfs`) pool, images uploaded there included, cannot be deleted or
resized by the console: the storage is shared, so that proof cannot be
made.

**Pools** (admin, except refresh). Create a `dir` or NFS pool. Refused: a
system directory (`/etc`, `/usr`...), the directory of another pool
(compared by path and by device and inode, so a link counts), a pool of
another type nested with it. Start, stop (refused while a running VM uses
a volume of it), refresh (operator), autostart, delete. Delete is refused
while a VM definition cites a volume of the pool; **Also remove the
empty directory** only applies to an empty pool. The console never creates a
pool on its own.

**Networks** (admin). Create a NAT, routed or isolated network (the first
free `192.168.X.0/24` is proposed, DHCP range from `.2`), or a network on
an existing host bridge. A subnet that overlaps an address or a route of
the host, or another libvirt network, is refused. Stop is refused while a
running VM has a card on it, delete while a definition cites it.
**Bridges and cards** shows the host bridges, physical cards, addresses
and routes.

**Rights.** Viewer: every read. Operator: create and edit a VM, hot
gestures, create, upload, verify or resize a volume or an image, refresh a
pool, read the cloud-init of a VM, templates. Admin: delete a volume or an
image, every pool and network gesture, image pools.

**Secrets.** The VNC password and the user-data never appear in an API
answer (the cloud-init read of an operator excepted), a log, an action
step, a command line or Activity. Specs reach the tool through a 0600 file
of the action's working directory, removed at the end.

API: `GET /api/kvm/hosts/<host>/caps?machine=q35|pc`, `.../images`,
`.../links`, `.../pools`, `.../networks`, `.../macs?count=N` (1 to 16
free MACs drawn for the cards of a VM to create, never cached);
`GET /api/kvm/vms/<host>/<domain>/form` (view, unmanaged settings,
pending fields, digest), `GET .../cloudinit` (operator);
`POST /api/kvm/hosts/<host>/vm-plan` (`{spec}`),
`POST /api/kvm/vms/<host>` (`{spec}`),
`POST /api/kvm/vms/<host>/<domain>/edit-plan` and
`PATCH /api/kvm/vms/<host>/<domain>` (`{spec, expect_config}`),
`POST /api/kvm/vms/<host>/<domain>/hot/<op>` (`cpumem`, `add-volume`,
`remove-volume`, `insert-cdrom`, `eject-image`, `add-nic`, `remove-nic`,
`cloudinit`); `POST /api/kvm/hosts/<host>/images/upload` (raw body),
`POST /api/kvm/uploads/<token>/cancel`, `POST .../images/fetch`,
`POST .../images/<pool>/<volume>/verify`,
`DELETE .../images/<pool>/<volume>`; `POST .../volumes`,
`POST .../volumes/<pool>/<volume>/resize`,
`GET|DELETE .../volumes/<pool>/<volume>[/delete-plan]`;
`POST .../pools`, `POST .../pools/<pool>/start|stop|refresh|autostart`,
`GET|DELETE .../pools/<pool>[/delete-plan]`; `POST .../networks`,
`POST .../networks/<net>/start|stop|autostart`,
`GET|DELETE .../networks/<net>[/delete-plan]`; `PUT .../image-pools`;
`GET|POST /api/kvm/templates`, `GET|DELETE /api/kvm/templates/<name>`.
Every delete needs the `expect_delete` digest of its preview. `/api/kvm/vms`
gives each VM its `pending` fields and an `edit_operations` table.

Command line (`bin/harvester-kvm.py`, values as `--opt=value`): `host
caps`, `host image-pools`, `vm create --spec-file=F [--dry-run]` (or the
short options `--name --vcpus --memory-mib --disk= --nic= ...`), `vm edit
--spec-file=F --expect-config=DIGEST [--dry-run]`, `vm cpumem`, `vm
add-volume|add-nic --spec-file=F`, `vm remove-volume|eject-image
--target=T`, `vm insert-cdrom`, `vm remove-nic --mac=M`, `vm cloudinit
[--rerun]`, `image list|verify|upload|download-url|delete`, `vol
create|upload|resize|delete`, `pool define|start|stop|refresh|autostart|delete`,
`net define|start|stop|autostart|delete|links`, `template list|save|delete`.
Deletes take `--expect-delete=` from their `--dry-run`.

**OpenSSH and the read retry.** No `sshd-session` crash under several
multiplexed sessions (1.98.0) has been observed since OpenSSH 10.6p1 on
the lab host (1303 concurrent multiplexed reads, 0 failures). The single
replay of a read cut by the transport is kept as a safety net.

**What is verified.** On the lab host (libvirt 12.8.0, QEMU 11.1.2,
OpenSSH 10.6p1), test objects only, each step checked with `virsh` and in
the guest, the host inventory identical before and after (apart from
libvirt's cached listing of the parent pool of a deleted nested pool):
`vol-upload` from a pipe (byte-identical, format probed as
qcow2); pool and NAT network created by the console, a network on the
LAN subnet refused; cirros 0.6.2, openSUSE Tumbleweed and an Alpine ISO
uploaded with their published checksums checked on the host; a BIOS q35
VM with a disk linked to cirros and a VNC password created in the window,
its console opened; a UEFI Secure Boot VM with a TPM from a full copy of
Tumbleweed, with a cloud-init user and SSH key: SSH into the guest with
the injected key, `cloud-init status` done, host name, Secure Boot on,
`/dev/tpm0`; a Tumbleweed VM created in the window whose static address
comes from the assistant's network-config, seed never edited by hand:
the card, named `enp1s0` by the image, found by the MAC the console drew,
the guest reached at that address with no DHCP lease; three instances; a
cancel during a full copy that left nothing; a clone cancelled during an
in-pool copy, the action kept running until libvirt ended the copy, then
nothing left; a card added to a shut off VM with a MAC drawn by the
console; vCPU 1 to 2 and memory 1 to
2 GiB seen in the guest; four virtio disks hot-added, the fifth and sixth
waiting for a free PCIe slot with the reason, all removed; a card added
and removed; machine type and memory maximum changed at the next boot,
banner, shut down and start; an ISO inserted and ejected; a hand-made VM
with pinning, `<cputune>`, `<numatune>`, foreign metadata and
`<qemu:commandline>` edited, its XML identical (C14N) outside the changed
fields; delete with storage (seed, UEFI variables and vTPM removed, image
kept); image, network and pool refusals; everything removed by the
console; the VNC passwords and the cloud-init password found in no
answer, log or action record. Not verified: macvtap cards, NFS pools,
SCSI disks, a vCPU decrease, a guest without a balloon driver.

---

### Terraform declarations on a KVM host (2.3.0)

A Terraform declaration can target a KVM host instead of a Harvester cluster
(Automation, Terraform, Declarations, "New declaration", target family KVM).
Decisions of the product owner: one list of declarations with a family
filter, no duplicated menus (107); no Cluster API on KVM, a Terraform
template "RKE2 on libvirt VMs" instead (108).

- **Provider**: `dmacvicar/libvirt` 0.9.9 (Apache-2.0), embedded in the
  package and checked at build time (GPG signature of the release
  `SHA256SUMS` by the pinned key, then checksum). It runs from a local
  mirror: nothing is downloaded at run time, airgap included.
- **Connection**: `qemu+sshcmd://<user>@<address>/system?command=<workspace>/kvm_ssh`.
  For each run the console copies the host SSH key and its pinned host key
  into the declaration workspace (0600) and writes `kvm_ssh`, a script that
  starts OpenSSH with strict options first: `-F /dev/null`,
  `StrictHostKeyChecking=yes`, the pinned host key only
  (`UserKnownHostsFile`, `GlobalKnownHostsFile=/dev/null`), the host key
  only (`IdentitiesOnly`, no agent), `BatchMode`, no multiplexing nor
  forwarding. OpenSSH keeps the first value of each option, so nothing the
  provider adds can loosen them. The three files are removed after the run,
  failed or not; no key and no path appears in argv, in the code, in an
  answer or in the state. Before OpenTofu runs, one SSH connection through
  the same script checks the host and tells why it fails (`hostkey`,
  `auth`, `unreachable`): the provider itself only says "procedure
  interrupted".
- **Why not `qemu+ssh://...?keyfile=&knownhosts=`**: its SSH client (written
  in Go) picks a host key type without looking at the pinned ones and refused
  a host whose pinned key was ed25519 ("knownhosts: key mismatch", seen on
  node2). And in both transports `no_verify` turns verification off as soon
  as it appears, whatever its value (`no_verify=0` included): the URI never
  carries it.
- **Rights**, aligned on the KVM module: an operator plans and applies a
  declaration of VMs and volumes; applying a reviewed plan that destroys or
  replaces something, applying a declaration that holds a network, and
  destroying a declaration need an administrator. A KVM declaration is
  applied only from a reviewed plan. Free Terraform code is not offered on a
  KVM host (its workspace holds the host key during a run). The cloud-init of
  a declaration is hidden from viewers (Harvester declarations too), and its
  Code tab needs an operator.
- **Base images**: a base image must be an image of the host catalogue, in
  the pool of the new disk, of the declared format, and not used as a disk by
  a domain. The console reads the catalogue on the host before every plan
  and apply; a free path (a block device, the disk of another VM) is
  refused.
- **Host requirements**: the host libvirt URI is `qemu:///system` or
  `qemu:///session` (a host declared with another URI is refused), and the
  host has `virt-ssh-helper` (libvirt client) or `nc`.
- **Resources**:
  - **Virtual machine (KVM)**: name, processors, CPU model (`host-model`
    by default, `host-passthrough`), memory, start, start with the host;
    disk in a pool, made from a base image of the host catalogue (copy on
    write) or blank; a libvirt network or a bridge of the host; first boot
    by cloud-init (configuration, or just an SSH key). Every domain gets
    ACPI and APIC: without them, on q35, the disk was not found at boot and
    the network card had no carrier (seen on node2).
  - **Volume (KVM)**: in a pool, qcow2 or raw, blank or on a base image.
  - **Network (KVM)**: isolated, NAT or routed, with the host address, its
    prefix and a DHCP range.
- **Template "RKE2 on libvirt VMs"**: N servers (1, 3, 5 or 7) and M agents
  (0 to 20) from a cloud image of the host catalogue. Parameters: prefix of
  the node names, RKE2 channel or exact version, processors, CPU model,
  memory, disk, pool, base image, libvirt network, first static address,
  prefix, gateway, DNS, SSH user and public key. Each node gets a fixed MAC
  address and its static address by cloud-init (network matched by MAC);
  cloud-init installs RKE2 (`INSTALL_RKE2_METHOD=tar`) and starts
  `rke2-server` or `rke2-agent`; the other nodes join the first server.
  The RKE2 token is drawn by the console at the first run, kept in the
  declaration workspace (`.secrets/`, 0600, workspace 0700), passed to
  OpenTofu by an environment variable of a sensitive variable, and never
  shown (code, plan, history and answers). The state file (0600) and the
  cloud-init disk on the host do hold it, as they hold the node
  configuration. Outputs: the address of each node and the command that
  reads the kubeconfig of the first server, shown under "Outputs of the
  last apply" (sensitive outputs are never kept).
- **Airgap**: the template installs RKE2 from `get.rke2.io`, so the VMs need
  Internet access (a NAT network of the host is enough). An airgap install
  (RKE2 tarball given as a volume) is **not covered** in 2.3.0.
- **Real check (node2, 02/11/2026)**: a declaration with a VM (cirros on
  `kvmtest-net`), a volume and an isolated network: plan 12 s and apply
  15 s (both read the image catalogue on the host first), checked with
  `virsh` (domain running with ACPI/APIC, disk on its base image, seed disk,
  DHCP lease), destroy 9 s, nothing left. The template with 1 server and
  1 agent from the openSUSE Tumbleweed cloud image (published checksum
  checked): plan 12 s, apply 15 s, SSH on the server under a minute after
  apply, both nodes `Ready` 153 s and 167 s after apply over two runs (RKE2
  v1.36.5+rke2r1, read with the kubeconfig through an SSH tunnel), destroy
  12 s. A copied host declaration with a wrong pinned key was refused before
  OpenTofu (`hostkey: Host key verification failed.`), a base image
  `/dev/sda` was refused before OpenTofu, nothing created. Not checked for
  real: bridged VMs, NAT or routed networks created by a declaration,
  several servers.

## 11. Disaster recovery: asynchronous VM replication (CLI + console API)

### Replication plans, protection, failover (1.99.0)

harvester-ops keeps standby copies of VMs on a second Harvester cluster and
fails them over there when the first site stops, on purpose or not. It
uses what Harvester and Longhorn already have: a backup target shared by
both clusters, Longhorn recurring backups on the source, and Longhorn
**standby volumes** on the target that apply each new backup as it lands.
Nothing is installed on the clusters. This release delivers the engine,
the command line `harvester-replication` and the console routes. The
screens (contracts, creation window, contract view, failover, links,
alerts) are described below in "Disaster Recovery screens"; drills will
come with their engine.

**The contract is the plan.** A plan names a source cluster, a target
cluster, the VMs (a list `ns/name`, or a label selector in a namespace),
an **RPO objective** (how old the target copy may be, at most), and the
mappings (networks, storage classes, namespaces, images, PVC names,
target VM names). It also carries its options: cloud-init `keep` (the
target VM keeps the source `firmware.uuid`, so cloud-init does not run
again) or `rerun`; MAC `keep` or `new`; the target VM `started` or
`stopped` after a failover; who follows the plan (`console`, `cli` or
`off`); the skew tolerance between the disks of a VM (10 s); and every
wait, tunable per plan. Defaults: cloud-init kept, MAC kept, VM started
after the failover, followed by the console. The plan is kept by the
console in `replication.db` (state directory). Creating it writes nothing
on any cluster.

**RPO objective and RPO held.** The RPO held by a VM is the age of the
oldest point applied on the target among its disks. `status` shows both,
per VM and per plan, and flags a VM that is lagging, drifting (a pass that
takes more than one interval, or a spec change), degraded (a backup in
error, a degraded standby, a disk that never backs up) or whose source is
unreachable. A stopped VM whose last point is after its stop is up to
date (RPO 0).

**Measurement first.** `measure start` puts a backup job on the source
only, at a trial interval, without touching the target. After a few
passes, `measure stop` removes it and `measure report` gives, per
candidate interval, the bytes sent per pass, the throughput and the RPO
each interval would hold, with a recommended interval. `measure formula`
forecasts the same from write counters, without any cluster. The bench
numbers: three 8 MiB writes per 3 minutes on a 2 GiB disk send 25 MB per
pass, and the formula and the measure agree to 8.5 KB.

**Protect.** `protect` runs the full pre-check, then on the source a
Longhorn recurring job per VM (`concurrency` = its disks) at the chosen
interval (given, measured, or the plan's), a first backup of each volume
that has none, and on the target a standby volume per disk created from
the latest backup, the backing images the target misses (restored from
the backup target), and a **recovery carnet** per VM: a Secret holding
the target VM, its cloud-init secrets and its volumes. The initial
restore is followed with its progress (the data size of the backup, as
published by Longhorn). `protect` can be run again: on a protected plan it
adds what is missing, rewrites a carnet whose content changed, and with
`--retain N` updates the recurring job retention (the only way to change
it; `plan set --retain` refuses and points there). `--interval` changes
the interval the same way. `protect --dry-run` checks and asks the API
servers for a dry run of every object, writing nothing.

**The follower.** After each backup pass, the follower asks the target to
read the backup target again for those volumes (it does not wait for
Longhorn's 5-minute poll). It waits until every disk of a VM has finished
the same pass (the **barrier**, half the interval at most), so the disks
of a VM are applied together, then checks that each standby applied it.
It records each pass (bytes sent, backup time, lag to the target, skew
between disks, RPO held), raises warnings once when a condition appears
and once when it clears, and stores per-VM statistics. On the bench a pass
was applied 13 to 46 s after its backup ended (median 16 s), and the RPO
held was at most 382 s for an objective of 600 s. The only write the
follower makes on a cluster is the resync request. A spec change of a
protected VM (disks, sizes, classes, networks, MAC, firmware uuid, cloud-init
secret, CPU and memory) is **drift**: `status` warns, and `protect` rewrites
the carnet. Any other difference between the VM and its carnet is reported
as `carnet-stale` (nothing is written).

**Planned failover.** Both sites answer. For each VM: the follower is
paused for the plan, the source VM is stopped, the job label is removed and
the job deleted (the fence), a final backup of each disk is taken and
applied on the target, then the standby volumes are **activated**, the
PVs, PVCs, cloud-init secrets and the VM are created on the target from
the carnet, and the VM is started. Nothing is lost: the target holds the
source state at its stop. Up to the activation, an error or a cancel puts
everything back (source VM restarted, job and labels back, plan
`protected`). The activation is the point of no return. On the bench a
planned failover took 83 s (stop 16 s, final backup 18 s, final resync
14 s, VM boot 18 s).

**Unplanned failover.** The source does not answer (`--unplanned`,
confirmation required). The target reads the backup target one last time
(bounded by `unplanned_sync`), each standby must have applied the last
backup it knows (`catch-up`, bounded by `unplanned_catchup`), then the
points are read per disk. A VM whose disks are more than the skew
tolerance apart is refused unless `--accept-skew`; a disk without any
applied point refuses the VM. Then activation and bring-up as above. The
result says, per VM, from when writes are lost (`lost_after`, the oldest
point of its disks) and the skew. If the source answers again during the
failover, its VM is stopped best effort. With a source that still answers,
`--force-unplanned` stops it first (fence), then fails over the same way.
`check --phase failover-unplanned` shows, without writing, the points
each VM would get, the skew, and the disks still catching up.

**Resume.** A failover interrupted after the activation (cancel, crash,
console restart) is left as it is: plan in `error`, nothing undone.
`resume` finishes it, with the target alone if the source is gone. It
also finishes an interrupted protect, measure or unprotect. The
confirmation given at the start of a failover holds for its resume.

**A console shutdown is not a cancel (decision 68).** A console restart,
a host reboot or a forced update stops a running protect (initial restore
included), measure or unprotect at its next safe point, and undoes
nothing. The command is left `interrupted`: the plan keeps its state
(`protecting`, `measuring`, `unprotecting`), and the step it reached is in
the result (`step`), in the journal and in its run. `resume` continues it.
It does not copy again what is already there: Longhorn goes on restoring
while the console is down, and the resumed protect waits for the same
standby volumes (the summary says how much was already restored). Only a
cancel by a person (dock cancel, SIGTERM or Ctrl-C at the shell) rolls a
protect back. A cancel of a resumed protect undoes the whole protection,
as a cancel before the shutdown would have. A failover not yet activated
is undone at a console shutdown, as for a cancel: before its activation
it is all or nothing, and the source VM starts again. A command stopped
before its first write reports `not-started`: run it again.

**Unprotect, and decision 47.** `unprotect --yes` removes on the target
the standby volumes, carnets and restored backing images of VMs that were
never activated, and on the source the job labels, jobs and the plan's
snapshots. A VM whose failover activated a volume keeps **everything** on
the target (activated volumes, remaining standbys, PVs, PVCs, the VM,
cloud-init secrets, backing images in use): abandoning a failover deletes
nothing that holds data. What is kept is listed in `left`, with the label
selectors to find it (`left_selectors`). Its carnet is kept while the
target VM does not exist (it is the only recipe left), and deleted once the
VM runs. The plan stays listed as `unprotected` with its history; a draft
or unprotected plan can then be deleted (its journal is kept).
`unprotect --delete-backups --yes` (admin) also deletes the plan's backups
on both clusters, but is refused (`backups-in-use`) while any VM of the
plan is held by a failover. The actions listed by the console and the
command line mark it allowed only when unprotect would accept it
(otherwise reason `backups-in-use`).

**Purging the backups after a completed failover** stays manual in this
release. Longhorn keeps the plan labels of the recurring job backups in
`spec.labels` (source) and `status.labels` (target), not in
`metadata.labels`, so a label selector does not find them. On the source
cluster, after checking the list:

```
kubectl -n longhorn-system get backups.longhorn.io -o json \
  | jq -r --arg p rp-XXXXXXXXXXXX '.items[]
      | select((.metadata.labels["harvester-ops.io/replication-plan"]
                // .spec.labels["harvester-ops.io/replication-plan"]
                // .status.labels["harvester-ops.io/replication-plan"]) == $p)
      | .metadata.name'
```

then delete those names with `kubectl -n longhorn-system delete
backups.longhorn.io <name> ...`. Longhorn removes them from the backup
target, and the target cluster drops them at its next sync. A Backup CR
whose BackupVolume was deleted may stay behind in `Completed`: delete it
by hand. A volume activated by a failover no longer depends on any backup.

**What is created, and where.** Every object carries
`harvester-ops.io/replication-plan=<plan id>`, plus
`harvester-ops.io/replication-generation` and `harvester-ops.io/replication-vm`
(source VM uid) where it belongs to a VM.

| Cluster | Objects |
|---|---|
| Source | RecurringJob `longhorn-system/hr-<plan>-<vm>` (`task: backup`); labels `recurring-job.longhorn.io/<job>: enabled` on each Longhorn volume of the VM (plus `recurring-job-group.longhorn.io/default: enabled` when the volume was only implicitly in the default group, removed again by unprotect); Snapshots and Backups `hr-<hash>-first` and `-final`; at a failover, annotations `harvester-ops.io/replication-stopped` then `harvester-ops.io/replication-failed-over-to` on the VM, which is halted |
| Target | Standby Volumes `longhorn-system/hr-<vm>-<disk>-<hash>` (40 characters at most, Longhorn's limit); BackingImages restored from the backup target when missing; namespace `harvester-ops-replication` (never deleted) with one carnet Secret `hr-<plan>-<vm>` per VM; at a failover, a PV per disk (named after the standby volume, `Retain`, bound to its PVC through `claimRef`), the PVCs, the cloud-init secrets, the namespace if `--create-namespace`, and the VM |

The carnet holds a copy of the VM's cloud-init secrets (often passwords and
SSH keys). Keep `harvester-ops-replication` out of every Rancher project and
readable by admins only.

**Roles.** A viewer reads plans, rows, statistics and events. An operator
creates and deletes plans, measures, protects, changes settings, resumes
and unprotects. A failover, planned or not, needs admin, and so does
`unprotect --delete-backups`. Resuming needs admin when the interrupted
command was a failover or an unprotect with backup deletion. Cancelling an
action needs the role that started it.

**Confirmations.** A failover without `--vm` needs `--all-vms --yes`; an
unplanned failover needs `--yes`; `--accept-skew` goes with `--unplanned`
only; `unprotect` needs `--yes`. In the console, a failover outside a dry
run and every unprotect need `confirm` equal to the plan name.

**Exit codes** of `harvester-replication`: 0 done; 1 failed (including
`undo-timeout`, a rollback that ran out of time, and `interrupted` after an
error past the activation); 2 usage or refusal (a pre-check block, a
missing confirmation, a state that does not allow the command,
`state-changed` when the plan changed between the read and the lock,
`open-run` when a failover is open on another scope); 3 cancelled by a
signal (`cancelled`: undone, or `interrupted`: nothing undone, `resume`
finishes), or stopped by the console shutdown (SIGUSR2: `interrupted`
with `step` and `resume_required`, or `not-started` when nothing was
written); 4 `status` with an objective exceeded (its JSON still says
`ok: true`). With `--json`, exactly one object goes to stdout; steps go to
stderr as `STEP_EVENT|<step>|<status>|<message>`. No file path ever
appears in an output or in the journal.

**Timeouts and the console shutdown.** Every wait has a default
(`probe` 15 s, `final_backup` 6 h, `initial_restore` 12 h, `resync_apply`
600 s, `activate` 300 s, `vm_start` 900 s, `unplanned_sync` 120 s,
`unplanned_catchup` 600 s, `client` 30 s per kubectl call...), overridden
per plan (`plan set --timeout NAME=S`, hot) and per command
(`--timeout NAME=S`). Every rollback has one overall deadline,
`undo_total` (240 s): past it nothing more is tried and what is left is
listed. Stopping or restarting the console sends SIGUSR2 to every running
replication command, which means "stop at the next safe point and keep
the state". A protect, a measure or an unprotect stops between two steps
or at the next poll of a wait, within one kubectl call (`client`, 30 s by
default; past it the command stops where it is, still without undoing
anything). The console waits `client + 15` s for it, then kills it. A
failover not yet activated is undone within its `undo_total` deadline,
and a cancel already asked by a person keeps its rollback deadline: only
these two can still use the stop budget. The systemd unit waits up to
600 s (`podman stop -t 600`, `TimeoutStopSec=630s`); the console exits at
once when no replication command runs. A plan followed by the console
cannot have `undo_total + client` above 570 s (refused with
`stop-budget`). A console started outside the container by its own
systemd unit needs `KillMode=mixed`: with the default `control-group`,
systemd also sends SIGTERM to every child, which is a cancel.

**The follower process.** The console starts one follower child,
`harvester-replication follow --all --console`, for the plans whose
`follow` option is `console`, never in a read worker. It restarts it after
5, 15, 30, 60, 120 then 300 s when it exits on its own (a run of 600 s
resets the backoff). Its log is `logs/replication-follow.log`, renamed to
`.1` past 10 MiB while it runs (the child reopens its file on SIGUSR1). One
follower per state directory: a second console on the same state reports
`elsewhere` with the holder's pid (lock `replication-follow.lock`). Kill
switches: `HARVESTER_OPS_REPLICATION_FOLLOW=0` at start (no follower at
all), `replication: {follow: false}` in `config.yaml` (read again every
2 s: the child is stopped, and started again when the switch goes back),
and each plan's `follow` and `paused` options. Each plan is held by one
follower at a time through a lease: `follow --plan P --take-over` from a
shell takes it over, and the console takes it back at its next round once
released.

**Metrics** (`/metrics`): `harvester_ops_replication_follower_up`,
`harvester_ops_replication_follower_restarts_total`,
`harvester_ops_replication_plans_followed`, and per plan
`harvester_ops_replication_rpo_held_seconds{plan,source,target}` and
`harvester_ops_replication_rpo_objective_seconds{plan,source,target}`.
The registry is read at most every 30 seconds, however often Prometheus
scrapes. Replication actions appear in `harvester_ops_actions_total` as
`replication:<op>`, without the plan id.

**Where to run the console.** `check` adds a `console-placement` advice:
the console that follows and fails over a plan belongs on the backup site
or outside both sites, never only on the source site.

**Limits.** Longhorn v1 volumes only: VM disks (`rwx` + `migratable`) and
`rwo`; not Longhorn v2, encrypted volumes or `rwx` non-migratable volumes
(refused by the check). Block-mode disks were verified; a filesystem-mode
PVC is not refused but was not verified. Both clusters must
already use the same backup target. Each disk is backed up for itself:
there is no atomic snapshot of several volumes, the barrier only narrows
the gap, and the skew is shown and checked at failover. A VM with a
container disk, host disk or empty disk is replicated without those disks
(reported). Returning to the first site (failback), drills and guest
freeze are not in this release (drill networks can already be mapped,
see below). A Longhorn backup is consistent
like after a power cut (the guest is not frozen). A standby volume takes
its room on the target from the protection on, not only on the failover
day. An activation is definitive: to protect again, the standby volume is
recreated and everything is copied again.

**What was verified for real** (harvlab, Harvester 1.8.2 / Longhorn
1.11.2, to harvlab2, Harvester 1.9.0 / Longhorn 1.12.1, 24/10/2026):
measure, protect (43 s for two VMs), follower for 35 minutes, planned
failover byte for byte, unplanned failover with the source unreachable and
skew refused then accepted, cancelled protect leaving nothing, failover
interrupted after activation then resumed, unprotect with decision 47,
backup deletion, follower supervision (takeover, kill -9, console stop).
Replayed on the same benches the same evening: an image disk without an
image mapping placed through the class mapping, `protect --retain` on a
protected plan and its cancel (eight signals at different steps, job and
plan row restored each time), a CPU and memory change raising
`plan-drift` and `carnet-stale` then protect rewriting the carnet (the
failed-over VM came up with the new size), no `rpo-drift` after a protect
that reused a 6-minute-old backup, the initial restore size equal to what
Longhorn restored (4 KiB apart on 348 MiB), the unplanned check with the
source lost (points, skew, catch-up pending), `point_at` in both modes and
`lost_after` for the unplanned one only, and `unprotect-delete-backups`
refused on a plan with an activated VM. On 24/10/2026 at night, decision
68 through a second console: a 2 GiB data disk (incompressible data), a
protect started from the console, the console stopped during the initial
restore (exit in 1 s instead of a rollback): plan still `protecting`, step
`initial-restore` recorded, standby volumes and job kept on both
clusters, Activity saying "interrupted by the console shutdown"; resume
from the restarted console reached `protected` with the same standby
volumes (same uids), the second time with 1.1 GiB of 2.0 GiB already
restored by Longhorn while the console was down, finished 11 s later. A
cancel from the dock during the initial restore still rolled everything
back.
Longhorn facts this relies on: a Backup's `backup-volume` label is the
volume name; recurring job labels are in `spec.labels` and
`status.labels`, never in `metadata.labels`; a snapshot or backup of a
detached volume first reports "waiting for the volume to be attached",
then is taken; after activation, Longhorn 1.12.1 no longer publishes the
applied backup, so the points read just before the activation are the
record (if Longhorn finishes a restore during the activation, the real
point is newer than the one reported: `lost_after` errs early, never
late). **Not verified**: request size through Rancher with large plans
(Rancher was unreachable), the reverse direction Longhorn 1.12 to 1.11
through the product (verified by hand on the design bench only), backups
in error, live migration during protection, a forced unplanned failover on
a reachable source, a backup in flight during an unplanned catch-up, a
target BackupVolume deleted during a pass, SIGTERM during a slow kubectl,
nodes suspended during a failover, a graceful shutdown of the target
(harvlab2) during protection, a console stop during a measure or an
unprotect (covered by tests only), a filesystem-mode PVC, and the check refusals for capacity, a taken volume
name and a taken MAC. The dry unplanned check judges `caught-up` against
the backups the target sees at that moment, which may lag the source by 1
to 4 minutes; the real failover resyncs first.

### Recovery options: waves, hooks, size, network data, per-disk class

A plan also carries a **recovery** block, set at creation or changed later
(`recovery` in the console, `--spec FILE` on the command line), plus two
more mapping kinds. What was run for real on the benches is listed at the
end of the Disaster Recovery screens section.

**Per-disk storage class** (`disk_classes`, `{"ns/vm/disk": "class"}`,
disk = the KubeVirt disk name). It wins over the image and storage class
mappings for that disk. A class missing on the target blocks the check
(`storage-class-unmapped`, with the `disk` fact). A disk with its own class
does not get the target image annotation (the image would point to
another class). It changes what protect creates, so it can change only on
a draft plan.

**Drill networks** (`drill_networks`, `{"ns/net": "ns/net"}`) are stored
and checked like the network mappings. Drills come in a later release.

**Waves** (at most 10): `{"name", "vms": ["ns/name", ...], "gate": {"kind",
"seconds"}}`. After the activation, the failover brings the VMs up wave by
wave. A VM listed in no wave goes in an implicit last wave. Each wave
passes a gate before the next one starts: `running` (default, the VMs
run), `agent` (the guest agent answers, VMI condition `AgentConnected`,
for at most `seconds`, 300 by default, 10 to 3600) or `delay` (`seconds`
after the VMs run, 1 to 3600). An `agent` gate not met in time warns
(`wave-gate-timeout`) and the failover goes on. A VM left stopped
(`start: stopped`) does not wait for any gate. A VM listed twice is
refused. A selector plan may list VMs that do not exist yet. When only
part of a plan fails over, a wave without any of its VMs is skipped, with
its hooks. The journal gets `wave-start`, `wave-passed` or
`wave-gate-timeout` (step `wave`) for each wave.

**HTTP hooks** (at most 20): `{"name", "at", "method", "url", "headers",
"secret_headers", "body", "timeout_s"}`. `at` is `start` (after the
activation, before the first wave), `wave:<n>` (after wave n passed its
gate; n can be the implicit last wave) or `end`. The method is GET, POST
(default), PUT, PATCH or DELETE; the body is at most 16 KiB; the timeout
is 1 to 60 s (15 by default) for the whole call, not for each read, so that a console stop reaches the next safe
point well within its stop budget. The URL is `http://` or `https://`,
without credentials: they go in `secret_headers`.

Every call goes through the same SSRF guard as the ISO download: the name
is resolved once and the connection goes to the checked address; loopback,
link-local, private, CGNAT, multicast and reserved addresses are refused
unless allowed in `config.yaml` by `replication.hooks.allow_private` (a
list of CIDR, like `iso_fetch.allow_private`); cloud metadata addresses
stay refused even when allowed. Hook targets are often internal (a DNS
API, a load balancer): list their networks there. A redirect is never
followed (the call fails with the reason and the masked target), so a secret header never
reaches another address. The address is also checked when the plan is
created or changed: an internal address answers 400 `hook-address` at
once (a name that does not resolve yet is checked again at the call). A hook that fails (refused, timed
out, status 400 or more) warns (`hook-failed`) and the failover goes on: the
activation is definitive. Each call writes its status and duration to the
journal (step `hook`, `hook-ok` or `hook-failed`), never a header value nor
the response body. A failover resumed after an interruption does not call
again a hook it already called. `hook test` calls one hook at once.

**Secret headers** are stored in `replication.db` and shown as `********`
everywhere else: the plan read by the console, `plan show --json`, `plan
create` and `plan set` outputs, the journal and Activity. Sending
`********` back on a change keeps the stored value of that header, only
when the hook keeps its name, its method and its exact stored URL (scheme,
host, port, path and query). Otherwise the change is refused with
`secret-missing` ("the address changed" or "the method changed, type the
secret header values again"), so an operator can neither send a stored
secret elsewhere nor make another call with someone else's credential. A
`********` without a stored value (new or renamed hook) is refused the same
way. The URL is shown with its scheme, host, port and the first segment of
its path only, the same for every role: the rest of the path becomes
`/********` (a single segment becomes `/********`) and the query
`?********`, because incoming webhooks carry their token there
(`https://hooks.slack.com/services/T0/B0/XXX` is shown
`https://hooks.slack.com/services/********`). This holds in every read,
output, journal entry, Activity line and action label: sending that masked
URL back keeps the stored one; editing it means typing the full URL
again. They never travel on a
command line: the console passes them to the script in its private spec
file.

**Size at the backup site** (`resize`, `{"ns/vm": {"cpu": 1..256,
"memory": "<n>Mi|<n>Gi"}}`). The target VM is written the way Harvester
writes it: CPUs in `domain.cpu.cores` and `resources.limits.cpu`, memory
in `resources.limits.memory`, the source `requests` removed (the target's
VM mutator computes them from its overcommit setting) and
`domain.memory.guest` keeping the source gap between limit and guest (or
the `harvesterhci.io/reservedMemory` annotation). A VM with CPU and memory
hotplug counts its CPUs in `sockets` and keeps the memory in
`memory.guest` (this case was not tried on a cluster).

**Network data** (`network_data`, `{"ns/vm": "<cloud-init network-config,
16 KiB at most>"}`) needs `cloud_init: rerun`. The cloud-init volume of the
target VM (NoCloud or ConfigDrive) carries it inline (`networkData`) and
loses its network data secret reference; a VM without a cloud-init volume
gets a NoCloud one.

**Auto protect** (`auto_protect`, true or false) is stored for selector
plans; the console side of it is described with the follower.

**Changing them.** `PATCH .../settings` and `plan set` change `recovery`
(each given key replaces the stored one), `cloud_init`, `mac` and `start`
in every state except `failing_over`, the `networks` and `drill_networks`
mappings in the same states, and the other mappings on a draft plan only
(otherwise `state-forbids`). Size, network data, cloud-init, MAC, start
and the network mapping change the recovery carnet. What counts is the
value: sending the same values again, changing only hooks, waves or the
degraded standby acknowledgement, or going back to the protected values
(Undo) marks nothing. On a protected plan whose carnet value really
changed, the answer says `protect_needed: true`, and the next protect
rewrites the carnet. Until then the plan keeps the changed keys (`carnet_stale` in
`GET /api/replication/plans/<id>`), the follower also flags each VM whose
carnet differs from what protect would write today, and both show as the
`carnet-stale` alert. A failover then refuses to start (`carnet-stale`
finding, blocking, naming the changed keys and the VMs) unless it is told
to use the previous settings: `accept_stale_carnet: true` in the console,
`--accept-stale-carnet` on the command line (the finding becomes a
warning). A successful protect clears the mark. A failover interrupted
before any volume was activated checks again when it is finished: if the
settings went stale meanwhile (seen by the follower, or a failover started
under 1.99), `resume P --accept-stale-carnet` finishes it with the previous
settings, and so does `failover P --accept-stale-carnet` with the same VMs
(it takes over the open run). Neither flag is accepted for another
interrupted command (`bad-option`).

**Standby replicas.** At protect, a target class that asks for more
replicas (`numberOfReplicas` of the StorageClass, 3 when absent, as
Longhorn) than the target has schedulable Longhorn nodes blocks the check
(`standby-replicas-exceed-nodes`, with the classes that fit in `suggest`):
every standby volume would stay degraded and the `standby-degraded` alert
would never clear. A degraded standby can be a deliberate choice (a
single-node backup site): the recovery key `accept_degraded_standby: true`
(the "Accept degraded standby volumes" checkbox of the Settings tab) turns
the finding into a warning, for every later protect. On the command line,
`protect P --accept-degraded-standby` and `resume P
--accept-degraded-standby` accept it for that run only. The refusal says
this in a sentence (console in five languages, command line and journal in
English). Behaviour change from 1.99.0, where it was a warning: a protect
interrupted under 1.99 on such a class is refused on resume until one of
these is given.

**Dry run.** `failover --dry-run` (and `check --phase failover`) lists the
waves (`index`, `name`, `vms`, `gate`, `implicit` for the last one) and the
hooks (`name`, `at`, `method`, `url`) without calling anything. A real
failover reports the calls in `hook_results`.

**Candidates.** `candidates --cluster C [--namespace NS [--selector
k=v]] --json`, and `GET /api/replication/candidates/<cluster>` in the
console (viewer, with the person's kubeconfig), list the VMs of a source
cluster a plan can protect: CPU, memory, networks, cloud-init kind, labels,
running or not, and per disk the claim, size, used size, storage class,
image and whether it is eligible. Reasons: `not-longhorn`, `longhorn-v2`,
`encrypted`, `rwx-not-migratable`, `containerDisk`, `hostDisk`,
`emptyDisk`, `no-disk`. A disk the replication does not copy (container
disk) is listed as not eligible without making the VM not eligible.
`plans` lists the plans already holding the VM (any state except
`unprotected`).

The operator procedure (first protection, failover, unprotect) is in
[operating-procedure.md](operating-procedure.md#12-disaster-recovery-asynchronous-replication).

### Follow-up data, alerts, notifications and link tests

These are the reads and settings behind the replication screens. The
console and the command line call the same functions, so they show the
same objects.

**Plan rows.** Each plan row (`GET /api/replication/plans`, the `row` of a
plan, `plan list --json`, `plan show --json`) also carries `transfer` (the
last pass of any VM: date, bytes sent, upload and apply throughput; bytes
and passes over the last 24 hours), `pending_vms` (VMs of a selector plan
that carry the label but are not protected yet, as `ns/name`), `alerts`
(the number of active alerts of the plan) and `reach` (whether the
follower last read the source and the target: `true`, `false`, or `null`
when never read; the worst value over the plan's VMs, with the date of the
latest reading).

**Chart series.** `GET /api/replication/plans/<id>/series?range=1h|24h|7d|30d`
(optional `resource=<uid>`) groups the per-pass statistics in buckets of
60 s, 600 s, 3600 s and 21600 s: the worst RPO held and backlog, the mean
throughputs (weighted by passes for hourly rows), the bytes sent and the
number of passes. Empty buckets are left out.

**Selector plans.** At each spec reading (every 10 minutes by default,
`follow_spec`), the follower lists the source VMs of the selector
namespace. A VM that carries the label and is not in the plan is written
once to the journal (`selector-new-vm`, warning) and kept in the plan's
`pending_vms` until it is protected or loses the label. A VM of the plan
that lost the label is written once (`selector-vm-left`, information): it
stays protected until unprotect. A follower restart writes neither again.
The follower never protects anything.

**Automatic protection.** With the plan option `auto_protect: true` (stored
by the plan settings), a protected selector plan with pending VMs and no
command running gets a `protect` started by the console itself: a tracked
action `replication:<plan>:protect`, author `console`, run with the
console's own kubeconfigs, at most once every 10 minutes per plan. Only
the console that holds the follower lock does this. A protect started this
way that fails (a labelled VM that cannot be protected: disk class missing
on the target, encrypted volume, container disk only...) is not started
again at each round: the wait doubles at each failure (10 min, 20 min, 40
min...) up to 6 hours, and one journal event `auto-protect-failed` (warning,
also sent to the notifications) is written for the whole series, with the
active alert of the same name. The series starts again when the pending
VMs or the plan change, and a successful protect clears it. The state lives
in `replication.db`, so a console restart does not start it again at
once. `auto_protect: true` is refused on a plan that lists its VMs (it has
no new VM to protect). Kill switch, read
again every minute: `replication: {auto_protect: false}` in `config.yaml`.

**Active alerts.** `GET /api/replication/alerts?host=<cluster>` and
`harvester-replication alerts [--host H] --json` compute the alerts from
the present state, errors first: `rpo-exceeded`, `disk-never-backs-up`,
`standby-degraded`, `plan-drift`, `selector-new-vm`, `carnet-stale`,
`auto-protect-failed` (warnings),
`source-unreachable`, `backup-error`, `plan-error` (plan in `error`) and
`source-vm-running-after-failover` (errors). The last one comes from a
follower health flag: after a failover, the follower watches the source VM
and flags it as long as it runs again. `since` is the date of the latest
journal event of that kind (or the date a pending VM was first seen).
`host` keeps the plans where that cluster is source or target. Filing a
protected VM in a folder, moving it to another folder or renaming its
folder raises neither `plan-drift` nor `carnet-stale`: the folder
annotation is not a recovery setting.

**External notifications.** Matrix (client-server API, a room id and an
access token), Slack (incoming webhook), a generic JSON webhook (plain
headers and secret headers) and e-mail (SMTP with STARTTLS or implicit TLS
on port 465, optional login; a password needs one of them, so it is never
sent in clear, `implicit_tls` in the settings). The settings live in `replication.db`: `enabled`, `min_level`
(`warn` or `error`), `codes` (`null` for every alert code above plus the
failover results `failed-over` and `interrupted` and the return under the
objective `rpo-recovered`), and the channels. `failed-over` and
`rpo-recovered` are sent whatever `min_level`, when selected. The console
follower sends them: at each round, the new journal events that pass the
filter are grouped into one message per channel, sent from a background
thread (10 s per call, 3 tries), so a slow mail server never delays the
follower. The journal position moves on once a batch is done; a channel
that failed three times is written to the journal (`notify-failed`). A
batch in flight when the follower stops is sent again at its restart. The
first round after an upgrade starts at the end of the journal (nothing old
is sent). A shell follower sends only with `follow --all --notify`.
Secrets (Matrix token, Slack URL, secret header values, mail password) are
shown as `********` on every read (API, command line output, journal,
Activity), and a webhook URL masked as for hooks (first path segment
only, `?********` for the query). Writing `********` back
keeps the stored value, so a screen can send the settings it read, but only
towards the same server: a Matrix token is kept only when the homeserver
keeps its scheme, host and port, webhook secret headers only for the same
exact URL (path and query included), a mail password only for the same SMTP host and port
(`secret-missing` otherwise). Every call goes through the SSRF guard
(internal addresses refused unless allowed by
`replication.notifications.allow_private`, redirects never followed, the
SMTP server checked the same way); a refusal is not retried. The addresses
are also checked when the settings are saved (`notify-address`). The settings reach the command line through a
private file (`notify set --spec FILE`), never through its arguments.

**Links between clusters.** `GET /api/replication/links` and `link list
--json` give one entry per source and target pair that has a plan or a
test: its plans, the passive figures from the plans' passes (last upload
and apply throughput, medians and totals over 24 hours, an hourly series)
and the last active test. The active test (`POST
/api/replication/links/test`, `link test --from A --to B --size-mib N`,
64 to 4096 MiB, 512 by default) measures what replication really uses: a
temporary pod on the source writes N MiB of random data to the shared NFS
backup target, then a pod on the target reads it back and deletes it. The
durations come from the pods' logs. Both pods use the cluster's own
longhorn-manager image (already on every node, nothing to pull, airgap
safe) and run in `longhorn-system`. Pods and file are always removed, on
error, on cancel and at a console shutdown; a file whose removal is not
confirmed is removed by a cleanup pod, and the result says so if even
that fails. The test is refused with `backup-target-differs` when the two
clusters do not use the same backup target, and `not-supported` for a
target other than NFS. It runs with the person's kubeconfigs for both
clusters, as a tracked action, one at a time per pair, and its result is
kept (table `link_tests`). The read pod also removes the test directory
(`harvester-ops-linktest/`) from the share, unless another test still has
its file there. Verified for real on 24-25/10/2026 between harvlab
(Harvester 1.8.2) and harvlab2 (1.9.0) over the bench NFS share: 256 MiB
written at 99 MiB/s, read at 103 MiB/s, pods removed.

**Roles** for these routes: every read is viewer, except the notification
settings (operator, even masked: they say where alerts go). Changing them
and sending a test message need admin. A link test needs operator.

API: reads `GET /api/replication/plans?side=any|source|target&host=`,
`GET /api/replication/plans/<id>` (plan, row, status, volumes, last runs,
lock, lease, `carnet_stale`), `GET /api/replication/plans/<id>/stats?resource=&since=&limit=`,
`GET /api/replication/hosts/<harvester or kvm>/<host>/resources?side=` (2.0.0;
the former `GET /api/replication/hosts/<cluster>/resources` still answers for a
Harvester cluster; a KVM host answers an empty list with `available: false`),
`GET /api/replication/resources/<uid>/events?limit=&before=`,
`GET /api/replication/follower`,
`GET /api/replication/candidates/<cluster>?namespace=&selector=` (403
`source-denied`, 404 `unknown-cluster`),
`GET /api/replication/plans/<id>/events?limit=&before=&level=warn` (the
journal of the plan and of its VMs),
`GET /api/replication/plans/<id>/series?range=&resource=`,
`GET /api/replication/alerts?host=`, `GET /api/replication/links`,
`GET /api/replication/notify` (operator, secrets masked); writes (answer
`202 {action_id}`) `PUT /api/replication/notify` (admin),
`POST /api/replication/notify/test` (`{channel}`, admin),
`POST /api/replication/links/test` (`{from, to, size_mib}`),
`POST /api/replication/plans` (also `map_disk_class`, `map_drill_net` and
`recovery {waves, hooks, network_data, resize, auto_protect,
accept_degraded_standby}`; an internal hook address answers 400
`hook-address`),
`POST /api/replication/plans/<id>/check` (`{phase, force_unplanned}`),
`POST /api/replication/plans/<id>/measure` (`{op: start|stop, interval}`),
`POST /api/replication/plans/<id>/protect` (`{interval, retain, dry_run}`),
`POST /api/replication/plans/<id>/failover` (`{vms | all_vms, mode,
force_unplanned, accept_skew, accept_stale_carnet, dry_run, confirm}`,
admin),
`POST /api/replication/plans/<id>/resume`,
`POST /api/replication/plans/<id>/unprotect` (`{confirm, delete_backups}`),
`PATCH /api/replication/plans/<id>/settings` (`{rpo, paused, follow,
skew_tolerance, timeouts, recovery, mappings, cloud_init, mac, start}`;
`interval` and `retain` answer `not-settable`, a change the state does not
allow answers `state-forbids`, the answer adds `protect_needed: true` when
the carnet of a protected plan changes),
`POST /api/replication/plans/<id>/hooks/test` (`{name}`, operator),
`DELETE /api/replication/plans/<id>`. Each write runs the
command line with the person's own kubeconfigs (403 `target-denied` or
`source-denied` when the session cannot see a cluster, never the
console's).

Command line: `harvester-replication plan create|list|show|set|delete`,
`check P [--phase protect|failover|failover-unplanned]`, `measure
start|stop|report P`, `measure formula`, `protect P [--dry-run]
[--interval D] [--retain N] [--accept-degraded-standby]`, `follow (--plan P | --all) [--once]
[--take-over]`, `status [P] [--host H]`, `resources --host H [--side S]`,
`events (--resource UID | --plan P | --host H) [--before ID|DATE]`,
`failover P (--vm ns/name ... | --all-vms) [--unplanned]
[--force-unplanned] [--accept-skew] [--accept-stale-carnet] [--yes]
[--dry-run]`, `resume P [--accept-degraded-standby | --accept-stale-carnet]`,
`unprotect P --yes [--delete-backups]`, `hook test P --name N`,
`candidates --cluster C [--namespace NS [--selector k=v]]`, `alerts [--host
H]`, `notify show|set --spec FILE|test --channel ID`, `link list`, `link test
--from A --to B [--size-mib N]`. `plan create` also takes `--map-disk-class
ns/vm/disk=class` and `--map-drill-net S=D`; `plan set` takes
`--cloud-init`, `--mac` and `--start`; `recovery` and `mappings` objects
come only through `--spec FILE`. P is a plan id or name. Commands
that talk to clusters take `--from-kubeconfig`, `--to-kubeconfig` and
`--timeout NAME=S`; every command takes `--json`.

---

### Disaster Recovery screens

The console has a root menu group **Disaster Recovery** with two entries,
**Contracts** and **Links**, and a **Disaster Recovery** entry inside each
Harvester cluster's menu group. Since 2.0.0 they are entries of the side
menu, each with its address: **Disaster Recovery** (`#dr`) and **Links**
(`#dr/links`) at the root, and **Disaster Recovery** in the sub-menu of
every host (`#harvester/<c>/dr`; `#kvm/<h>/dr` says that replication of
KVM domains is not available yet). A contract has its own address,
`#dr/<id>`: it opens the contracts with the contract window on top, a
click on a contract writes it, closing the window gives back `#dr`, and F5
reopens it. From a host's Disaster Recovery the window opens over the host
page, which keeps its address. In the journal of a contract, the Activity
icon of an event leads to `#activity/action/<id>`: Activity filtered on
that action, its detail open. That filter is not saved: your own Activity
filters come back when you leave the address or change a filter. In
**Virtual machines**, a VM held by a
contract carries a **DR** badge that leads to the contract; it is read
again each time the view opens and every minute. The buttons follow the
actions the server gives with each contract row (role, allowed, reason):
**Resume command** appears only when the `resume` command has something to
finish, greyed with the role it needs (admin to finish a failover).
Every gesture runs the command line
`harvester-replication` as a tracked action (dock and Activity); the
screens never write by another path.

**Contracts.** All the contracts, as cards or as a table (the toggle is
kept per browser). Each contract shows: its state (the worst state of its
VMs when protected), a gauge of the RPO held against the objective (the
mark is the objective; the bar turns orange past 80 % and red past the
objective), the direction source -> recovery site with a dot per cluster
(green: it answers the follower, red: it does not, grey: not read yet),
the number of VMs and their states, the VMs that carry the label of a
rule but are not protected yet, the last event, and the last transfer
(data sent by the last pass, upload throughput to the backup target, apply
throughput on the recovery site, and the amount sent in 24 hours). A
search box and a state filter narrow the list. The active alerts are listed
on top. The **Notifications** button opens the external notification
settings (Matrix room, Slack incoming webhook, mail by SMTP or a generic
JSON webhook; an administrator edits them, secrets are never shown again,
a masked value kept as is keeps the stored secret; each channel has a
**Send a test** button).

**New contract window.** Five blocks on one page, each one says whether it
is ready, and nothing is written before **Create**:
1. *What and where*: name, source and recovery clusters, VMs chosen from a
   list (VMs that cannot be replicated are greyed with the reason), or by a
   label rule `key=value` in a namespace. With a rule, **Protect new VMs
   that get the label automatically** lets the console protect a VM that
   receives the label later (otherwise an alert waits for you).
2. *Objective*: RPO objective (5, 15, 60 minutes or any value), points
   kept, and the measurement phase. **Measure first** creates the contract
   and starts the measure; **Protect directly** creates and protects at
   once and shows a warning with the estimated interval, a reachable RPO
   that ignores the change rate, and the duration of the first full copy
   from the throughput known for the link.
3. *Mappings*: one line per network used by the chosen VMs. A network
   missing on the recovery site blocks the creation until it is mapped to
   an existing network or created there with **Create on the target**
   (name, VLAN and cluster network editable; it runs the usual network
   creation, admin). When the recovery site has no VM network at all, the
   list says **No VM network on <cluster>** and the line points to
   **Create on the target**. The management (pod) network is not offered:
   the engine maps a VM network only to another VM network of the recovery
   site (a NetworkAttachmentDefinition), and `check` refuses anything else.
   The **Drill network** column is stored for the drills
   to come. Storage is chosen **disk by disk**; the same class name is
   proposed when it exists on the recovery site. A class that asks for more
   replicas than the recovery site has schedulable nodes is marked
   *Degraded*: the window names it, offers **Use <class>** for a class that
   fits, or **Accept degraded standby volumes** (a deliberate choice, said
   in the tooltip); until one of them, Create stays locked. A namespace
   missing there is mapped to another one or created at the failover.
4. *Recovery*: start waves (drag the VMs from one wave to another, or use
   the menu on each VM; each wave has a gate: VMs running, guest agent
   connected within a delay, or running then a delay), cloud-init kept or
   rerun with a per-VM recovery network configuration, MAC addresses kept
   or new, CPU and memory per VM on the recovery site, VMs started or
   stopped after the failover, and annex HTTP actions (when, method, URL,
   headers, one secret header whose value is masked once kept, body,
   timeout). An annex action can be tried once the contract exists. A
   renamed action, or one whose URL or method changed, asks for its secret
   again; other secret headers set from the command line are kept.
5. *Summary and pre-checks*: your role, the source and recovery clusters
   readable with your rights, every mapping present, the measured
   throughput of the link; free space and the backup target are checked by
   the pre-check that runs before the protection. Then what still blocks,
   the equivalent command line (without secrets) and the create button.

**Contract window.** Opened from a card or a line, with the gestures the
contract allows (each greyed button says why: role, or backups in use):
Check, Measure, Stop measuring, Protect, Pause, Unpause, Resume command
(after an interruption) and Failover. Four tabs:
- *Overview*: RPO held, interval, next pass, passes waiting, skew, upload
  and apply throughput, data sent in 24 hours, one line per VM with its
  reasons, and the last failovers and unprotects;
- *Charts*: RPO held against the objective, upload and apply throughput,
  and data sent per period, over 24 hours by default, or 1 hour, 7 days, 30
  days (hover shows the values);
- *Journal*: every operation of the contract and of its VMs, newest first,
  warnings only on demand, linked to the Activity action;
- *Settings*: objective, skew tolerance, follower and pause (hot), the
  interval and retention (applied by protecting again), the recovery block
  of the creation window (saved for the next failover; a protected contract
  rewrites its carnets at the next protect), and the danger zone (unprotect,
  unprotect and delete the backups, delete the contract, each with the
  contract name typed). A saved change offers **Undo**, which sends the
  previous values back as a new tracked action; pause and unpause do too.
  Undo sends the exact previous values (an objective of 90 s comes back as
  90 s, not rounded to minutes); a change that touched a hook secret or a
  hidden URL offers no Undo and says why. While the recovery settings are
  newer than the last protect, the Overview shows a banner naming them,
  with **Protect again**.

**Failover window.** Admin only: for another role it opens read only and
says why. It lists the steps of the chosen mode (planned: pause the
follower, stop the source VMs, fence, final backup, apply, activation as
the point of no return, objects, waves, annex actions; unplanned: last
read of the backup target, catch-up, points and skew, activation, objects,
waves, annex actions, late fence), what may be lost, and pre-checks: role,
state of the contract, reachability of both clusters, and a dry run started
on opening. When the recovery settings changed since the last protect, the
window names them and offers **Protect again first** (then the dry run runs
again) or **Fail over with the previous settings** (explicit choice); the
button stays locked until one of them. The VMs can be restricted, and the
button unlocks once the contract name is typed.

**Links.** One block per pair of clusters with a contract or a test: the
two legs source -> backup target -> recovery site with the median
throughput of the real backups over 24 hours (the slower leg is marked),
the last pass, a 24-hour curve per leg, and the **active test**: a
temporary pod writes random data (256 MiB to 2 GiB) to the NFS backup
target from the source and a pod reads it back from the recovery site,
both removed afterwards (operator). A pair without a contract can be
tested before creating one.

**Disaster Recovery of a cluster.** The contracts where this cluster is
the source or the recovery site, with a badge for its role and a filter
(all, as source, as recovery site), and the list of its VMs held by a
contract.

**Alerts.** Objective exceeded, a disk that never backs up, a source VM
running again after a failover, a backup in error, a degraded standby
volume, an unreachable source, a VM spec changed, a contract in error, a
new VM matching a rule, recovery settings newer than the last protect, an
automatic protection that failed. They show as a badge on the Disaster Recovery menu
entries (root and current cluster) and, since 2.0.0, on the line of every
Harvester host of the side menu (an alert counts for its source and for
its recovery site; the badge leads to that host's Disaster Recovery), in the **Events** block of the host's
Overview (group Disaster Recovery, also when the cluster does not answer),
and are sent to the configured notifications.

Not in this release: drills (the drill network column is only stored).

**Verified for real** on 25/10/2026, harvlab (Harvester 1.8.2) to
harvlab2 (1.9.0, one node), through a console of this release, with a
local HTTP receiver on the console host:
- hooks: the four kinds of call (POST with a secret header and a body, PUT,
  GET) reached the receiver at `start`, after wave 1 and at `end` of a real
  failover; a hook answering a redirect failed with the reason and the
  redirect target received nothing; a loopback, metadata or private
  address was refused at save (`hook-address`) outside the allowlist; a
  masked secret sent with another host was refused (`secret-missing`); the
  URL query never appeared in outputs, the journal or `actions.db`;
- notifications: a webhook channel received the test message and the
  follower's own messages (`selector-new-vm`, `auto-protect-failed`); a
  redirecting channel failed once without retry; a loopback SMTP host and a
  password without TLS were refused at save;
- automatic protection: a newly labelled VM was protected by the console on
  its own; a labelled VM whose disk class is missing on the target failed,
  waited 10 then 20 minutes, with a single journal event and alert; removing
  the label ended the series;
- recovery: wave 1 waited for the guest agent (openSUSE Leap 15.6 with
  qemu-guest-agent, 22 s), CPU and memory were 2 vCPU / 2 GiB on the
  recovery site (guest topology read back), the network data was applied by
  the rerun cloud-init (the extra address seen in the guest by the agent);
- standby replicas: the creation window marked `harvester-longhorn` (3
  replicas, one node) and **Use harv-rep1** fixed it;
- stale settings: a resize changed on the protected plan blocked the
  failover dry run (`carnet-stale`, keys and VM named), the acknowledgement
  turned it into a warning, protect cleared it; the banner and the failover
  window showed it;
- link test: 64 MiB at 97 / 103 MiB/s, and the test directory was gone from
  the share afterwards.

Not verified on a cluster: notifications to a real Matrix room, Slack or a
mail server (unit-tested against local servers), CPU and memory hotplug at
recovery, the resume of a failover interrupted with the stale settings
acknowledgement, and drag and drop with a real mouse (end-to-end tests
only). The second review fixes (stale mark judged on values, URL path
masking, stored secret kept only for the same request, `--accept-degraded-standby`
and the resume flags) are covered by unit and end-to-end tests, not run on a
cluster.

## 12. Secret store (OpenBao, CLI + console)

### Secrets in OpenBao, class by class (2.9.0)

The console can keep its secrets in OpenBao instead of local files: mode A
(your OpenBao or a compatible Vault, AppRole login, wrapped `secret_id`) or
mode B1 (OpenBao of the SUSE Application Collection in a container next to
the console, static unseal key, declarative initialization, snapshots).
Classes `kubeconfig`, `ssh-cluster`, `ssh-kvm`, `rancher-oidc`,
`replication-notify`, `replication-hook`, `tf-kvm` move one by one and come
back the same way; the secrets of a running deployment plan stay in OpenBao
until the run ends.

| Function | Console | CLI |
|---|---|---|
| Activation assistant (commands and policy of mode A, B1 bundle), checks | Settings > Secret store > Enable | `harvester-secrets assistant`, `check`, `enable` |
| Move a class, come back, confirm the originals | Classes tab | `migrate`, `confirm` |
| Status, cache, outage test, banner | Status tab, banner | `status`, `outage-test` |
| Versions of a secret (author, action), rollback | Versions tab | `versions`, `rollback` |
| Rotation: `secret_id`, B1 unseal key, KVM SSH keys, transit keys | Rotation tab | `rotate` |
| B1 snapshots: schedule, take, restore with preflight and allowlist review | Snapshots tab, Disaster Recovery overview | `snapshot`, `snapshots`, `restore` |
| Offline copy of the B1 unseal key | Status tab | `offline-copy export / done / ack` |
| OpenTofu states encrypted by transit | Terraform declarations (badge, Put back in clear) | `tf-encryption`, `tf-keys`, `tf-entity-remove` |
| B1 bundle and image upgrade | - | `bundle`, `upgrade-b1` |

Everything is described in [secrets.md](secrets.md), with the limits and
what was not verified.

### Per-person OpenBao tokens and External Secrets Operator (2.10.0)

A person signed in through Rancher single sign-on reads and writes the
personal classes (`ssh-cluster`, `ssh-kvm`, `tf-kvm`, write-only `eso`)
with their own OpenBao token: OpenBao judges and its audit log names the
person (entity, `sub`, `name`). Local accounts, direct sign-in, background
tasks and the command line keep the service identity. Child clusters can
get External Secrets Operator: one store per enabled team namespace, values
kept in OpenBao and synced into their Secrets, rotation followed by itself,
removal without losing the Secrets.

| Function | Console | CLI |
|---|---|---|
| Personal tokens: set up a Rancher (agent in B1, commands in mode A), five checks with a real login, activate, turn off, remove | Settings > Secret store > Personal tokens | `harvester-secrets person-token assistant`, `check`, `enable`, `disable [--remove]` |
| Internal groups, reading only through groups, entities seen | Personal tokens tab | `person-token groups` |
| Rancher signing keys (static keys in mode A): compare, update, confirm | Personal tokens tab, banner | `person-token keys` |
| Mark "personal token / service / late service" on actions | Activity | - |
| External Secrets on a child cluster: set up, enable namespaces, state of the ExternalSecret objects, write a value with your token, update keys, remove | Cluster API > External Secrets tab; option at creation; plan option `external_secrets` | `harvester-capi eso-deploy`, `eso-status`, `eso-remove`; `harvester-secrets eso` |
| B1 ESO listener (second TLS listener, own CA) | Settings > Secret store > External Secrets card | `harvester-secrets eso listener` |

Details, limits and what was not verified: [secrets.md](secrets.md#per-person-tokens-2100).

## 13. Reports: VM audits (console + CLI, 2.11.0)

A read-only audit of the VMs of one or several clusters by
harvester-reports (embedded, pinned wheel: 0.8.0 since 2.11.3, with host analysis), kept as one
combined report: one part and counters per cluster, totals, and what could
not be read shown per cluster. 27 rules since 2.11.1, 18 in 2.11.0 (emulated
hardware, Windows settings, domain controllers, guest agent, drivers,
placement, network, migration, node overcommit; the three Prometheus rules
are not evaluable).

| Function | Console | CLI |
|---|---|---|
| Check before launch: reachable, rights per kind, rules not evaluable | Reports > New report (no action) | `harvester-audit check` |
| Audit of 1 to 20 clusters with the rights of the person, tracked action, cancel from the dock | Reports > New report > Run | `harvester-audit run --cluster ... [--kubeconfig ...]` |
| Audit of a Harvester support bundle, offline | - | `harvester-audit run --bundle FILE --cluster-name NAME` |
| Live audit with the host files of a support bundle (2.11.3) | - | `harvester-audit run --cluster NAME --bundle FILE` |
| Read a report (isolated frame, no script), counters per cluster | Reports > report | `harvester-audit export` |
| Download HTML, JSON, VMs, findings, Drivers (2.11.2) and Hosts (2.11.3) CSV (column `cluster`) | report page | `export --file ...`, `run --out DIR` |
| List, filter by set of clusters | Reports | `harvester-audit list [--scope]` |
| Delete (administrators, tracked action) | report page | `harvester-audit delete` |
| Retention (20 per set of clusters and author, 200 in total), limits, thresholds | `<state>/reports-settings.json`, `<state>/reports-config.yaml` (no restart) | same files |

A report is visible to its author and to administrators only. Details,
rights, error codes and settings: [reports.md](reports.md).

## What needs what

| You want… | You need |
|---|---|
| Just safe shutdown/startup | CLI scripts only (no UI, no podman) |
| A dashboard + VM management | Web console |
| Provision downstream clusters | Web console + a CAPHV airgap bundle |
| Child clusters that get their images and charts without Internet | Web console + an artefact package built by `harvester-artefacts pack` on a connected machine, and a bootstrap registry (shipped) or a registry of your own |
| Terraform-managed VMs | Web console + the Terraform provider binary |
| Fully offline operation | The tarball: bundled wheels + OCI image |
| KVM hosts and their VMs | Web console or `bin/harvester-kvm.py`, and SSH access by key to an account in the `libvirt` group of each host |
| Standby copies of VMs on a second cluster | `bin/harvester-replication.py` (or the console routes), two Harvester clusters sharing one backup target |
| A read-only audit of the VMs of several clusters | Web console or `harvester-audit` (the embedded harvester-reports wheel), read access to the clusters |
| Secrets out of the state directory | Mode A: an OpenBao or Vault server; mode B1: the OpenBao bundle built with an Application Collection service account (Rancher Prime) |

See [architecture.md](architecture.md) for how the surfaces sit on top of
the shared engine, and [install.md](install.md) to get started.
