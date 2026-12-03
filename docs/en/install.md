# Installation guide

## Prerequisites on the operator host

| Component | Version | Why |
|---|---|---|
| OS | SUSE / openSUSE | Supported targets (uses `zypper` for dependencies) |
| `bash` | ≥ 4.0 | Scripts |
| `kubectl` | matching cluster minor version | API client |
| `ssh` / `ssh-keygen` | OpenSSH 7+; `ssh-keygen -Y` (8.2+) for updates, otherwise the console image checks the signature (1.87.2) | Node shutdown + release signature verification |
| `yq` | ≥ 4.0 (mikefarah) | Config parsing |
| `python3` | ≥ 3.9 | JSON helpers + Flask UI |
| `podman` or `docker` | recent | Required only if you install the web UI |

One-liner to install dependencies:

```bash
sudo zypper install -y bash openssh-clients kubectl yq python3 podman
```

The update agent runs on the host, outside the UI container. The installer
selects a Python >= 3.9 (`python3`, or a versioned `python3.9`–`python3.14`)
and pins its absolute path in `harvester-ops-update.service`. It refuses to
install the agent if none is available, without changing the system Python
alternative. A current Python inside the container does not satisfy this
host requirement.

The installer and update agent preserve the runtime used by the installed
`harvester-ops.service`; installing Podman alongside an existing Docker console
does not switch image stores. On a fresh host, Podman is preferred when both
are available. Set `HARVESTER_OPS_CONTAINER_RUNTIME=docker` or `podman` explicitly
when needed, for example `sudo HARVESTER_OPS_CONTAINER_RUNTIME=docker ./install.sh`.
A selected runtime that is missing is an error, rather than an implicit switch.
The update agent passes its choice to the release installer and uses it for the
previous-image tag and rollback as well.

The installer renders the service for that runtime. Docker requires
`docker.service`. The Podman CLI needs no socket service.

Docker has no `--passwd-entry`. A pre-start helper, run as root, copies the
image's account files and adds the host service account. It writes them in
`/run/harvester-ops-nss/`, a root-owned directory that systemd recreates at
each start (`RuntimeDirectory=`). The files are mounted read-only, so SSH
resolves the non-root account inside the container. Nothing is written under
the state directory, which the console account owns.

Existing service drop-ins stay in place, and operator overrides still win.
Remove obsolete runtime-specific overrides when you switch runtime on purpose.

A Docker-only host whose unit still runs Podman cannot be moved by a web
update: the agent refuses and names the command to run instead. Run it on the
host, from the extracted release:
`sudo HARVESTER_OPS_CONTAINER_RUNTIME=docker ./install.sh --upgrade`.
The same applies to a mixed host updated from 2.0.1 or older, whose agent
still picks Podman first: install this release once with
`./install.sh --upgrade` on the host, then use web updates.

When the host's `ssh-keygen` does not know `-Y` (OpenSSH before 8.2, as on
RHEL 8), the update agent has the signature checked by the `ssh-keygen` of
the installed console image (1.87.2): a throwaway container with no network
and a read-only file system, which sees only the signature and the trusted
keys and reads the archive on its standard input. Nothing is downloaded and
the check stays mandatory.

Existing installations with an older interpreter in the updater unit need a
one-time host repair before they can install this fix through the UI. Set
`ExecStart` in a systemd override to a supported host interpreter (for example
`/usr/bin/python3.12 /usr/local/bin/harvester-ops-update.py`, preceded by an
empty `ExecStart=`), run `systemctl daemon-reload`, then retry from the UI.

## Install steps

### 1. Receive and verify the tarball

```bash
sha256sum -c harvester-ops-1.0.0.tar.gz.sha256
tar xzf harvester-ops-1.0.0.tar.gz
cd harvester-ops-1.0.0
```

### 2. Run the installer

```bash
sudo ./install.sh
```

The installer is **interactive**. It will ask:

- Install the web UI? (default: yes)
- The first account of the console, user name and password (only if UI):
  it administers the console (1.57.0; it used to land as a viewer)
- TLS: generate a self-signed certificate? (default: yes)
- Web UI bind port (default: 8090)
- systemd service for the UI? (default: yes)

The installer will:

- Copy `bin/*` to `/usr/local/bin/`
- Create the `harvester-ops` system account: the web UI container runs as
  this account, never as root
- Create `/etc/harvester-ops/` (config, htpasswd, TLS, ssh keys directory),
  readable by the `harvester-ops` group and by no other account
