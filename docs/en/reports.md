# Reports: VM audits of one or several clusters

Since 2.11.0 the console has a top-level **Reports** section, between
Migrations and Shared resources. It runs a read-only audit of the VMs of one
or several clusters with the public tool
[harvester-reports](https://github.com/jniedergang/harvester-reports)
(0.3.0 since 2.11.1, 0.2.0 in 2.11.0), and keeps the result as one combined report: one part per cluster,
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
or error policy) and `INVTSC-WINDOWS` (invariant TSC on Windows). Reports
stored by 2.11.0 still open and download as before. Nothing is written on
the clusters.

## Running an audit

1. **Reports > New report** opens a window with the clusters you can see.
   Check one or several (20 at most).
2. The console checks each checked cluster at once, without starting
   anything: reachable or not, what your rights let you list (**full
   rights**, **partial rights**, **unreachable**), and how many rules will
   not be evaluable. A partial or unreachable cluster can still be audited:
   the report will say what was not read.
3. **Guest information** (checked by default) asks the guest agent of each
   running VM for its OS: one more request per running VM; uncheck it for a
   large fleet. **Label** is optional (80 characters), shown in the list.
4. **Run** starts a tracked action `report-run:<id>`: it appears in the
   dock and in Activity with one step per cluster (reading, building the
   model, running the rules, done). The clusters are read one after the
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
The VM filter field of the harvester-reports page is therefore absent in
the console; it works in the downloaded HTML. Documentation links open in a
new tab, without access to the console page.

Downloads: **HTML** (standalone page), **JSON** (full data, schema version
1 of harvester-reports), **VMs (CSV)** and **Findings (CSV)**, both with a
leading `cluster` column.

## Rights: what a reader sees

The audit reads each cluster with **your** rights, like every read of the
console:

- signed in through Rancher: your Rancher session (the Rancher proxy of the
  cluster);
- local account with identity delegation (`roles.yaml`): the console
  kubeconfig impersonating your cluster identity (`as` / `as-groups`);
- otherwise: the console account.

harvester-reports lists each kind of object across all namespaces. A person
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
Prometheus. The console does not pass a Prometheus address in 2.11.0, so
they are always counted as not evaluable.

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
`report.html`, `vms.csv`, `findings.csv`, mode 0600, directory 0700). They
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
never answers costs up to six times `kubectl_timeout_s` (one per kind of
object read): 6 minutes with the default.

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
| `vm_parse_failed` | one VM could not be analysed | check its definition |
| `metrics_failed`, `metrics_timeout` | a Prometheus query failed | not used by the console in 2.11.0 |
| `bundle_no_yamls`, `bundle_file_unreadable` | unusable support bundle | produce a new bundle |
| `kubectl_missing` | no kubectl where the audit runs | install it in the image |
| `config_invalid` | `reports-config.yaml` is invalid | correct it |
| `audit_crashed` | the library failed; a simplified report is stored | run again, read the console log |
| `run_timeout` | longer than `run_timeout_min` | audit fewer clusters at once |
| `report_too_large` | report over 64 MiB, not stored | audit fewer clusters at once |
| `partial_rights` | (check) some kinds cannot be listed | expect rules that are not evaluable |
| `check_timeout` | (check) no answer before the check's deadline | run the audit anyway |

The HTML report shows the message of each error, not its code; the console
page and the JSON give both.

## Command line

`harvester-audit` (in the image, and installed by `install.sh`) does the
same without the console and stores in the same place: its reports show up
in the section, author `cli:<user>`.

```
harvester-audit check  --cluster harv1 [--kubeconfig FILE] ... [--json]
harvester-audit run    --cluster harv1 [--kubeconfig FILE] --cluster harv2 ... \
                       [--no-guest] [--config FILE] [--label TEXT] [--out DIR] [--no-store]
harvester-audit run    --bundle supportbundle.zip --cluster-name harv1
harvester-audit list   [--scope SCOPE] [--json]
harvester-audit export --id ar-... --file report.html|report.json|vms.csv|findings.csv --out FILE
harvester-audit delete --id ar-...
```

- `--kubeconfig` belongs to the `--cluster` before it; without it, the
  console kubeconfig of that cluster (`HARVESTER_OPS_CONFIG`). `KUBECONFIG`
  and `~/.kube` are never read.
- `--failed NAME=CODE` records a cluster as not read with a console code
  (the console uses it for a kubeconfig it could not resolve). It is
  refused with `--bundle` and for a name not given by `--cluster`.
- `--out DIR` also writes the four files there (checked before any read);
  `--no-store` (with `--out`) keeps nothing in the state directory.
- `run --bundle` audits a Harvester support bundle (zip or directory)
  offline. In 2.11.0 support bundles are audited from the command line
  only; the upload in the interface comes later.
- Exit codes: 0 every cluster read without error; 3 report stored with at
  least one error; 1 nothing could be read (report stored anyway, except
  for invalid thresholds) or report not found; 2 invalid usage.

## Updating harvester-reports

The wheel is embedded in the package and pinned by its SHA-256 in
`scripts/embedded-providers.env` (`HARVESTER_REPORTS_VERSION`,
`HARVESTER_REPORTS_SHA256`) and in `web/requirements-embedded.txt` (the
line with `--hash`), and checked again at run time against the two
constants at the top of `bin/lib/audit_reports.py` (a wheel whose name or
sum differs is never imported). To move to a new version, change all three,
then run
`./package.sh`: it downloads the wheel from the GitHub release (or takes
`HARVESTER_REPORTS_WHEEL=<file>`), checks the sum and refuses to build on
any mismatch. Nothing is downloaded when the console runs. See
[Install](install.md).
