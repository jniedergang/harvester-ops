# Reports: VM audits of one or several clusters

Since 2.11.0 the console has a top-level **Reports** section, between
Migrations and Shared resources. It runs a read-only audit of the VMs of one
or several clusters with the public tool
[harvester-reports](https://github.com/jniedergang/harvester-reports)
(0.8.0 since 2.11.3, 0.7.0 in 2.11.2, 0.3.0 in 2.11.1, 0.2.0 in 2.11.0), and keeps the result as one combined report: one part per cluster,
counters per cluster and in total, and the clusters that could not be fully
read shown as such, never counted as compliant.

The audit checks 27 rules: emulated hardware (network card, disk bus),
Windows settings (Hyper-V enlightenments, timers), domain controllers
(sizing, anti-affinity), guest agent, drivers, large VM placement, network
(single queue, interface of a network attachment), migration bandwidth,
node overcommit, and three rules measured by Prometheus. Since 2.11.1
(harvester-reports 0.3.0), nine more: `WIN-VBS-NESTED` (Windows 11 / Server
2025 that may run VBS nested), `DC-RESTORE-ROLLBACK` (domain controller
restored from a VM snapshot or backup), `WIN-SHUTDOWN-GRACE` (Windows
shutdown grace period), `WIN-RESERVED-MEMORY` (Windows VM above 8 GiB with
little reserved memory), `MIGRATION-SINGLE-STREAM` (large VM migrated over
one stream), `MIGRATION-NETWORK` (no dedicated migration network),
`PANIC-DEVICE` (Hyper-V panic device), `DISK-CACHE-POLICY` (risky disk cache
or error policy) and `INVTSC-WINDOWS` (invariant TSC on Windows).

Since 2.11.2 (harvester-reports 0.7.0) the audit checks 53 rules. The new
ones cover live migration and availability (`VM-NOT-MIGRATABLE`,
`VM-MIGRATION-TARGETS`, `CPU-MODEL-NOT-PORTABLE`, `EVICTION-STRATEGY-NONE`,
`CLUSTER-N1-HEADROOM`, `VMI-PAUSED-OR-ERROR`, `MIGRATION-FAILURE-HISTORY`,
`UPGRADE-MIGRATION-FAILURE-POLICY`, `VMI-OUTDATED-LAUNCHER`,
`VM-RESTART-REQUIRED`), Windows and SQL Server (`WIN-MEMORY-HOTPLUG-NO-DRIVER`,
`WIN-SQL-SOCKET-LIMIT`, `WIN-SQL-64LP-NUMA`, `WIN-TPM-NOT-PERSISTENT`,
`WIN-LEFTOVER-DEVICES`, `WIN-CLOCK-UTC`), storage and backups
(`BACKUP-COVERAGE`, `SNAPSHOT-ACCUMULATION`, `LONGHORN-REDUNDANCY`,
`NO-STORAGE-NETWORK`, `DISK-FILESYSTEM-MODE`), the cluster
(`NET-MTU-CONSISTENCY`, `RUNSTRATEGY-HA-GAP`, `CLUSTER-RESILIENCE-SETTINGS`,
`NODE-HYGIENE`) and guest drivers (`DRIVER-NOT-WHQL`). They read more kinds
of objects: re-apply the RBAC of the audit account after each upgrade of
harvester-reports (see [Rights](#rights-what-a-reader-sees)).

Since 2.11.3 (harvester-reports 0.8.0) the audit also analyses the hosts:
76 rules, 23 of them about the nodes. They cover overallocation
(`HOST-CPU-OVERCOMMIT`, `HOST-MEM-OVERCOMMIT`, `HOST-RESERVED-LOW`,
`HOST-NUMA-FIT`), storage (`HOST-ISCSI-INITIATOR-DUP`, `HOST-ISCSI-PATHS`,
`HOST-MULTIPATH-PROFILE` with the values published by Pure Storage,
`HOST-VENDOR-RULES-MISSING`, `HOST-DISK-ERRORS`, `HOST-DISK-SCHEDULER`,
`LONGHORN-DISK-PRESSURE`), network (`HOST-MTU`, `HOST-LINK`,
`HOST-BOND-DEGRADED`, `HOST-NIC-ERRORS`), homogeneity (`HOST-CPU-MISMATCH`,
`HOST-VERSION-SKEW`), tuning (`HOST-CLOCKSOURCE`, `HOST-POWER-PROFILE`,
`HOST-THP-HUGEPAGES`, `HOST-SWAP`, `HOST-KERNEL-ERRORS`) and time
(`HOST-NTP`). `NODE-HYGIENE` no longer reports kernel or OS differences
between nodes: `HOST-VERSION-SKEW` does, with one finding per host.

Each host datum comes from one of three sources: the Kubernetes API (nodes,
Longhorn nodes, VMs running on the node), the host files of a support bundle
(supportconfig, OEM files, kernel log), or the node-exporter metrics of
Prometheus. The console audits live clusters through the API only, without
a support bundle or a Prometheus address. So six host rules are evaluated
from the console: `HOST-CPU-OVERCOMMIT`, `HOST-MEM-OVERCOMMIT`,
`HOST-RESERVED-LOW`, `LONGHORN-DISK-PRESSURE`, `HOST-CPU-MISMATCH` and
`HOST-VERSION-SKEW`. The other seventeen are counted as not evaluable. The
network rules (`HOST-MTU`, `HOST-LINK`, `HOST-BOND-DEGRADED`,
`HOST-NIC-ERRORS`) need node-exporter metrics: without them they are not
evaluable, even from the command line with a bundle. To evaluate the rules
that read host files, add a support bundle to a live audit from the
[command line](#command-line). The analysis reads two more kinds: re-apply
the RBAC (see [Rights](#rights-what-a-reader-sees)).

Reports stored by earlier versions still open and download as before: they
have no host data, and their HTML page stays the one stored at the time.
Nothing is written on the clusters.

## Running an audit

1. **Reports > New report** opens a window with the clusters you can see.
   Check one or several (20 at most).
2. The console checks each checked cluster at once, without starting
   anything: reachable or not, what your rights let you read (**full
   rights**, **partial rights**, **unreachable**), and how many rules will
   not be evaluable. A partial or unreachable cluster can still be audited:
   the report will say what was not read. Since 2.11.2 each right is asked
   with a SelfSubjectAccessReview, as harvester-reports does: `kubectl auth
   can-i` answered "no" by mistake for the guest OS information on
   Kubernetes 1.36.
3. **Guest information** (checked by default) asks the guest agent of each
   running VM for its OS: one more request per running VM; uncheck it for a
   large fleet. **Label** is optional (80 characters), shown in the list.
   **Collect guest drivers (Windows)** (2.11.2, administrators only,
   unchecked by default) asks the guest agent of each running Windows VM
   for its PCI device drivers: see [Guest drivers](#guest-drivers).
4. **Run** starts a tracked action `report-run:<id>`: it appears in the
   dock and in Activity with one step per cluster (reading, collecting
   guest drivers when asked, building the model, running the rules, done). The clusters are read one after the
   other.

When the action ends, the report is in the list. Its state is
**Complete** (every cluster read without error), **Partial** (at least one
cluster with errors; the tooltip names them) or **Not read** (no cluster
could be read; the report is stored anyway and says why).

**Run again** opens the window with the same clusters checked.

## Reading a report

The page of a report shows who ran it, how the clusters were read (your
Rancher rights, your cluster identity, the console account, or the command
line), the counters per cluster and in total, the data not read on each
cluster, and the HTML report of harvester-reports in a frame.

The frame is isolated: no script runs in it (attribute `sandbox` without
`allow-scripts`, and a strict Content Security Policy on the page itself).
Since 2.11.2 the harvester-reports page has tabs, sorting, filters and a VM
side panel, all built by its script. In the console the script does not
run: every section (Summary, Findings, Virtual machines, Hosts since 2.11.3,
Guest drivers, Cluster, Collection) is shown one under the other, with the table of
contents at the top. Checked in Chromium and Firefox. The tabs and filters
work in the downloaded HTML. Documentation links open in a
new tab, without access to the console page.

Downloads: **HTML** (standalone page), **JSON** (full data, schema version
1 of harvester-reports), **VMs (CSV)** and **Findings (CSV)**, both with a
leading `cluster` column, and since 2.11.2 **Drivers (CSV)** (one line per
guest driver, the columns of a harvester-reports drivers CSV) and since
2.11.3 **Hosts (CSV)** (one line per host: capacity, reservations, versions
and the data read for it), each for a report that has the file.

## Rights: what a reader sees

The audit reads each cluster with **your** rights, like every read of the
console:

- signed in through Rancher: your Rancher session (the Rancher proxy of the
  cluster);
- local account with identity delegation (`roles.yaml`): the console
  kubeconfig impersonating your cluster identity (`as` / `as-groups`);
- otherwise: the console account.

harvester-reports lists each kind of object across all namespaces: VMs, VM
instances, VM instance migrations, the KubeVirt object, nodes, persistent
volume claims, storage classes, network attachment definitions, Harvester
settings and VM backups, VLAN configs, cluster networks and (2.11.3) VLAN
statuses, Longhorn volumes, settings and (2.11.3) nodes (optional: absent
Longhorn is not an error), and pods (only the `kubevirt.io=virt-launcher`
ones, reduced to their scheduling fields); plus `get` on the guest OS
information of each running VM. A refused list gives a partial read error
(`read_failed`, with its kind) and makes the rules that need it not
evaluable; they are never counted as compliant. The file
`examples/rbac-readonly.yaml` of the harvester-reports repository (version
0.8.0) grants exactly that, to a ServiceAccount, cluster-wide:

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

**Re-apply the RBAC on every harvester-reports upgrade.** A role set up for
an older version lacks the kinds added since: the check then says
**partial rights**, and the new rules are not evaluable. Take the file of
the version the console embeds (0.8.0 in 2.11.3: Longhorn nodes and VLAN
statuses are new). Without Longhorn nodes, `LONGHORN-DISK-PRESSURE` is not
evaluable.

A person
whose rights stop at some namespaces cannot list them across the cluster:
the check says **partial rights**, the report shows each refused list as a
`read_failed` error with its kind, and the rules that depend on it as not
evaluable. Nothing the person cannot list appears in the report. A
namespace filter is planned in harvester-reports itself.

With OpenBao, OpenBao first judges the read with the person's token (2.10.0),
then the audit gets the same shared kubeconfig copy as any reader: a 0600
file on tmpfs, served up to the cache period, erased once no action holds it
and when the console stops. `harvester-audit` receives its path through the
mapping file named by `HARVESTER_OPS_SECRET_FILES`. Details:
[secrets.md](secrets.md#cache-and-outages).

Rules **MET-CPU-THROTTLE**, **MET-VCPU-DELAY** and **MET-RX-DROPS** need
Prometheus. The console does not pass a Prometheus address, so they are
always counted as not evaluable. **DRIVER-NOT-WHQL** reads the driver
signature, which only a drivers CSV collected inside the guest carries: the
console does not take such a file, so it is not evaluable either.
**DRIVER-MIX** and **DRIVER-OUTDATED** are evaluable only when guest drivers
are collected. Since 2.11.3 the seventeen host rules that need the host
files of a support bundle or node-exporter metrics are always counted as
not evaluable too (see above).

## Guest drivers

**Collect guest drivers (Windows)** in the audit window (administrators
only; the server refuses it to anyone else with `admin-required`) maps to
`collect_guest_drivers` of harvester-reports. For each running Windows VM
with a connected guest agent, the tool runs one fixed, read-only libvirt
query (`virsh qemu-agent-command ... guest-get-devices`) in the compute
container of its virt-launcher pod. Nothing runs in the guest. It needs
`create` and `get` on `pods/exec` in the namespace of the VM, which
`examples/rbac-guest-drivers.yaml` grants through one RoleBinding per
namespace:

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
metadata: {name: harvester-reports-guest-drivers, namespace: default}  # one per VM namespace
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: harvester-reports-guest-drivers}
subjects:
- {kind: ServiceAccount, name: harvester-reports, namespace: default}
```

Kubernetes RBAC cannot restrict exec to one command: this right is wider
than what the tool uses. Remove the bindings after the audit, and re-apply
the file after each harvester-reports upgrade.

When the option is checked, the check asks the right in each namespace that
has VMs (SelfSubjectAccessReview, subresource `exec`) and shows **exec
granted**, **exec in n of m namespaces** or **exec refused**, with a
distinct warning for each case: `exec_forbidden` (refused everywhere),
`exec_partial` (granted in some namespaces only) and `exec_unknown` (the
VM namespaces could not be listed). Only the first 50 VM namespaces are
checked: beyond that, the state is at best **exec in n of m namespaces**,
never **exec granted** or **exec refused**. At launch the
same check runs again per cluster: refused everywhere, the drivers of that
cluster are not collected and the report carries `exec_forbidden`; granted
in part, the tool collects where it can and reports the other namespaces.
The report then has a **Guest drivers** section and a **Drivers (CSV)**
download. When only the harvester-reports 0.1.0 fallback is available (no
pinned wheel), an audit with the option is refused with that reason: the
fallback cannot collect guest drivers.

## Who sees and deletes reports

- A report is visible to its author and to administrators. For anyone else
  it does not exist (404): in the list, in the downloads and in Activity.
  A report reflects the rights of its author.
- Any signed-in person (viewer and above) may run an audit, one at a time
  (`report-running` otherwise), three at a time in the whole console
  (`reports-busy`). A person may cancel his or her own audit from the dock.
- Only administrators delete a report (tracked action
  `report-delete:<id>`).

A cancelled audit stores nothing; Activity keeps its log.

## Retention

The console keeps the **20 latest reports of each set of clusters per
author** (a daily audit of one cluster does not push out the monthly report
of the whole fleet), and **200 reports in total**. Beyond 200, the oldest
report of the most prolific author goes first. An audit run by a
non-administrator only ever removes that person's own reports (the total is
then exceeded and a warning is logged).

Reports live in `<state>/reports/ar-<12 hex>/` (`meta.json`, `report.json`,
`report.html`, `vms.csv`, `findings.csv`, `drivers.csv` since 2.11.2,
`hosts.csv` since 2.11.3, mode 0600, directory 0700). They
are written once and never rendered again: what was read stays what is
shown, even after an update of harvester-reports. A report over 64 MiB is
not stored (`report_too_large`).

## Settings (no restart)

`<state>/reports-settings.json`, read again at each launch:

| Key | Default | Bounds | Meaning |
|---|---|---|---|
| `retention_per_scope` | 20 | 1 to 100 | reports kept per set of clusters and author |
| `max_reports` | 200 | 20 to 1000 | reports kept in total |
| `max_running_per_person` | 1 | 1 to 3 | audits running per person |
| `max_running` | 3 | 1 to 10 | audits running in the console |
| `kubectl_timeout_s` | 60 | 10 to 300 | timeout of each kubectl call of the audit |
| `run_timeout_min` | 30 | 5 to 240 | the action is stopped beyond this |
| `guest_default` | true | | Guest information checked by default |

A value out of bounds, or of the wrong type, is ignored: the default is used
and a warning is logged. A cluster whose API server accepts connections but
never answers costs up to seventeen times `kubectl_timeout_s` (one per kind
of object read since 2.11.3): 17 minutes with the default.

Thresholds of the rules: `<state>/reports-config.yaml`, in the format of
harvester-reports (`--config`), read at each launch. An invalid file stops
the audit before any read (`config_invalid`). An unknown key is ignored and
shown once as a note step (`config`) of the action, not as an error.

## Known limits

harvester-reports runs `kubectl` with `PATH` and a temporary `HOME`
only. A kubeconfig that uses an exec credential plugin needing other
environment variables (cloud profile, token cache path...) cannot be
audited, and `HTTPS_PROXY` / `NO_PROXY` are not passed: a cluster reached
through a proxy cannot be audited either. The cluster is reported with a
read error; the other clusters of the report are not affected.

## Error codes

| Code | Meaning | What to do |
|---|---|---|
| `cluster_unreachable` | the API server did not answer within 2 s | check that the cluster is on and reachable |
| `cluster_not_visible` | unknown cluster, or hidden from you | ask an administrator |
| `kubeconfig_unavailable` | the kubeconfig could not be read (secret store?) | ask an administrator |
| `identity_unavailable` | your cluster identity could not be prepared | check the console's private directory |
| `read_failed` | a list was refused or failed (the kind is given) | check the rights of the account used |
| `read_timeout` | the cluster did not answer in time | check its load and the network |
| `guest_info_failed` | the guest agent of a VM did not answer | the VM is reported without its guest OS |
| `guest_drivers_failed` | the guest agent of a VM did not return its drivers | check the agent of that VM |
| `exec_forbidden` | `pods/exec` not granted: guest drivers not collected in that namespace | apply `examples/rbac-guest-drivers.yaml` there |
| `vm_parse_failed` | one VM could not be analysed | check its definition |
| `metrics_failed`, `metrics_timeout` | a Prometheus query failed | not used by the console in 2.11.0 |
| `bundle_no_yamls`, `bundle_file_unreadable` | unusable support bundle | produce a new bundle |
| `host_files_unreadable` | a node archive, supportconfig or kernel log of the bundle could not be read | the host rules that need it are not evaluable for that node |
| `host_files_unsafe` | an archive member with an absolute path or `..`, refused | produce a new bundle |
| `host_files_too_large` | a node archive or file above its size limit, skipped | produce a new bundle, or audit without it |
| `host_files_no_match` | no node of the cluster matches a host of the bundle | check that the bundle comes from this cluster |
| `kubectl_missing` | no kubectl where the audit runs (on a host: not in the `PATH` of the command) | install it in the image; on a host `sudo ./install.sh --install-kubectl` (into `/usr/local/bin`) |
| `config_invalid` | `reports-config.yaml` is invalid | correct it |
| `audit_crashed` | the library failed; a simplified report is stored | run again, read the console log |
| `run_timeout` | longer than `run_timeout_min` | audit fewer clusters at once |
| `report_too_large` | report over 64 MiB, not stored | audit fewer clusters at once |
| `partial_rights` | (check) some kinds cannot be read | re-apply `examples/rbac-readonly.yaml` of the embedded version |
| `check_timeout` | (check) no answer before the check's deadline | run the audit anyway |

The HTML report shows the message of each error, not its code; the console
page and the JSON give both.

## Command line

`harvester-audit` (in the image, and installed by `install.sh`) does the
same without the console and stores in the same place: its reports show up
in the section, author `cli:<user>`.

```
harvester-audit check  --cluster harv1 [--kubeconfig FILE] ... [--json] [--no-guest] [--guest-drivers]
harvester-audit run    --cluster harv1 [--kubeconfig FILE] --cluster harv2 ... \
                       [--no-guest] [--guest-drivers] [--config FILE] [--label TEXT] [--out DIR] [--no-store]
harvester-audit run    --bundle supportbundle.zip --cluster-name harv1
harvester-audit run    --cluster harv1 [--kubeconfig FILE] --bundle supportbundle.zip [--guest-drivers] ...
harvester-audit list   [--scope SCOPE] [--json]
harvester-audit export --id ar-... --file report.html|report.json|vms.csv|findings.csv|drivers.csv|hosts.csv --out FILE
harvester-audit delete --id ar-...
```

- `--kubeconfig` belongs to the `--cluster` before it; without it, the
  console kubeconfig of that cluster (`HARVESTER_OPS_CONFIG`). `KUBECONFIG`
  and `~/.kube` are never read.
- `--failed NAME=CODE` records a cluster as not read with a console code
  (the console uses it for a kubeconfig it could not resolve). It is
  refused with `--bundle` and for a name not given by `--cluster`.
- `--guest-drivers` collects the guest drivers (needs `pods/exec`; refused
  with a bundle alone).
- `--out DIR` also writes the files there (checked before any read);
  `--no-store` (with `--out`) keeps nothing in the state directory.
- `run --bundle` with `--cluster-name` audits a Harvester support bundle
  (zip or directory) offline.
- `run --cluster NAME --bundle FILE` (2.11.3) adds the host files of a
  support bundle to a live audit: the current state comes from the cluster,
  the supportconfig, OEM files and kernel log of each node from the bundle.
  Only one `--cluster` (a bundle belongs to one cluster), no
  `--cluster-name` (the cluster keeps its name) and no `--failed`; the
  bundle must exist and be readable (checked before any read). Run as
  root, the tool switches to the console account first: the bundle must
  then be readable by the `harvester-ops` group (for example
  `chgrp harvester-ops FILE; chmod g+r FILE`). The report records the
  source `live+bundle`. The host network rules still need node-exporter
  metrics. A bundle whose hosts match no node of the cluster gives
  `host_files_no_match`. The harvester-reports 0.1.0 fallback cannot do
  it: the audit is refused with that reason.
- Support bundles are audited from the command line only; the console
  audits live clusters only (no upload in the interface).
- The nodes of a bundle are read three at a time. Set
  `HARVESTER_REPORTS_NODE_WORKERS` in the environment of the command to
  change it (more memory, faster on large bundles). Run as root, the tool
  switches to the console account with a clean environment and this
  variable is not kept: run it as that account instead, with a `PATH`
  that has `/usr/local/bin` (the `secure_path` of sudo on SUSE leaves it
  out, and `harvester-audit` and kubectl are there),
  `sudo -u harvester-ops env PATH=/usr/local/bin:/usr/bin:/bin HARVESTER_REPORTS_NODE_WORKERS=N harvester-audit run ...`.
- Exit codes: 0 every cluster read without error; 3 report stored with at
  least one error; 1 nothing could be read (report stored anyway, except
  for invalid thresholds) or report not found; 2 invalid usage.

## Updating harvester-reports

The wheel is embedded in the package and pinned by its SHA-256 in
`scripts/embedded-providers.env` (`HARVESTER_REPORTS_VERSION`,
`HARVESTER_REPORTS_SHA256`) and in `web/requirements-embedded.txt` (the
line with `--hash`), and checked again at run time against the two
constants at the top of `bin/lib/audit_reports.py` (a wheel whose name or
sum differs is never imported). To move to a new version, change these four
values (version and sum in each file), then run
`./package.sh`: it downloads the wheel from the GitHub release (or takes
`HARVESTER_REPORTS_WHEEL=<file>`), checks the sum and refuses to build on
any mismatch. Nothing is downloaded when the console runs. See
[Install](install.md).