- Create `/var/lib/harvester-ops/` (action history, notes, cluster watcher
  snapshot) and `/var/log/harvester-ops/`, owned by that account
- Copy `config/config.yaml.example` → `/etc/harvester-ops/config.yaml` (if not present)
- Load `images/harvester-ops-ui.tar` into podman/docker
- Install `config/systemd/harvester-ops.service` (if UI was selected)

The installer also places the embedded Cluster API bundle and Terraform
provider in `/var/lib/harvester-ops` (1.51.0): the Cluster API and
Terraform tabs work without anything to download. A bundle or provider you
choose later from the console is kept by later installations.

Since 2.3.0 the package also carries the Terraform provider
`dmacvicar/libvirt` (Apache-2.0, version pinned in
`scripts/embedded-providers.env`, 0.9.9) for declarations that target a KVM
host. `package.sh` checks it before embedding it: the GPG signature of the
release `SHA256SUMS`, made by the key pinned in
`config/terraform-provider-keys/dmacvicar-libvirt.asc` (fingerprint
`F6D373750D6F5983E70634DC0833E38C51E74D26`, the key the Terraform registry
publishes for this provider), then the archive checksum. The installer
places it in
`/var/lib/harvester-ops/.local/share/harvester-ops/terraform-provider-libvirt`,
replacing the one of the previous package. Both providers are laid out as an
offline filesystem mirror under both registry names, so OpenTofu never
downloads them. The Installation tab of Terraform shows its version and the
signer.

Since 2.6.0 the package carries the images of the **bootstrap registry**
in `bundles/registry`: CNCF Distribution 3.1 in the SUSE image
(`registry.suse.com/suse/registry:3.1`) and `registry.suse.com/bci/bci-busybox:16.0`
(the image of the probe pod that checks a registry from the VM network, 2.6.1), both
pinned by digest in `scripts/registry-bundle.json`. `package.sh`
builds them with `harvester-artefacts pack`, which checks every manifest
and layer against these digests, then writes `registry-images.tar` (the
archive `ctr images import` reads), `registry-images.json` (the pinned
names) and their `SHA256SUMS`. The installer checks `SHA256SUMS` and
places the three files in `/var/lib/harvester-ops/registry-bundle`; a
checksum mismatch leaves them out, with a warning. The console checks the
sums again before each deployment (`registry-images-missing` otherwise),
and `harvester-registry deploy` imports the archive on the nodes of the
Harvester cluster. Nothing is pulled from the Internet. See
[artefacts.md](artefacts.md).

Since 2.11.0 the package carries **harvester-reports** (Apache-2.0), the
audit library of the Reports section, as a wheel in `web/vendor/`, pinned
by its SHA-256 in `scripts/embedded-providers.env`
(`HARVESTER_REPORTS_VERSION`, `HARVESTER_REPORTS_SHA256`) and in
`web/requirements-embedded.txt`. `package.sh` fetches the wheel from the
GitHub release (`scripts/fetch-harvester-reports.sh`, HTTPS only, or
`HARVESTER_REPORTS_WHEEL=<file>` for a copy you already have), checks the
sum against the pin, and stops on any mismatch: nothing unverified is
packaged. The image installs it with `pip --no-index --require-hashes` and
fails to build if `import harvester_reports` fails, when `web/vendor/` holds
wheels. A package built with `SKIP_WHEELS=1` has an empty `web/vendor/`: the
image then builds with a warning, and the Reports section is unavailable. Outside the image,
`install.sh` copies the wheel to `/opt/harvester-ops/web/vendor/`, where
the console finds it. There is nothing to install by hand and nothing is
downloaded at run time. `harvester-audit` joins the scripts in
`/usr/local/bin`. See [reports.md](reports.md).

The console image also carries `openssl` (CA and certificate of the
bootstrap registry) and `apache2-utils` (`htpasswd`, for the bcrypt entries
of its accounts). Two scripts join the others in `/usr/local/bin`:
`harvester-artefacts` (packages) and `harvester-registry` (registries).
`harvester-artefacts pack`, `sign`, `verify` and `inspect` also run on any
connected machine with Python 3 and, for signatures, `ssh-keygen` 8.2 or
later: copy `bin/harvester-artefacts.py` and `bin/lib/` there.

### 3. Provide kubeconfigs and SSH keys

For each cluster you intend to manage:

```bash
sudo install -m 0640 -g harvester-ops /path/to/prod-kubeconfig.yaml /etc/harvester-ops/kubeconfigs/prod.yaml
sudo install -m 0640 -g harvester-ops /path/to/id_ed25519 /etc/harvester-ops/ssh/id_ed25519
```

The web UI reads these files as the `harvester-ops` account, through its
group. Do not make them root-only (`chmod 600`): the service reapplies
group read access at each start, so a file copied another way is fixed by
`sudo systemctl restart harvester-ops`. SSH accepts a key owned by root and
readable by the group.

### 4. Edit the config

```bash
sudo $EDITOR /etc/harvester-ops/config.yaml
```

Declare each cluster with its name, kubeconfig path, ssh credentials, and the full list of nodes (hostname, IP, role).

### 5. Test connectivity (read-only)

```bash
sudo /usr/local/bin/harvester-status --cluster prod
```

You should see nodes, VMs, and Longhorn volumes. Give the full path with
`sudo`: its `secure_path` may leave out `/usr/local/bin` (openSUSE, SLES),
and `sudo harvester-status` is then not found.

The host tools need `kubectl` and `yq` on the host. The installer does not
put a `kubectl` there by itself (2.11.2): when it is missing and the console
image is loaded, it offers to copy the one of the image (version and sum
pinned at build) into `/usr/local/bin`, answer **no** by default. The
copied binary is checked against the `KUBECTL_SHA256` of
`container/Containerfile` in the archive before it is put in place. If the
copy fails, the install or upgrade prints a warning and goes on. Later:
`sudo ./install.sh --install-kubectl` from the extracted archive. Without
`kubectl`, the tools stop with exit code 2 and say so; they no longer report
"Longhorn not installed".

### 6. Validate with a dry-run

```bash
sudo /usr/local/bin/harvester-shutdown --cluster prod --dry-run --yes
```

This prints every command that would run, without executing.

### 7. Start the web UI (if installed)

```bash
sudo systemctl enable --now harvester-ops
sudo systemctl status harvester-ops
```

Open `https://<host>:8090` in a browser. Accept the self-signed certificate, log in with the credentials set during install.

### 8. Moving VMs between clusters (optional)

When two clusters do not share a backup target, a VM moves through this
host: the target cluster's nodes fetch each disk over HTTP, on port 8094 by
default. Open it for them, or choose another address and port in
`config.yaml`:

```bash
sudo firewall-cmd --permanent --add-port=8094/tcp && sudo firewall-cmd --reload
```

```yaml
transfer:
  serve_address: 10.0.0.5:8094    # an address the clusters' nodes reach
```

Exported archives are kept in `/var/lib/harvester-ops/exports` (the
service's persistent volume), as are the archives added from a browser
(1.47.0): size that volume for the largest VM you expect to move by file.

### 8b. Signing in (1.57.0)

The console always asks who you are: there is no open mode any more
(`HARVESTER_OPS_AUTH=none` restores it for tests only, and only while no
account exists). People sign in on the sign-in page with a user name and a
password; the session is an HttpOnly cookie, and "Sign out" in the account
menu (top right) ends it. Scripts and API clients keep using HTTP Basic.

- **Accounts**: the installer's account (htpasswd) and the accounts created
  in Settings > Console accounts, kept in
  `/var/lib/harvester-ops/accounts.json` (bcrypt hashes, mode 0600). An
  administrator creates them, sets their role (viewer, operator,
  administrator), resets a password or deletes them; everyone changes their
  own password from the account menu. Each change is recorded in Activity.
- **First start without any account** (no htpasswd, no Rancher): every page
  leads to `/setup`, which creates the first administrator. It asks for a
  token written to `/var/lib/harvester-ops/setup-token` (mode 0600, the
  service log gives the path): only who administers the server can read it,
  so nobody reaching the port first can take the console.

### 9. Uploading images from a browser (optional, 1.63.0)

An image file sent from a browser is kept by the console, then offered once
to the cluster, whose nodes download it over HTTP from this host on port
**8092** by default. Open it for them, or choose another port in
`/etc/harvester-ops/env`:

```bash
sudo firewall-cmd --permanent --add-port=8092/tcp && sudo firewall-cmd --reload
echo HARVESTER_OPS_IMAGE_UPLOAD_PORT=8192 | sudo tee -a /etc/harvester-ops/env   # another port
```

The file waits in `/var/lib/harvester-ops/image-uploads` and is deleted once
the image is imported (or the action cancelled).

### 10. Sign in through Rancher (optional, 1.50.0, set in the interface since 1.79.0)

People with a Rancher Manager account (2.12 or later) sign in to the
console with it, and get the rights Rancher gives them on each cluster.

**From the interface (1.79.0)**: Settings > Sign-in through Rancher, as a
console administrator. Add a Rancher (a label, its `https://` address, and
its certificate authority in PEM when Rancher's certificate is not signed
by a public authority; "skip TLS verification" exists for a lab), then
**Test**: the console shows Rancher's version and its authentication
providers. Several Rancher can be set; changes apply at once, without a
restart.

- **Direct sign-in** (on by default): the sign-in page asks for the Rancher
  user name and password, for the providers that take a password (local
  users, LDAP, OpenLDAP, Active Directory, FreeIPA). Nothing has to be
  declared in Rancher. The console gets a Rancher token for that person,
  valid for the session length (1 to 24 hours), uses it exactly like the
  single sign-on token, and deletes it in Rancher at sign-out. The session
  is not renewed: it ends with the token. Providers without a password
  (OIDC such as Keycloak, SAML, GitHub) go through single sign-on.
- **Single sign-on** (optional): **Register** asks once for the user name
  and password of a Rancher administrator. The console signs in with them,
  creates its OIDC client in Rancher (with its return address, taken from
  the browser's address), keeps the generated client secret (0600) and
  signs out; the administrator's credentials are not kept. Someone already
  signed in to Rancher then enters without typing anything. **Unregister**
  removes the client from Rancher.
- **Harvester RBAC chart**: the console shows whether the `harvester-rbac`
  chart of the `rancher-charts` catalog is installed in Rancher's `local`
  cluster and installs it (a tracked action, with a Rancher administrator's
  credentials, not kept). It brings the "View/Manage Virtualization
  Resources" roles, for clusters and projects. The console refuses with the
  reason when the chart's Rancher or Kubernetes requirement is not met
  (109.0.0+up0.1.1: Rancher 2.14.x, Kubernetes below 1.36).
- The sign-in page lists the Rancher (the last one chosen comes first),
  never a free address, and the console's own accounts below. A Rancher
  that does not answer within three seconds is shown as unavailable and
  does not hold the page.

These settings live in the console's state directory
(`/var/lib/harvester-ops/rancher.d/<id>.yaml`, the certificate authority and
the client secret beside it, 0600, paths relative to the state directory):
they move with the console (see below).

**From `config.yaml` (1.50.0, still read)**: the section below declares one
Rancher, shown read-only in the interface ("config.yaml" badge). It wins
over a Rancher set in the interface with the same address. Add
`direct_login: true` to offer direct sign-in for it too. For single
sign-on, declare the console in Rancher, on its local cluster:

```bash
cat <<EOF | kubectl apply -f -
apiVersion: management.cattle.io/v3
kind: OIDCClient
metadata:
  name: harvester-ops
spec:
  description: harvester-ops console
  redirectURIs: ["https://console.example.com/auth/rancher/callback"]
  tokenExpirationSeconds: 600
  refreshTokenExpirationSeconds: 43200     # the session length
EOF
CID=$(kubectl get oidcclient harvester-ops -o jsonpath='{.status.clientID}')
kubectl get secret -n cattle-oidc-client-secrets "$CID" \
  -o jsonpath='{.data.client-secret-1}' | base64 -d \
  | sudo install -m 0600 /dev/stdin /etc/harvester-ops/rancher-oidc-secret
```

Then in `config.yaml`:

```yaml
rancher:
  url: https://rancher.example.com
  client_id: client-xxxxxxxx
  client_secret_file: /etc/harvester-ops/rancher-oidc-secret
  redirect_uri: https://console.example.com/auth/rancher/callback
  default_role: operator        # console role of non-administrators
  admin_groups: []              # Rancher group principals made console admins
  session_hours: 12             # keep it at refreshTokenExpirationSeconds
```

The console must reach Rancher, and each cluster must be imported in
Rancher for a Rancher user to see it. Local accounts keep working; starting
and stopping a cluster stays with them.

## Updating harvops (1.82.0)

From 1.82.0 on, the console updates itself from the interface: click the
version number, then the **Update** tab (administrators).

- **Online**: the console reads `release.json` at its update source (the
  project's GitHub releases by default; an internal mirror is any HTTP
  directory serving the same files: `release.json`, the archive and its
  `.sig`). **Check now**, then **Download**: the archive and its signature are
  fetched, the SHA-256 compared with `release.json`, the signature checked.
  The console honours `HTTPS_PROXY`.
- **Offline**: give the archive `harvester-ops-<version>.tar.gz` and its
  `.sig` through the browser (streamed to disk, never held in memory).
- **Install**: the console hands the release to the **update agent** of the
  host (`harvester-ops-update.path` and `.service`, installed by
  `install.sh`). The agent, as root, checks the signature again with the
  host's trusted keys, keeps the current files and image, runs the release's
  own `install.sh --upgrade` (scripts, image, embedded bundles, units; never
  the configuration, accounts or certificates), restarts the console and
  waits for the new version to answer. If it does not, it **puts the previous
  version back by itself**. The page follows the restart and reloads; the
  outcome is kept in Activity (`console-update`) and the agent's log in
  `/var/log/harvester-ops/update-*.log`.

The restart leaves the interface unavailable for a few seconds; the clusters
are not touched. An install is refused while actions are running (they would
stop with the restart) unless you confirm.

**Rolling back (2.0.2).** The **Previous versions** card of the same tab
goes back to an older release. It lists the staged archives that are signed
and older than the running version. To go back, give the older archive and
its `.sig` (from the release page of that version) like an offline update.
**Roll back to x.y.z** opens a window that says what is kept (configuration,
accounts, certificates, history, folders and the rest of the state; the
clusters) and what is lost (everything added or fixed after that version,
security fixes included). The rollback starts only once you type the target
version. It then follows the same path as an update: the agent checks the
signature, keeps the current files and image, installs the older release,
and puts the current one back by itself if the older one does not answer.
The request is tracked in Activity (`console-update:rollback`), and the API is
`POST /api/update/rollback` with `{"archive": ..., "confirm": "<version>"}`
(administrators). The agent removes its backup once an update succeeds, so a
staged signed archive is the only way back. Two limits: below 2.0.0, read the
2.0.0 note "Rolling back to 1.101.x" in the CHANGELOG first; below 2.0.2, the
console cannot run under Docker, so on a Docker host the agent puts the
current version back.

**Back below 2.9.0 with OpenBao.** A rollback (or an install with "allow
older") to a release older than 2.9.0 is refused with `secrets-in-openbao`
while the secret store is not local, a class is in OpenBao or an OpenTofu
state is encrypted. Bring every class back to local files, put encrypted
states back in clear and disable the store first
([secrets.md](secrets.md#disabling-switching-mode-going-back-to-an-older-console)).
`install.sh` run by hand with an older release is not guarded.

**Back below 2.10.0 with B1.** Refused with `secrets-person-token-b1` while
B1 carries a Rancher `jwt` method, a group, the ESO listener or an ESO
cluster: run `harvester-secrets person-token disable --remove` and
`harvester-secrets eso remove --all` first. Allowed with a warning in mode
A.

**Back from 2.6.0 to 2.5.0.** 2.5.0 does not know the registries. It lists
as **invalid** a plan saved with an enabled Registry phase or with
`registries` on a cluster entry ("coming in 2.6+: set enabled: false", "unknown
key"), and a cluster template with `spec.registries`. Nothing crashes, but
such plans and templates cannot be launched until fixed. Before going
back, disable the Registry phase and remove the `registries` keys (or keep
a copy of these plans to put back after a new upgrade). The directories
`artefacts.d`, `artefacts` and `registries.d` are ignored by 2.5.0; a
bootstrap registry keeps running on its cluster, no longer shown (delete
it from 2.6.0 first if it is not wanted).

**Trust.** The agent installs only an archive signed by a key of
`/opt/harvester-ops/update-signers` (shipped with the installed version), or
of `/etc/harvester-ops/update-signers` when you write one (it then wins: put
your own key there to sign your own builds). An unsigned archive is accepted
only if root wrote `allow_unsigned=true` in `/etc/harvester-ops/update.conf`.
The signature is what protects the host: the agent runs the release's
installer as root.

**First time.** A console older than 1.82.0 has no agent: install 1.82.0 with
`sudo ./install.sh` as before, or `sudo ./install.sh --upgrade` (non
interactive, keeps the configuration). The next versions install from the
interface. A console run from the sources has no agent; the tab says so.

**By hand.** `sudo ./install.sh --upgrade` from an extracted release does the
same install without the interface; `sudo harvester-ops-update.py --status`
shows the agent's last outcome.

**Security updates (1.98.1).** Each release image is built on the current
SUSE BCI Python base (pulled fresh at build time) and its trust store. 1.98.1
is a security release: it removes the eMudhra CAs compromised in October 2026
(emSign ECC Root CA - G3, emSign ECC Root CA - C3, emSign Root CA - C1) and
updates OpenTofu and kubectl. Install it like any other release. The
CHANGELOG lists, for each security release, the base image digest and the
components still waiting for an upstream fix. To check a built image yourself:
`python3 tools/release/check_image_trust.py localhost/harvester-ops:<version>`
(from the sources).

**Security fix (2.8.3).** The update agent and `install.sh --upgrade` run
as root inside `/var/lib/harvester-ops` and `/var/log/harvester-ops`, which
the console account owns. Since 2.8.3 they never follow a link there: files
are opened by descriptor without following links, written under a new name
then renamed, and handed over on their descriptor. `status.json` and the
agent's `update-*.log` stay owned by root and are readable by the console
through the `harvester-ops` group. A link found in place of a directory the
installer needs is removed and the directory created again. The update to
2.8.3 itself is still run by the agent already installed: to apply the fix
at once, install 2.8.3 with `sudo ./install.sh --upgrade`. Rolling back to
an older release reinstalls its agent and installer, without this fix.

**Security fix (2.11.1).** Run as root (with `sudo`),
`harvester-shutdown.sh`, `harvester-startup.sh`, `harvester-status.sh` and
every tool that reads cluster or host declarations re-run under the
`harvester-ops` account before reading them: a console-written kubeconfig
can ask `kubectl` to run a command. The re-run keeps no capability (checked
after the drop), gets its own session without the root terminal as
controlling terminal, a minimal environment and no descriptor beyond the
standard ones. Signals stay blocked until the root parent can relay them;
Ctrl-Z is ignored. The SSH port, user and key are checked and passed as
separate arguments. `python3` 3.6 (SLES 15, RHEL 8) is enough for the
re-run of the scripts. What changes when you run a tool as root:

- it uses only what the console can read: give a root-only kubeconfig or
  key to the `harvester-ops` group;
- it no longer uses root's SSH agent, root's default SSH keys, its
  `TMPDIR`, or environment overrides such as `DRY_RUN`, `VERBOSE` or
  `KUBECONFIG`: pass the option instead (`--dry-run`, `--verbose`,
  `--kubeconfig`). `HARVESTER_OPS_*` settings, language, terminal and
  proxies are kept. A script started with `DRY_RUN` set and without
  `--dry-run` stops with exit code 2 rather than run for real;
- relative paths given to file options (`--config`, `--spec`,
  `--spec-file`, `--kubeconfig`, ...) are made absolute against the current
  directory before the re-run. The tool then runs in that directory, or in
  `/` when `harvester-ops` cannot enter it: other relative paths need that
  access, or give them as absolute paths;
- the log, the cluster lock and the Longhorn marker are created by
  `harvester-ops`, as when the console runs the tool. They are still opened
  by descriptor without following links: a defence in depth should a script
  ever run as root without the re-run;
- when the script asks nothing (`--yes`, no `--interactive`, or a standard
  input that is not a terminal), its standard input is `/dev/null`. The
  Python tools keep theirs (`-` and the `--*-stdin` options read data from
  it). The output stays the root terminal: set `Defaults use_pty` in the
  sudoers so that a process left behind cannot use it once the command has
  ended;
- the kernel session keyring stays the one of the root session; the tools
  keep nothing there.

`install.sh` (install and `--upgrade`) adds `harvester-ops` to
`/etc/cron.deny` and `/etc/at.deny` when these files exist (it never
creates them: on some systems that would open cron or at to every other
account), warns when an allow file lists it, and disables lingering for
it, so that nothing started as that account outlives the tool. Exit code
77: the account is missing or the drop could not be completed. Rolling back
below 2.11.1 reinstalls the scripts without these fixes.

## Secret store agent and OpenBao (2.9.0)

`install.sh` (install and `--upgrade`) installs the secret store agent:
`harvester-secrets-agent.path` and `.service` (root, closed list of
operations, `ProtectHome=read-only`, `PrivateTmp=yes`) and
`harvester-secrets-rotate.timer` (hourly: health file, `secret_id` rotation
every 30 days, retention of old keys and volumes). Without OpenBao they only
refresh `secrets-agent/health.json`. The console unit creates
`/var/lib/harvester-ops-snapshots` at each start when it is missing (owned by
the console account, before the container starts) and mounts it in the console container for the
B1 snapshots.

For mode B1, build the OpenBao bundle with your Application Collection
service account (`harvester-secrets bundle`, see
[secrets.md](secrets.md#building-the-b1-bundle)) and put it with its
`.sha256` under `bundles/openbao/` of the release before running
`install.sh`; it is checked and placed in
`/var/lib/harvester-ops/secrets-agent/staged/`. A later upgrade of the
OpenBao image: `sudo /usr/local/bin/harvester-secrets upgrade-b1 --bundle
<file>`. When B1 is posed, `install.sh --upgrade` queues a refresh of the
agent and OpenTofu token policies (Settings > Secret store shows it done).

On openSUSE, `sudo harvester-secrets` is not found (`secure_path` has no
`/usr/local/bin`): use `sudo /usr/local/bin/harvester-secrets`.

### 2.10.0: per-person tokens and the ESO listener

The update to 2.10.0 changes nothing until an administrator turns personal
tokens or External Secrets on. With B1 posed, `install.sh --upgrade`
queues `b1-policies`, which widens the agent policy (jwt auth methods of
the console, its person, group and ESO policies, its groups) without
restarting OpenBao, and binds the OpenTofu token role to `127.0.0.1/32`.

For External Secrets in B1, plan the ESO listener before turning it on:

- a **static** IPv4 address of the host, reachable from the node networks
  of the child clusters (the unit falls back to the loopback when the
  address is missing at start, and the console says so within an hour);
- port 8212 (default) opened in the host firewall to those node networks
  only, for example
  `sudo firewall-cmd --zone=public --add-rich-rule='rule family=ipv4 source address=<child node network> port port=8212 protocol=tcp accept'`
  and the same with `--permanent`; the console never changes the firewall;
- a B1 bundle built with 2.10.0 or later (an older bundle has no listener in
  its template and `upgrade-b1` refuses it while the listener is on).

## Moving harvops to another host

The console keeps two directories apart, and copying both is all a move
takes:

- **The operator's configuration**, `/etc/harvester-ops/`, read-only for
  the service: `config.yaml`, `env`, `htpasswd`, and the kubeconfigs and
  SSH keys the operator put there for the clusters of `config.yaml`.
- **The console's state**, `/var/lib/harvester-ops/`
  (`HARVESTER_OPS_STATE_DIR`): everything the console writes by itself.
  Console accounts (`accounts.json`), notes, the action history
  (`actions.db`), the clusters declared from the console (Settings >
  Clusters, bare-metal installs) with their keys and kubeconfigs
  (`clusters.d/<name>.yaml`, `ssh/`, `kubeconfigs/`, 0600 files in 0700
  directories), the Rancher set in the interface (`rancher.d/`, 1.79.0),
  and the stores (exports, VDDK archives, Cluster API
  bundles, discovery inventories).

The paths inside `clusters.d/` and `rancher.d/` are relative to the state directory, so
the copy works on another host or under another path without rewriting
anything. Absolute paths written by the operator in `config.yaml` stay as
they are: keep the files they name at the same place.

```bash
# old host
sudo systemctl stop harvester-ops
sudo tar -C / -cpzf harvops-move.tgz etc/harvester-ops var/lib/harvester-ops
# new host, after install.sh with the same release
sudo systemctl stop harvester-ops
sudo tar -C / -xpzf harvops-move.tgz
sudo chown -R harvester-ops:harvester-ops /var/lib/harvester-ops
sudo systemctl start harvester-ops
```

A cluster declared in `config.yaml` wins over a console declaration of the
same name (the latter is ignored, with a warning in the log). In the
packaged service the console cannot write `config.yaml`: its clusters show
a `config.yaml` badge in Settings > Clusters and are changed in that file;
the clusters declared from the console stay editable there.

## Uninstall

```bash
sudo /opt/harvester-ops/uninstall.sh
```

Removes binaries, systemd unit, container image. Preserves `/etc/harvester-ops/`, `/var/log/harvester-ops/`, `/var/lib/harvester-ops/` and the `harvester-ops` account unless `--purge` is passed.
