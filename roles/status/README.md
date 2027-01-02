# status

Reads the homeserver's machines without changing anything, and reports what runs, where to reach it, and what needs
doing: what `just status` runs. With only its defaults it reads nothing.

Two entry points:

- **main** reads the host the play runs on, as `status_source` names it, and leaves what it found in the fact
  `status_found`.
  - On the Proxmox host (`proxmox`): the host itself (version, the address it is reached at, kernel, uptime, CPU over
    the last day, memory, root
    filesystem), each of `status_vms` (state, uptime, CPU over the last day, memory, settings waiting for a restart,
    and, where its guest agent reports them, its filesystems, OS and address), every other VM as Proxmox sees it (state,
    uptime, CPU now and over the last day, memory, its boot disk's size: another project's, or made by hand, drawn with
    a diamond for its dot and never a problem), each storage's use, the disk budget of `status_budget_storages`, the
    upgrades apt would make (its last answer kept while nothing it depends on changes, below), whether an upgrade
    asked for a reboot, whether its sshd takes root's password and root@pam signs in with more than a password (below),
    and the backups: each of `status_backup_jobs` against the host's job of that id (there, enabled,
    writing to its storage, covering its VMs, and when it runs next), each VM's newest backup on its job's storage, and,
    from the logs of the newest runs that failed, which VMs failed and why. It reads in two steps. First, at once, the
    node's name (`hostname -s`, as Proxmox names its node), which the API's paths need, and when the VMs are shown which
    VMs run on the node, from the `<vmid>.pid` files qemu-server keeps in `status_proxmox_run_dir`, since the second
    step reads every running VM's history. Both are instant. Then everything else at once, through Proxmox's API with
    the project's token (below) but for a storage's VM disks and its backups: `/cluster/resources` (the node, every VM
    and every storage in one call), the node's status and day history, the day history of every running VM, each of
    `status_vms`' pending settings, and for a VM whose guest agent reports them (Home Assistant's) its filesystems and
    OS, and its address when it serves an app without a URL of its own, past the Docker bridges and other inner
    interfaces Home Assistant OS has. Talos's guest agent lists no filesystem and no OS version (seen on the NUC).
    Every other VM on the host, another project's or one made by hand, is a row after this setup's, its name in cyan,
    and never named as a problem. A host that does not answer (every read has `ignore_unreachable`) is recorded with
    Ansible's message and reported, never a failure. Its Tailscale is read before, through roles/proxmox_tailscale's
    `status` entry point, when the setup turns it on, and passed in `status_tailscale_state`.
  - For the cluster (`cluster`), from this machine: the nodes (Ready, pressure, Talos and Kubernetes against
    `status_cluster_pins`, and from kubelet's statistics their memory and disks: `/var` and each Talos user volume of
    `status_cluster_volumes`), the apps, Flux (its version, the commit it applied against the one the branch points at
    now, every Kustomization and HelmRelease that is not ready), etcd's state, the LoadBalancers' addresses, the GPUs
    and who uses them, the Certificates, Traefik's allowed range, the credentials' expiry, Alertmanager's firing alerts,
    and the etcd snapshots in `status_cluster_snapshot_dir`, whose names say when each was taken, whether the cluster
    answers or not (a `fileglob` on this machine). The credentials are read first, under `no_log`, keeping only the
    server the kubeconfig names and when each client certificate expires (the filter `status_credentials`); one
    naming another server than `status_cluster_server`, such as the home cluster's on a test host, is reported as a
    source not read and never used. Then everything else at once, with this machine's view of the tailnet's DNS when
    `status_tailnet_dns` asks for it (below). No Secret is ever read. A cluster that does not answer while the
    Proxmox host says its nodes' VMs are stopped is a note, not a source not read: the stopped VMs say why, and are a
    thing to do already.
  - On the NAS (`nas`) it reads nothing itself: the play reads the NAS first, through roles/truenas's `status` entry
    point (`roles/truenas/tasks/status.yml`: `truenas_info` with its `status` option, one login), and the role works out
    what `status_nas_state` says: the address that answered, of the ones the NAS is tried at, and whether it is its
    static one, `status_nas_static_address`, its ports, each pool's health, use, layout and last scrub, each disk's
    temperature,
    state and errors, TrueNAS's alerts, each snapshot task's last run, the NFS and SMB services and their shares, who
    has the NFS shares mounted (named by `status_nas_known_clients`), the services that run though `status_nas_services`
    keeps them stopped, the NAS's clock against this machine's, each Time Machine backup against the Macs of
    `status_nas_macs`, each PC's Veeam Agent backup against the PCs of `status_nas_pcs`, and whether the NAS runs
    `status_nas_release`. The `status` option adds `pool.scrub.query`,
    `alert.list` and `pool.snapshottask.query` to `truenas_info`'s reads, and one `pool.snapshot.query` for every
    enabled Time Machine share whose dataset exists, none without one: `[["dataset", "in", [<their datasets>]]]` with
    `{"select": ["name"]}`, which TrueNAS answers on its fast path (`plugins/zfs_/snapshot.py` at TS-25.10.7), listing
    those datasets' snapshots by name and reading no property, where any other filter or select reads every snapshot on
    the NAS with all its properties first. It picks each pool's health, root-dataset use, layout and last scan, the
    alerts not dismissed, each snapshot task's last run, and each Time Machine share's dataset (whether the NAS has one
    at its path), its use, quota and snapshots' share of it, and, for an enabled share, its newest backup: the time in
    the newest `aapltm-<epoch>` snapshot Samba takes after each completed one, split from each snapshot's name on this
    machine, so that it counts for its own dataset alone. A time more than an hour ahead of this machine's clock is
    ignored: the NAS's clock was wrong, or the name was made by hand, and it would keep the Mac from ever reading as
    late (one past the year 9999 would fail the read). The API's times (`{"$date": ms}`) are turned into RFC 3339. Last
    come three reads in the same login, each of which may fail without the NAS going unread: `disk.temperatures` with
    `[]` and `true` (every disk, each `[celsius, critical celsius]`, either null for a disk without a sensor TrueNAS can
    read), which TrueNAS answers from the kernel's sensors (hwmon: drivetemp, nvme), each read of which issues a command
    to the disk, its docstring says (`utils/disks_/disk_class.py` at TS-25.10.7), and keeps each reading for five
    minutes (`plugins/disk_/temperature.py`), so that a disk is asked at most once in five minutes whoever calls,
    TrueNAS's own temperature alert included, which calls it at every check (a few hundredths of a second on a real
    NAS); `nfs.get_nfs3_clients` (rmtab's `{ip, export}`, which can keep a client that has gone, NFSv3 having no way to
    tell, and tells no two clients of one address apart); and `nfs.get_nfs4_clients`, asked for `info.address` and
    `info.status` alone (`{"select": [...]}`, which TrueNAS's `filter_list` follows on dotted paths,
    `utils/filter_list.py`), so that a client's own name, which names its host, and every file it holds open stay on the
    NAS. Of an NFSv4 client only a live one counts, `confirmed`: the kernel keeps a client that stopped renewing its
    lease as `courtesy` for up to a day, then `expirable` (`plugins/nfs_/status.py`), and one that never confirmed
    itself as `unconfirmed`, none of which has a share mounted. Each address is kept once, without its port
    (`info.address` has it, `[...]:port` for IPv6), with how many clients it is: each live NFSv4 client one, an address
    rmtab alone names one. Each of the three may take 10 s (`OPTIONAL_TIMEOUT`, where every other call has the client's
    `truenas_api_timeout`, 120 s), and one that fails (a `TrueNASError`, which a timeout is too) or answers null leaves
    its part null, and why in the status's `unread`, which the report lists with the reads that failed, after the
    sections. Of what it read before, it keeps each pool's disks from `pool.query`'s topology (every kind of vdev, depth
    first), each by the device name `disk.temperatures` gives it (`disk`; a disk that is gone, marked `gone`, by the one
    TrueNAS last knew there, `unavail_disk`'s name, else its ZFS guid, never the vdev's own name, which is its path's
    and, on a pool made by hand on a `/dev/disk/by-id` path, would carry the disk's model and serial), with its state
    and ZFS's read, write and checksum error counts; each interface's type, MTU and `active_media_subtype` (`10000Mb/s
    Twisted Pair`, for example; the API's examples give `1000baseT <full-duplex>`), never its MAC; and `system.info`'s
    `datetime`, beside this machine's clock halfway through that call (`read_at`), within half its round trip. The boot
    pool's disks, which `pool.query` leaves out, are `disk.details`' disks whose `imported_zpool` is no pool
    `pool.query` lists. The entry point tries each address once (`api_connect_wait: 0`) and never fails (`failed_when:
    false`): a NAS that did not answer, refused the key or presented another certificate than the pinned one is reported
    as a source not read, not a failure, and the key goes to no other server. `system.info`'s serial and the disks'
    serials and models never reach the report: `truenas_info` keeps none of them, and TrueNAS's alerts, whose texts
    quote them (Disk Temperature Is Too Hot and the SMART alerts a disk's serial, Pool Status Is Not Healthy a gone
    disk's model and serial, at TS-25.10.7), come with the disk's device name in their place, or `(serial left out)` and
    `(model left out)` where none fits.
  - On the router (`router`) it reads nothing itself either: the play reads the router first, through roles/opnsense's
    `status` entry point (`roles/opnsense/tasks/status.yml`: `opnsense_status`, a `GET` for each read and never a
    `POST`, so no update check is started and nothing changes), and the role works out what `status_router_state` says.
    The firmware information (`/api/core/firmware/info`, "System: Firmware") gives the release, the plugins installed
    and what the router's last update check found, which OPNsense keeps until it reboots (`/tmp/pkg_upgrade.json`,
    26.7's `FirmwareController`): its mirror's answer, when it ran, and how many packages or sets wait, by distinct name
    as OPNsense counts them; the latest release it names is stale before a check, which is why it is not shown. The
    dashboard's reads (`/api/diagnostics/system/system_time`, `system_resources` and `system_disk`, "Lobby: Dashboard")
    give the uptime, load, memory and each file system that can fill (ZFS, UFS, tmpfs; never a device's name);
    `system_resources` and `system_disk` are asked only once `system_time` answered. Then Unbound's service status
    (`/api/unbound/service/status`, "Services: Unbound") and, when the setup gives the LAN's DHCP to the router
    (`status_router_dhcp`), Dnsmasq's (`/api/dnsmasq/service/status`) and its leases (`/api/dnsmasq/leases/search`,
    "Services: Dnsmasq DNS/DHCP: Settings"), looked up by each reserved machine's MAC (roles/opnsense's `opnsense_dhcp`
    hosts, which the entry point reads itself) and returned under its name, IPv4 alone, never with a MAC or the client's
    own hostname; and the configuration history (`/api/core/backup/backups/this`, "Diagnostics: Configuration History"),
    its revisions' ids and times, never their content, whose newest is compared with the newest backup in
    `opnsense_backup_dir` by name, and which says whether it still holds that backup (roles/opnsense's backup stage
    refuses a router whose history does not). The router's clock is its first answer's HTTP `Date` header, beside this
    machine's clock halfway through that request; `system_time`'s local time, with a zone abbreviation, says only the
    router's offset from UTC, by which the last check's time (written by `date(1)` in local time) is read. The key goes
    only to the router the certificate pin names, each read within 10 s at most (`opnsense_api_timeout`, capped), and
    the entry point never fails (`failed_when: false`): a router that does not answer, refuses the key or presents
    another certificate is a source not read; a read refused for a privilege the key's user lacks (403) leaves its part
    out and names the privilege, which `just deploy router --tags opnsense_privileges -e opnsense_grant_privileges=true`
    grants and changes nothing else (roles/opnsense's privilege stage, whose `status` entry, "Lobby: Dashboard", counts
    only in a run that grants); any other failure of a read after the first leaves its part out and says why among the
    reads that failed. Never read: `system_information`, which names the router; anything "System: Gateways" grants,
    since it also lets the key change the gateways (`api/routing/settings/*`); "Status: Services" and "Status:
    Interfaces"; the root password; a backup's content.
- **report** (`tasks_from: report`), on localhost, puts together what each of `status_hosts` found (`status_merge`,
  every host's probes together), ranks what needs attention (sources not read, problems, things to do, each with the
  command from `status_commands` that deals with it, so the role names none of this repository's recipes itself), writes
  the report to `status_report_file` as JSON, mode 0600 in a 0700 directory (it holds addresses), through the role's
  action plugin `status_write_json`, in the controller's own process (`ansible.builtin.copy` took 0.4 s of every run,
  two modules), and shows it as text unless `status_quiet`: the sections, then what needs attention, after the sections
  it is worked out from, last, above the exit line, where a terminal leaves it in view. It writes in a dry run too
  (`check_mode: false`), since `just status` runs as one and takes its exit code from the file: 2 when a source could
  not be read, else 1 for a problem, else 0.

**An app** is each Ingress's backend Service, then the Deployment whose pods that Service selects, so a chart's app
such as Grafana is one too, and every other Deployment that a Flux Kustomization under `status_cluster_apps_path`
applies. A Deployment labelled `status_cluster_database_label` (here `app.kubernetes.io/component: database`) is listed
under its app. Its state: running, starting, waiting (for a Secret that does not exist yet), failing (a crash loop, an
image that does not pull, a pod that cannot be scheduled or stays pending over ten minutes, a rollout past its
deadline), suspended (`just suspend` recorded its replicas in `status_cluster_annotation`, and when, which the
Deployment's managed fields say: it is read with `--show-managed-fields`), stopped (scaled to zero otherwise) or not
applied (its Kustomization failed before anything ran). An app a host leaves out (`kubernetes_apps`) is not listed,
since Flux deletes it. Home Assistant, a VM of its own, is an app too, through `status_vms`' `app`.

Each host reads only the sources the sections of `status_types` need (the filter's `section_sources`, and
`status_host_reads` for each host): the Proxmox host's own reads and its Tailscale, the cluster and its etcd snapshots,
the NAS. Shown the NAS alone, the role reads neither the Proxmox host nor the cluster, and a source no section shown
needs is never one not read. A host with nothing to read still sets `status_found`, empty, so that the report play
can tell it from one refused before its reads, which leaves none. Each host's play also asks from this machine the
addresses of the apps it found (unless `status_probe_apps` is off): the cluster's from the cluster's host, which is
this machine, Home Assistant's delegated to it from the Proxmox host's play, which first says its Tailscale in the
fact `status_early`. This machine's view of the tailnet's DNS (`tailscale dns status --json`) is read with the
cluster's reads, on this machine, when `status_tailnet_dns` asks for it (here whenever the Proxmox host runs
Tailscale; the filter shows it only for a route the host's own Tailscale says it advertises), within
`status_probe_timeout` as a probe is, not the cluster's longer time: only the cluster's apps need it, and read in the
Proxmox host's play it held that host's own reads up by a quarter of a second. Nothing is delegated anywhere but
localhost.

Every command goes through the role's module `status_read`, which runs a list of them at once (`status_parallel`, as
many at a time as the host has CPUs, 8 at most, since a `pvesh` call holds about 180 MB, unless it is set, each within
`status_timeout`, 30 s, or a time of its own by name, `timeouts`;
`group_vars/kubernetes/status.yml` runs the cluster's 32 at a time, each a light client, and lowers the time to 15 s,
so that a cluster that does not answer holds the report up once and not for long: kubectl gives up after its own
10 s, `status_cluster_request_timeout`) and refuses the whole task before running anything if any is not one of the
exact forms on its read list (`READS` in `library/status_read.py`, each argument matched whole). A tool's name alone
is never enough, since most tools also write or return secrets. The list: `pvesh get` of a storage's content and of
its backups alone, the two lists Proxmox gives no read-only token (every other Proxmox read is the API's, below, and
root's `pvesh` and `qm guest` forms of them are refused, so no later edit slips back to them), `apt-get -q -s
dist-upgrade` (a simulation), `sshd -T` (the settings in its files, which hold no key), `hostname -s`, `test -e`, `ls` of a directory named `qemu-server` alone (file names,
never a file's contents); `kubectl get` of nodes, pods, services, ingresses, persistentvolumes, kustomizations,
helmreleases, fluxinstances, certificates and deployments (with `--show-managed-fields`), of one ConfigMap, and
`--raw` of a node's kubelet statistics alone, `kubectl exec` of `amtool alert query` in Alertmanager's container
alone; `talosctl service etcd`; `git ls-remote` over HTTPS or SSH, never `ext::`, which runs a command, or a local
path; and on this machine `tailscale dns status --json`. None of them writes or returns a secret: never `kubectl get
secrets`, never `talosctl get`, since the machine configuration holds every key of the cluster. Each command runs in
the C.UTF-8 locale, so no output it parses is translated, and git never asks for a password. `apt-get -s` takes 0.7
to 2.1 s, as the host is idle or busy, where the API's own update list takes 4.5 s; the cluster's reads take about
0.1 s each and `git ls-remote` about 1 s, so the cluster is read in about a second. Before the Proxmox host's reads
went to the API (below), each was a `pvesh` or `qm` call, Proxmox's Perl API started afresh: 1.1 to 1.3 s on a
four-core host (2026-10-21), whose 15 reads took 25 s one after another and 8 s at once, and on the home host 0.65 s
idle, all but 0.02 s of it Perl loading Proxmox's modules, and 1.1 to 1.4 s with its guests busy (2026-11-17). The
plan that measured it is `docs/STATUS-PERFORMANCE-PLAN.md` (git-ignored).

**Proxmox's own reads go through its API**, on the host itself: `status_read`'s `api`, GETs to
`status_proxmox_api_url` (the loopback address) with the project's API token (`status_proxmox_token_id`,
`status_proxmox_token_secret`), each of the exact path forms on its API read list (`API_READS`): the reads of the
`pvesh` list above but a storage's content and its backups, and the guest agent's three reads, whose reply the API
wraps in `result` and the module unwraps, as `qm guest cmd` prints it. Each result is the API's `data`, as `pvesh get
--output-format json` prints it, so the filter reads both alike; the shapes were compared read by read on the home host
(Proxmox VE 9.2, 2026-11-18). A GET costs its handler, 4 to 36 ms there, 0.19 s for an agent's, all 20 of them 8 at a
time 0.40 s, where `pvesh` took 0.65 s each. The token travels inside the root SSH connection (`ansible.cfg`
pipelines the module, so it is never written to the host's disk; the option is `no_log`) and goes only to the host's
loopback, on a connection whose certificate is the node's own: the first of `status_proxmox_api_cert_files` that
exists (`pveproxy-ssl.pem` where one is installed, else `pve-ssl.pem`), compared before anything is sent, so no pin
goes stale when Proxmox issues the certificate again and no CA is trusted. The token is made by hand, with a role of
read privileges alone; `scripts/runbooks/proxmox-token.md` says which and why, and why **a storage's VM disks and its
backups** stay `pvesh` reads, as root, in the same pass: Proxmox lists them only to a token that may change them.

**How root signs in to the host**, which no role sets and a new host starts without: a thing to do each, with
`scripts/runbooks/tailscale.md`'s section 3, never a problem.

- SSH takes root's password: `PermitRootLogin yes`, which Proxmox's installer writes, with either way sshd has to ask
  for one, since PAM's keyboard-interactive way asks for the same password. `sshd -T` prints the settings as sshd reads
  them, `sshd_config.d` included, and leaves out what a `Match` block opens for some clients alone. It reads the files,
  so a change no one has reloaded sshd for counts already, and a password shut out by `AuthenticationMethods` alone
  still counts as taken.
- `root@pam` has no second factor in Proxmox, or its recovery keys alone, each of which works once: when they run out
  the web UI is shut, so an authenticator app or a security key is asked for beside them. Proxmox lists each factor's
  kind, never its secret, and to a token without `Sys.Audit` on `/access/groups` its own user's alone: the answer is
  then not judged, and the token's privilege is the problem (`PVE/API2/TFA.pm`).

**What the token may not do is said, never mistaken for the host.** `status_read` marks a read that failed because of
the token with `token` (missing: none, or not a token's shape, refused before anything is sent and never quoted, since
a line break in it would make the HTTP library's own error quote the header; refused: HTTP 401; forbidden: HTTP 403),
and the filter reads that field, never the words. A read that fails in a way nobody foresaw is named by its error's
type alone. The token's own privileges are read too (`/access/permissions`): `/cluster/resources` answers any token,
but leaves out each VM it lacks `VM.Audit` for, each storage it lacks `Datastore.Audit` for and the node's figures
without `Sys.Audit` (`PVE/API2/Cluster.pm`), which would read as a host with nothing on it, so a token without those
on `/vms`, `/storage`, `/` and the node leaves the host unread, naming what it lacks. Without a token, with one
Proxmox refuses or one that lacks those privileges, the host could not be read; a read Proxmox answers 403, or the
guest agent's privilege missing, is a problem of its own; each says how to put it right (`status_commands`'
`proxmox_token`, the runbook). Once Proxmox refuses the token, the reads after it fail the same way without asking:
Proxmox holds each refusal 3 s, which every read would otherwise wait out in turn. A server presenting another
certificate is not read, and is sent nothing; an API nothing answers (pveproxy down, or listening elsewhere) leaves
the host unread, and the report says what to check (`status_commands`' `pveproxy`).

**The upgrade simulation is kept** (`status_upgrades_kept_file`, `status_upgrades_state_paths`): with the API's reads
a few milliseconds, `apt-get -q -s dist-upgrade` was the slowest read left (0.8 s idle on the home host, 2.1 s under
load). Its answer depends on dpkg's status and its journal, the package lists and apt's configuration alone, so
`status_read` keys it by the key's format, the host's name, the command, and the names, sizes, modification and change
times and inodes of the files under those paths, through symbolic links (41 files, 0.6 ms on the home host, which the
simulation itself leaves as they are, measured 2026-11-18), as claude-on-proxmox's status does. The change time and
inode catch a file rewritten with its old modification time, as a restore or `cp -p` leaves it; names are hashed as
bytes, so one that is not UTF-8 is keyed like any other; a key that cannot be made (a file that vanishes mid-walk)
only means the simulation runs. The journal, `/var/lib/dpkg/updates`, is what a dpkg run did before its next
checkpoint folds it into `status`, empty after every clean run: a dpkg killed mid-upgrade can leave `status` as it
was, and the simulation then refuses ("dpkg was interrupted"), which a kept answer must not hide. After showing the
report, the report play keeps a fresh answer and its key in `.cache/status/upgrades.json` on this machine (mode 0600,
through `status_write_json`, never on the host; a write that fails is not a failure, and the next run simply
simulates), and the next run hands it to the module (`upgrades_kept`), which answers from it while the key is the
same, marking the result `kept`. Any upgrade, install, refreshed list or changed source changes the key; Proxmox's
daily `pve-daily-update` refreshes the lists, so about one run a day simulates. A run that reads no upgrades (`just
status storage`) leaves the file as it was. `/var/lib/apt/extended_states` is not in the key: it only says which
packages apt installed by itself, a note the filter does not read.

The module `status_probe` looks each app's name up in DNS as this machine does, compared with the address the Ingress
says Traefik answers on, and sends one `GET` per URL to that address, whatever DNS says, closing the connection once
the headers arrive. It checks no certificate and sends no credential, so it needs neither the cluster's CA, which
exists in the cluster only in Secrets that hold private keys, nor a Secret; it reads the served certificate's issuer
and expiry with `cryptography`, which the report matches with the Certificate objects. A URL's `http` twin is listed
too when it answers by itself rather than redirecting to `https` (Jellyfin's, for TV apps). Without DNS for the apps,
the text gives the `/etc/hosts` lines that reach them meanwhile.

**The Proxmox host's Tailscale**, when the setup turns it on: whether it is installed and `tailscaled` answers, the
backend state, the node's tailnet name, address, tags and key expiry, each route as configured, advertised and served
by this host, the guard's table as loaded, what it guards and what it lets every client or one client alone (a Mac
that backs up over the tailnet) reach on each guarded host, IPv4 forwarding, the preferences, a Serve
configuration and Tailscale's health warnings, then how the apps answer from the tailnet: through a route this host
serves that holds Traefik's address, tailnet clients arriving as the host's own address (masqueraded; the admin page
marked `tailscale_node`), which Traefik's allowed range must let in, with the tailnet's split DNS for the apps' domain
as this machine's own Tailscale has it, when it runs one on the same tailnet. The routes are read from the host alone,
so a route another subnet router serves reads as not served. Its path line counts how the host reaches its peers:
those with a session direct or relayed, through a peer relay or by DERP region, those online without one, its own DERP
region, and the port `tailscaled` listens on. It makes no claim about the NAT in front, which `tailscale netcheck`
measures only from ports of its own, never from `tailscaled`'s (roles/proxmox_tailscale's README). It is information,
never a problem: a relayed path is a working path, only slower. While the router keeps its rule for direct tailnet
connections (`tailscale_direct_present`, roles/opnsense's NAT stage), a port other than the rule's is a thing to do, in
roles/proxmox_tailscale's words, as its own run reports it. The admin pages gain a tailnet column: the node's own
page at its tailnet name, every other through the route, on the ports the guard allows. Not installed, not logged in,
preferences or a guard other than configured (its routes, guarded hosts or what one client alone may reach), no split
DNS for the apps' domain, and what only the admin console can fix (roles/proxmox_tailscale's own report, word for word,
bar the health warnings, which are only shown) are things to do; `tailscaled` not answering, Tailscale stopped, the
guard not loaded and a router that does not forward are problems. No other device, login or the tailnet's name is ever
kept from Tailscale's own reads (a personal tailnet's name is its owner's login): the other devices are counted, and
their DERP regions named. The guard's table names one other device, a Mac that backs up over the tailnet, by the
address `local.yml` gives it, which `--mask` hides.
What `status_tailscale_state` holds comes from roles/proxmox_tailscale's read-only `status` entry point
(`roles/proxmox_tailscale/tasks/status.yml`), which `status.yml` runs on the Proxmox host before this role: its module
`tailscale_read` runs `tailscale status --json`, `get --json`, `serve status --json`, `nft list table inet
tailnet_guard` and `sysctl -n net.ipv4.ip_forward` at once under `no_log`, and reads `/etc/default/tailscaled`, one
round trip where five tasks took 1.1 to 1.4 s each on the home host; whether `tailscaled` runs is whether `tailscale
status` answers, so no `systemctl`. It
keeps only the node's own entry and the admin-console report that role's `node.yml` prints, through the same filter
(`roles/proxmox_tailscale/filter_plugins/proxmox_tailscale.py`, `tests/unit/test_proxmox_tailscale_filters.py`). The
shapes were captured on the home host (Tailscale 1.104.2, nft 1.1.3) and on the workstation, a Mac (1.102.4), on
2026-10-22.

**The tailnet's policy**, on the Tailscale section's `Policy` line: it matches this configuration, it has changes to
write (how many), the next run refuses it (saved in the console since this setup wrote it, written by another setup,
which it names by the hash of its Proxmox host's address that names its default directory, never by the address, or
written by hand), it does not render from `local.yml`, or, without the policy client in the vault, it is rendered only,
to paste, with the file's path (a directory another setup's `setup` file names, whose policy is that setup's, is a
`local.yml` that does not render, with the role's refusal of the directory); then when this setup last wrote it and
whether the admin console's lock is on. Changes to write and a refused policy are things to do (`just deploy tailnet`,
and `just check tailnet`, which shows the differences), a policy that does not render a problem, and one that could not
be read a source not read. It comes under `policy` in `status_tailscale_state`, from roles/tailscale_policy's read-only
`status` entry point (`roles/tailscale_policy/tasks/status.yml`), which `status.yml` imports on the Proxmox host's play
after its Tailscale, delegated to this machine: a `policy_file:read` token, which can neither write the policy nor turn
the lock, the policy as HuJSON and the tailnet's settings, three calls under `no_log`, and the filter
`tailscale_policy_status`, which keeps neither the policy, its logins nor the token. The time of the last write is the
newest backup's name in `tailscale_policy_dir`, since the role backs the policy up before each write, and names the
backup so only once Tailscale has accepted the write and the policy has not read back different: a failed write's ends
`.pending`, and is left out, as are the backups of a directory whose `setup` file names another setup, which are that
setup's writes.

**A VM's backup** is ok, failed (a run since its newest backup failed it, with the reason its log gives, or the run's
own error when it failed before any VM, as a storage that cannot be activated does), missed (its newest backup is
older than the run its job was due to make, worked out from the job's next run and the period between its next two,
which Proxmox's `schedule-analyze` gives, so no calendar format is read here; never while a run is going), none yet,
left out of its job, or not read. A failed or missed backup is a problem; a job that is not on the host, is disabled,
writes elsewhere or leaves a VM out, a VM with no backup yet, and no job at all with VMs to back up are things to do
(with `status_commands`' `backup`, or `backup_target` for no job). The jobs are read from `/cluster/backup`, whose
listing alone carries each job's `next-run`; each VM's newest backup from its job's storage (`--content backup`); the
last 20 `vzdump` runs with `--source all`, so a running one too; and, in a second read, the logs of the newest three
that failed (a run with warnings made its backups), with `--limit 5000`, since a run's log defaults to 50 lines on
Proxmox. A log names each VM that failed in `ERROR: Backup of VM <id> failed - <why>`; a run that failed before any
VM started fails every VM it was to back up, with its own `TASK ERROR`. A backup may be up to two hours older than
the run due (or half the job's period, when that is shorter) before it is missed, since a daylight-saving change
between the next two runs moves the time worked out for the last one by an hour. These shapes were captured from the
home host's nightly job on 2026-10-21, the failure lines from vzdump's source. In this repository
`status_backup_jobs` is `proxmox_backup_jobs` (`group_vars/proxmox/status.yml`), so there is none without a NAS and
without `vm_backup_storage`, which the report says.

**The storage**: each storage the Proxmox host has, each Talos user volume the cluster's nodes report and each node's
`/var` is a thing to do at 80% full and a problem at 90%, and a storage that is not available is a problem. Each of
`status_budget_storages` (here the installer's storage) is shown against roles/proxmox_vm's disk budget: the disks
provisioned on it against its size, less `status_storage_headroom_gib` on ZFS, directory and BTRFS storages (here
`proxmox_vm_host_headroom_gib`), and provisioned beyond that is a thing to do.

**The NAS**: a pool not ONLINE or not healthy, 90% full, or whose last scrub found errors, a snapshot task in ERROR,
an alert at ERROR or worse, NFS or SMB not running while it has shares, a service running that `status_nas_services`
keeps stopped (with `status_commands`' `nas`), an NFS share mounted from an address that is no machine of
`status_nas_known_clients` (with `nas_clients`), and TrueNAS not ready are problems; a pool 80% full, a scrub more than
eight days past its task's threshold, a pool no scrub task scrubs, a WARNING alert, a release other than
`status_nas_release`, interface changes never committed, a disk within 10 °C of its own critical temperature (with
`nas_disk_heat`), and the NAS's clock 60 s or more from this machine's either way (with `nas_clock`) are things to do.

**A disk's errors are its pool's problem.** ZFS calls a pool not healthy (`FAILING_DEV`, which TrueNAS words "One or
more devices has experienced an unrecoverable error…") as soon as any disk of it has a read, write or checksum error, a
cache disk too, and only a spare not (`find_vdev_problem` in `libzfs_status.c` at zfs-2.3.4), so the pool's problem
names each disk with errors and its counts, `the pool is ONLINE, with errors on nvme2n1 (3 checksum): …`, with
`nas_disk_errors`, and a disk's errors are never an item of their own. The counts stay until the pool is imported again,
when the NAS reboots, or a `zpool clear`: TrueNAS 25.10.7's API has no call that clears them (none in
`api/v25_10_5/pool.py` or `plugins/zfs_/pool_actions.py`), and a shell on the NAS is no way this repository changes it,
so a repaired error keeps the pool a problem until the NAS's next boot. A critical temperature of 0 or below, or none,
is no threshold, as TrueNAS's own alert takes it (`alert/source/disk_temp.py`): such a disk is never hot and never red.

The section's lines, in order: the header; `Network`, each port that is up by its speed (Mb/s or Gb/s, from `<n>Mb/s` or
`<n>base…`, else TrueNAS's own words), the MTU when it is not 1500, and how many of the ports (physical interfaces: a
bridge, VLAN or link aggregation is none) are up, never judged; `Pools`; `Disks °C` (`Disks` when the temperatures were
not read), a line per pool, then the boot pool's and a disk in no pool, each disk with its temperature in whole degrees
Celsius (a half rounded up), yellow within 10 °C of its critical one and red at or above it, `—` for no reading, and in
brackets `gone` and a state other than ONLINE (red) and its errors (yellow), as `nvme3n1 33 (3 checksum)`; `Snapshots`;
`NFS`, with who has its shares mounted, `mounted by the Proxmox host · homeserver-worker-1`, an address that is more
than one client with how many, `the Proxmox host (2 clients)`, each client a phrase of its own, so that many wrap the
line between them, an address no machine has in red, or `mounted by nothing`; `SMB`, `Macs` and `PCs`; `Services`,
only when one runs that is to be stopped, SMB by that name, where TrueNAS's id is `cifs`; `Alerts`. A disk that is
gone (no disk at its path and its state not ONLINE) goes by the name TrueNAS last knew at its place, as `nvme2n1 (gone, unavail)`,
with no reading: the kernel may since have given that name to another disk, its replacement even, which keeps its own
line and reading. A disk at or above its critical temperature is red and nothing more: TrueNAS's own alert (Disk
Temperature Is Too Hot, critical, its serial left out) is among the alerts already. A pool whose disks have errors reads
not healthy, its state red on the `Pools` line. A read of the temperatures or of the NFS clients that failed leaves them
out of the section and is listed with the reads that failed; the NAS is read all the same. **Tailnet clients reach the
LAN masqueraded as the Proxmox host's address** (roles/proxmox_tailscale), so the NAS sees a tailnet client that mounts
a share as `the Proxmox host`: that name can stand for traffic from the tailnet too. The VM and backup shares' hosts are
the Proxmox host's own address, the very one masqueraded traffic carries, so for those only the tailnet guard
(roles/proxmox_tailscale's nftables table) and the tailnet policy's grants keep the tailnet out; the shares' hosts keep
it out of the cluster's shares, which name the worker alone. A second NFSv4 client behind the Proxmox host's address
shows as `the Proxmox host (2 clients)`, and is only shown: an NFSv3 mount says nothing of how many clients share an
address. With no machine in `status_nas_known_clients`, every client is shown by its address and none is judged.
Whatever sections are asked for, the NAS's section, what it needs and the reads that failed are the same: `just status`
shows each section as `just status <section>` does.

**A Mac's Time Machine backup** is judged by the Macs of `status_nas_macs`, each its share's name and whether it is
retired, as the configuration says, never the share: TrueNAS disables a pool's shares when the pool is exported, and a
share can be turned off by hand, while the Mac goes on wanting its backups. For a Mac that backs up, a disabled share or
a missing dataset is a problem, since the Mac cannot back up (with `status_commands`' `nas`), and so is a backup at 90%
of its quota or more: should the snapshots fill the quota, writes fail inside a disk image that still shows free space.
A backup at 80% of its quota or more (`time_machine_quota`), one whose newest backup is ten days old or more and one
with no completed backup yet (`time_machine`), and a Mac the NAS has no share for yet (`nas`) are things to do. A late
backup is never a problem, since a laptop travels, and a disabled share's backup is neither late nor never completed:
the problem says why, and its time is not read. A retired Mac's share is never late or full, but one still enabled is a
thing to do (`nas`), since the NAS play disables it; a share no Mac names is listed and never judged. TrueNAS raises no
quota alert of its own for a dataset whose refquota is smaller than its quota, as each Mac's is in this repository, so
this is the one warning that the snapshots are filling their room. The report's `Macs` line shows each backup's age, its
use against its quota, in yellow from 80% and red from 90% as a pool's bar is, and what its snapshots hold, which the
first months after a Mac's backup fills up are watched for. A retired Mac's share reads `retired` (`retired, share
enabled` while it is), a Mac's share the NAS does not have `no share yet`, one without its dataset `dataset missing`, a
disabled one `share disabled` in place of its age, and a share no Mac names `not configured`, its name in cyan.

**A PC's Veeam Agent backup** is judged by the PCs of `status_nas_pcs` by the Macs' rules, in its own words: a disabled
share or a missing dataset a problem, 90% of its quota a problem and 80% a thing to do (`windows_backup_quota`), no
backup file yet and a newest one ten days old or more things to do (`windows_backup`), a PC the NAS has no share for yet
and a retired PC's share still enabled things to do (`nas`). Nothing on a plain share marks a finished backup, so its
time is when its newest backup file was **written**: the newest modification time of a full backup (`.vbk`) or an
increment (`.vib`) in the share or in a folder directly under it, where Veeam Agent keeps each job's files. It proves a
run wrote a file, never that the run succeeded, which Veeam Agent's own log says on the PC (event 190), and the report
words it so: `its newest Veeam backup file was written 11 d ago`, and `backup written 5 h ago` on the `PCs` line. The
chain's metadata (`.vbm`), which every session updates, a failed one too, is never read, nor any other file, such as a
disk image copied to the share by hand. The read is `truenas_info`'s, handed the PCs' shares by name
(`truenas_status_veeam_shares`), since TrueNAS cannot tell a PC's plain share from any other: it lists the share and
each folder in it (`filesystem.listdir`, names and types alone) and reads each backup file's time (`filesystem.stat`),
last, each call within 10 seconds, about one call per folder and file, some 50 ms each on the home NAS. A call that
fails ends that share's read: the reads that failed say why (`the PCs' newest backups: …`), the PC's line says `age not
read`, never `no backup yet`, and its backup is neither late nor missing, while its quota is still judged from its
dataset. A disabled share or a missing dataset is never read, and a share named that the NAS does not have is a PC
without a share yet.

**A NAS that answered at its bootstrap address** has lost its static one: `status_nas_static_address`, the first
address the NAS is tried at, did not answer and the next did, in this repository the bootstrap lease
(`truenas_api_hosts`, `group_vars/nas/connection.yml`). The header then reads `TrueNAS 25.10.7 at <address>
(bootstrap)`, the JSON's `nas.bootstrap` is true, and it is a thing to do, which `just deploy truenas` deals with
(`status_commands`' `nas`), since the NAS play gives the NAS its static address. Empty, as in a setup that has only
the bootstrap address, it compares none.

**The router**: Unbound not running, and Dnsmasq not running once it serves the LAN, are problems (with
`status_commands`' `router`), and so are a reserved machine leased an address other than its reserved one and its
reserved address leased to another machine: on 2026-12-29 the router leased both cluster nodes new addresses, and the
report said only that the cluster's API timed out. A release of a series roles/opnsense was not tested on
(`status_router_series`, the role's `opnsense_tested_series`, on which alone it changes the router's DNS records and
DHCP; with `router_release`), a privilege the key lacks (`router_privileges`; on such a series no command, since
roles/opnsense refuses a grant there), updates waiting or a last check that failed (`router_update`), the clock 60 s or
more from this machine's either way, a file system 80% full (a problem at 90%), ISC's DHCP serving the LAN while the
setup gives the DHCP to Dnsmasq (`router_dhcp`: the takeover is not done), a reserved machine without a lease whose VM
runs, a configuration that changed since its newest backup, or has none (`router`), and a newest backup the router's
history no longer holds, restored or reinstalled by hand or past the revisions it keeps, which roles/opnsense's backup
stage refuses to back up (`router_backup`: the restore or the acceptance that stage names, never a `just deploy router`
that refuses), are things to do. ISC counts as serving while its plugin, `os-isc-dhcp`, is installed and Dnsmasq does
not run: the two cannot serve the LAN together, and only a takeover whose removal failed leaves the plugin beside a
running Dnsmasq; which interfaces ISC serves is in the router's configuration revisions, whose content `just status`
never reads. A reserved machine without a lease whose VM is stopped is only shown, and so is one that is no VM of this
setup's, the NAS or the Proxmox host, which keeps the static address its reservation also holds and never asks the DHCP
(the 2026-12-29 interrogation found every run telling both they might be off, in the report that had just read them);
the VMs come from the Proxmox host's by name, so `just status router` reads the Proxmox host too (`section_sources`):
the router's section, what it needs and its reads that failed are the same in `just status` and `just status router`.
The leases are judged only once Dnsmasq serves the LAN; before the takeover the section says there are none yet. Its
lines: the header (the release, the address that answered, the uptime); `Updates` (none or how many wait, a major
release offered, when the router last checked, or that it has not since it booted); `System` (load, memory, each file
system with its bar, the clock when it is off); `Services` (Unbound, then Dnsmasq or ISC's DHCP); `Leases`, each
reserved machine by its name and the addresses leased it, red where one is not its reserved address, and Home Assistant,
which takes its address from the pool, by the one leased it, a phrase too long for the line wrapping between its parts;
`Backup` (the running revision, older than it, or not in the router's history, and when it was made); and a `Not read`
line for each privilege the key lacks. The admin pages gain OPNsense's, after TrueNAS's.

Memory is Proxmox's view, the host's, for a VM that is no cluster node: with ballooning off, as on every VM here, PVE 9
shows the host's PSS, every page the guest has touched, and the text marks it. A node's memory and disks are the
guest's own, from kubelet's statistics (`kubectl get --raw /api/v1/nodes/<node>/proxy/stats/summary`), since Talos's
guest agent lists no filesystem: its memory is the working set against the working set plus what is available, its
disks `/var` and each Talos user volume that a claim lies on, which reports the volume's whole filesystem, named by
its mount in `status_cluster_volumes`.

## Variables

| Variable | Default | Meaning |
|---|---|---|
| `status_source` | `""` | What the host is: `proxmox`, `cluster`, `nas`, `router`; empty reads nothing |
| `status_types` | `[]` | The report's sections to show (`admin`, `vms`, `nas`, `router`, `storage`, `cluster`, `apps`, `tailscale`, `backups`), in that order; empty means every one |
| `status_vms` | `[]` | This setup's VMs, each `{vmid, name, made_by, start, guest_agent, node, app}`; every other VM is shown as Proxmox sees it, never judged |
| `status_setup` | `{}` | What the setup has, `{nas, cluster, home_assistant, router}`, for the report's first line |
| `status_budget_storages` | `[]` | Storages whose disk budget the report shows |
| `status_storage_headroom_gib` | `0` | GiB of a ZFS, directory or BTRFS storage kept out of its budget for the host |
| `status_reboot_required_file` | `""` | The file that says the host waits for a reboot; empty does not look |
| `status_backup_jobs` | `[]` | This setup's backup jobs, as roles/proxmox_backup takes them (`{id, schedule, storage, vmid}`), checked against the host's |
| `status_cluster_kubeconfig`, `status_cluster_talosconfig` | `""` | The credentials the cluster is read with |
| `status_cluster_server` | `""` | The API server the kubeconfig must name; empty checks nothing |
| `status_cluster_nodes` | `[]` | The nodes, each `{name, role}`, whose kubelet statistics are read |
| `status_cluster_apps_path` | `""` | The path under which Flux's Kustomizations apply the apps |
| `status_cluster_annotation` | `""` | The annotation in which `just suspend` records an app's replicas |
| `status_cluster_database_label` | `""` | The label (`key=value`) of an app's database |
| `status_cluster_volumes` | `{}` | The nodes' own volumes to show, `{mount path: name}` |
| `status_cluster_settings` | `{}` | The settings ConfigMap, `{namespace, name, allowlist}`; empty reads none |
| `status_cluster_alertmanager` | `{}` | Alertmanager's pod, `{namespace, pod}`; empty reads no alert |
| `status_cluster_flux_url`, `status_cluster_flux_ref` | `""` | The repository and branch Flux syncs |
| `status_cluster_pins` | `{}` | The versions pinned, `{talos, kubernetes}` |
| `status_cluster_request_timeout` | `10` | Seconds kubectl waits for the API server |
| `status_cluster_snapshot_dir` | `""` | The directory of the etcd snapshots, each `<anything>-<UTC time>.db`; empty shows none |
| `status_nas_state` | `{}` | What `truenas_info` returned with its `status` option, or its failure |
| `status_nas_static_address` | `""` | The address the NAS is to answer at, its static one, the first it is tried at; one that answered at another, its bootstrap lease, has lost it, a thing to do; empty compares none |
| `status_nas_release` | `""` | The TrueNAS release (major.minor) the NAS's configuration is written for; empty compares none |
| `status_nas_macs` | `[]` | The Macs that back up to the NAS with Time Machine, each `{share, retired}`, which each Time Machine share is judged by; empty judges none |
| `status_nas_pcs` | `[]` | The Windows PCs that back up to the NAS with Veeam Agent, each `{share, retired}`, which each of their shares is judged by; empty judges none |
| `status_nas_services` | `{}` | The NAS's services as its configuration keeps them, `{name: {enabled, state}}` as roles/truenas takes them; one running that is to be stopped is a problem; empty judges none |
| `status_nas_known_clients` | `{}` | The machines of this setup, `{address: name}`, which name who has the NFS shares mounted; any other address is a problem; empty judges none |
| `status_router_state` | `{}` | What `opnsense_status` returned (roles/opnsense's `status` entry point), or its failure |
| `status_router_series` | `[]` | The OPNsense release series (major.minor) roles/opnsense was tested on; a router on another is a thing to do; empty compares none |
| `status_router_dhcp` | `false` | Whether the setup gives the LAN's DHCP to the router's Dnsmasq, whose service and the reserved machines' leases are then judged |
| `status_proxmox_run_dir` | `""` | Where Proxmox keeps a `<vmid>.pid` for each VM running on the node, which says whose day's history to read; empty reads that of `status_vms` alone |
| `status_proxmox_api_url` | `""` | Proxmox's API on the host itself, its `api2/json` root on the loopback address; empty makes no API read, and the host is not read |
| `status_proxmox_token_id`, `status_proxmox_token_secret` | `""` | The Proxmox API token (`<user>@<realm>!<name>`) and its secret (`no_log`); no secret makes no API read |
| `status_proxmox_api_cert_files` | `[]` | The files that may hold the certificate the API serves, the first that exists taken; the token goes only to a connection serving it |
| `status_tailnet_dns` | `false` | Whether the cluster's play also reads this machine's view of the tailnet's DNS, for where the tailnet sends the apps' domain |
| `status_tailscale_state` | `{}` | The Proxmox host's Tailscale, as roles/proxmox_tailscale's `status` entry point records it, with the tailnet's policy under `policy` as roles/tailscale_policy's records it; empty when it is off |
| `status_upgrades_kept_file` | `""` | main and report: the file on this machine, an absolute path, that keeps the upgrade simulation's last answer and key; empty keeps none, and it always runs |
| `status_upgrades_state_paths` | `[]` | The files and directories on the host whose names, sizes, times and inodes key the simulation's answer, through symbolic links |
| `status_parallel` | `null` | How many reads run at once on a host; null runs as many as the host has CPUs, 8 at most |
| `status_timeout` | `30` | Seconds each read may take |
| `status_hosts` | `[]` | report: the hosts whose findings it puts together |
| `status_source_hosts` | `{}` | report: the reading play's hosts by source (`proxmox`, `cluster`, `nas`, `router`); a source the setup has whose list is empty was not read because the inventory has no host for it, which the report says, with `status_commands`' `inventory` |
| `status_report_file` | `""` | report: where it writes the report as JSON; empty writes none |
| `status_color` | `false` | report: whether the text is in colour |
| `status_quiet` | `false` | report: whether it shows no text |
| `status_mask` | `false` | report: whether every IPv4 and IPv6 address in the text reads `<addr>`; the file keeps them |
| `status_read_at` | `""` | report: when the report was read, as its first line says it; empty takes now |
| `status_now` | `0` | report: when the report was read, in seconds since the epoch, which its ages count from; 0 takes now |
| `status_probe_apps` | `true` | Whether each host's play asks the addresses of the apps it found from this machine |
| `status_probe_timeout` | `5` | Seconds each lookup and request may take |
| `status_admin` | `[]` | report: the admin pages it lists, each `{name, url}`; `tailscale_node: true` marks the page the Proxmox host serves itself |
| `status_commands` | `{}` | report: the commands it suggests, by purpose (`upgrade`, `proxmox_token`, `pveproxy`, `reboot`, `ssh_password`, `two_factor`, `resume` with `{names}`, `talos_upgrade`, `credentials`, `allowlist`, `secrets`, `nas`, `nas_release`, `nas_network`, `nas_clock`, `nas_disk_heat`, `nas_disk_errors`, `nas_clients`, `time_machine`, `time_machine_quota`, `windows_backup`, `windows_backup_quota`, `router`, `router_privileges`, `router_update`, `router_release`, `router_dhcp`, `router_backup`, `backup`, `backup_target`, `etcd_snapshot`, `tailscale`, `tailscale_login`, `split_dns`, `tailnet_policy`, `tailnet_policy_check`, `inventory`) |

## In this repository

This repository's `status.yml` reads the Proxmox host (and its Tailscale), the cluster, the NAS and the router at once
(`strategy: free`), then reports, with `group_vars/all/status.yml` (the VMs this repo makes, the same the nightly
backup covers; the Macs `local.yml`'s `timemachine_backups` backs up to the NAS, as `status_nas_macs`, and the PCs of
its `windows_backups`, as `status_nas_pcs`; the Proxmox host and the cluster's nodes by the addresses `local.yml` gives
them, `proxmox_address` and `kubernetes_node_addresses`, as
`status_nas_known_clients`; the admin pages; the commands), `group_vars/proxmox/status.yml` (the API on the host's
loopback with the project's token, from `group_vars/proxmox/connection.yml`, the node's certificate files, and the paths
that key the kept upgrade simulation; the installer's storage, its headroom, Debian's reboot flag, qemu-server's run
directory, the nightly backup job roles/proxmox_backup keeps, the Tailscale state roles/proxmox_tailscale read),
`group_vars/kubernetes/status.yml` (the credentials roles/talos writes in `talos_config_dir`, the apps as
roles/app_scale finds them, the worker's user volumes, the settings roles/flux_bootstrap keeps, Alertmanager's pod, the
pins, the tailnet's DNS whenever the Proxmox host runs Tailscale, where roles/talos keeps the etcd snapshots, and every
read at once) and `group_vars/nas/status.yml` (what roles/truenas's `status` entry point read, the first of
`truenas_api_hosts`, the static address, as `status_nas_static_address`,
`truenas_supported_version`, the release that role is written for, in scope through `status.yml`'s import of it, and
`truenas_services` with the SMB service, `cifs`, from `truenas_smb_service`, which the SMB stage keeps and the services
stage refuses, as `status_nas_services`, and the PCs' shares, as `truenas_status_veeam_shares`, which the read is
handed) and `group_vars/router/status.yml` (what roles/opnsense's `status` entry point read, `opnsense_tested_series`,
the series that role was tested on, in scope through `status.yml`'s import of it, and whether `opnsense_dhcp` gives the
LAN's DHCP to the router). `status_source` is `proxmox` on the Proxmox host, `cluster` on `homeserver-k8s`, `nas` on
`truenas` and `router` on `opnsense`, the last three empty without a cluster, a NAS or a router. `status_vms` is the
same list of
VMIDs as `vm_backup_vmids` (the cluster's nodes, Home Assistant's, and `local.yml`'s `vm_backup_extra_vmids`), which
`test_status_reports_on_the_vms_the_backup_covers` (`tests/policy/test_roles.py`) checks in each setup. Each of
`status_nas_macs` is a Mac by the share `tm-<name>` that `group_vars/nas/timemachine.yml` hands the NAS for it, retired
as `local.yml` says, and each of `status_nas_pcs` a PC by its share `wb-<name>` (`group_vars/nas/windowsbackup.yml`),
which `test_status_reads_the_nas_as_its_play_reaches_it` checks against the shares the NAS is handed.

Its plays: the first, on localhost, says what the report is of in `status_settings` (the setup, the sections, when it
was read, the admin pages, the commands, the reading play's hosts by the report's label for each), tagged `always`,
since the report play reads them whatever tasks are chosen. The reading play asserts `nas_section_error`,
`kubernetes_settings_error`, `haos_settings_error` and `router_settings_error` first, then imports roles/truenas's,
roles/opnsense's, roles/proxmox_tailscale's and roles/tailscale_policy's `status` entry points, each only when a section
shown needs its source (the filter `status_sources`), then runs this role. An inventory made before the router group has
no router host: the reading play's pattern names the group only when the inventory has it, so Ansible never warns of it,
and with `opnsense_address` set the report says the router was not read because the inventory has no host for it, and
what to add (the report play passes the first play's hosts by source, `status_source_hosts`; the NAS and the cluster are
told the same way). It has no `any_errors_fatal`: Ansible takes a host that does not answer, which every read ignores
(`ignore_unreachable`), for an error under it and ends the whole run there (seen in the tests). A host refused before
or during its reads (an input check, or `status_read` refusing a command) leaves no `status_found` instead, and the
report play then ends without a report (`meta: end_play`), so there is never half a report. The report play writes to
`.cache/status/report.json` beside the playbook, with `status_read_at` and `status_now` from `status_settings`, so that
it prints the same text as the callback.

`just status` runs `status.yml` as a dry run (`--check`) with the stdout callback
`callback_plugins/homeserver_status.py` and keeps no log. Its sections come first (`just status vms storage`),
checked by the recipe against `status_sections` in the justfile, where a section it does not have is refused with 3
before anything runs, and again by the role, then passed as `-e '{"types": "<names>"}'`. ansible-playbook's arguments
follow `--` (`just status -- -e status_probe_apps=false`): before it, just reads a word that begins with `-` as one
of status's own options and refuses one it does not have. **The exit code comes from the report's file, not from
Ansible**, since `ansible-playbook` sets its own from task results and no callback can change it: the recipe removes
the file, runs the playbook, and exits with the file's `exit` (0, 1 or 2), or with 3 when the run itself failed or
wrote no report. just passes the recipe's code on as its own (`[no-exit-message]`, so it adds no line of its own), so
`just status` exits 0, 1, 2 or 3; the code also ends the report's last line and is `--json`'s `exit`. `--json` prints
the report's file alone on stdout. The recipe sets `STATUS_COLOR` on a terminal without `NO_COLOR`, `STATUS_LIVE` on
a terminal without `--json` whose `TERM` is not `dumb`, `STATUS_QUIET` with `--json`, and `STATUS_MASK` with `--mask`.

**`--mask`** shows every IPv4 and IPv6 address in the text as `<addr>`, for a report pasted where others read it, such
as a pull request's description: the report play's text (`status_mask`, the filter's `mask_addresses`) and, on a
terminal, the callback's blocks alike, each piece of a line masked before its colour, so that a colour's code never
hides an address. A port, a prefix length, brackets and a zone stay (`https://<addr>:8006`, `<addr>/24`,
`[<addr>]:8006`), and so does what only looks like an address, a time, a version or four numbers past 255: each
candidate is masked only when Python's `ipaddress` takes it for one. A column after an address may move, since
`<addr>` is shorter. The report's file, and so `--json`, keeps every address.

The callback prints the report task's text with one line above its last, the exit line, saying for each host the
reading play ran on whether it answered and was read and how long it took (a host with nothing to read in this setup,
such as the NAS's without a NAS, is left out of it); every failure and unreachable host on stderr, and nothing else of
Ansible's; and nothing on stdout with `STATUS_QUIET`. With `STATUS_MASK`, what it prints of the report, live or not,
has every address as `<addr>`; its own lines and stderr have none to mask but Ansible's own failures, left as they
are. **On a terminal** (`STATUS_LIVE`) it prints the report itself,
block by block (the filter's `blocks`, which its `text` joins), from the same filter, which it loads by path from
`roles/status/filter_plugins/status.py` beside the playbook, and the settings the first play says, which the report
play then uses too: the head at once, then each section in the report's fixed order as soon as every source it is
worked out from is read (`section_sources`; `SOURCE_HOSTS` says whose findings say each source, and the Proxmox host
says its Tailscale first, in `status_early`) and every section before it is printed,
then, once every host is read, the failed reads, what needs attention, the line naming the sections, the line on what
was read and the exit line.
Below what is printed, a line per section still to come (a spinner and the hosts it waits for, or, for one already
read behind an unfinished one, its problems and things to do, from the report's per-section `counts`), one for what
needs attention and the line on what is read are redrawn in place by the live region every live output shares
(`filter_plugins/live_region.py`), until the report replaces them; on a terminal too short for them, the last alone.
The callback holds Display's lock while the findings change, so finishing the region never waits for its spinner's
thread, which may be waiting for it. A section printed early is the one the report play's own text has, since it
depends on nothing else. After a host fails (a refusal) nothing more is printed, and the run ends without a report.
Without the filter, the sections are shown at the end, and the callback says so on stderr.

## Tests

- `tests/unit/test_status_filters.py`: the filter (parsing, report and text are pure functions), with the shapes
  captured on 2026-10-21 from a Proxmox VE 9.2 host and the Talos cluster on it (the cluster's from the NUC), written
  out with made-up names, addresses and sizes. `test_each_section_depends_only_on_its_sources` removes every other
  source in turn and compares each section, which is what lets the callback print it early. A NAS that answered at
  another address than its static one says so in its header and is a thing to do, and one that answered at its static
  address, or has none configured, neither (`test_a_nas_that_answered_at_its_bootstrap_address`). `--mask`'s
  `mask_addresses` masks every IPv4 and IPv6 address, its port, prefix length, brackets and zone kept, and leaves a
  time, a version, a number past 255 and a MAC (`test_mask_addresses`); the masked text has no address left, in colour
  too, the same lines otherwise, and the report keeps them
  (`test_the_masked_text_has_no_address_and_the_report_keeps_them`). The Time Machine tests judge
  each share by the Macs configured: a retired Mac's share never late or full whatever its state, and a thing to do
  while still enabled (`test_a_retired_mac_is_never_late_or_full_whatever_its_share`), an active Mac's disabled share
  and missing dataset problems, a Mac without a share a thing to do, and a share no Mac names listed and never judged,
  nearly full and never backed up (`test_each_share_is_judged_by_the_macs_configured`); each threshold at its edge,
  exactly 80% and 90% of the quota and exactly ten days a thing to do or a problem, 79.9%, nine days and 23 hours and no
  quota at all nothing; and the `Macs` line's colours, plain, yellow and red as a pool's bar. The PCs' tests hold the
  same rules in the PCs' words (`test_what_a_pcs_backup_needs`,
  `test_a_retired_pc_is_never_late_or_full_whatever_its_share`), a PC whose files were not read among the reads that
  failed, `age not read` on its line and never late or without a backup, its quota still judged
  (`test_a_pcs_files_not_read_leave_its_age_unknown_never_missing`), and the `Macs` line before the `PCs` line. The
  NAS's details: the
  `Network` and `Disks` lines exactly, each disk by pool, the boot pool's and one in no pool, with no serial or model in
  the JSON; a reading exactly 10 °C below its critical temperature (and 70.5 against 81, shown as 71) a thing to do in
  yellow, 11 below nothing, at or above it red and nothing more, and none without a critical temperature or with one of
  0 or below (`test_a_disk_near_its_critical_temperature`, `test_a_disk_without_a_critical_temperature_is_never_hot`); a
  disk's errors and state on its line, wrapped under the first disk, and named in its pool's problem, never an item of
  their own, the pool not healthy as ZFS makes it: DEGRADED by a faulted disk, or ONLINE with errors ZFS repaired
  (`test_a_disks_errors_are_its_pools_problem`); a refused temperature read, the disks listed without readings and the
  read named among the reads that failed; a gone disk beside its replacement of the same name, each on its own
  (`test_a_gone_disk_hides_no_disk_of_its_name`); each port's speed from TrueNAS's words; no client, this setup's
  machines, an unknown client (a problem, in red), and no machine configured (shown, never judged); many clients
  wrapping the NFS line between them (`test_the_nfs_line_wraps_between_clients`); the NFS clients not read; a service
  running though configured stopped, alone or beside SMB, which the text calls SMB and the JSON `cifs`, and none without
  the configuration; a clock 60 s ahead or behind a thing to do, 59 s either way nothing; and the section's lines in
  order within 100 columns. `test_just_status_shows_the_nas_as_just_status_nas_does` holds `just status` to the union of
  its sections: the NAS's block, its attention items and counts, and the reads that failed are the same with `nas` alone
  and with every section. The Tailscale path line, relayed behind a NAT that gives each destination its own port, direct
  behind one that keeps one port, no UDP, a peer relay, and NAT not measured, is never a thing to do
  (`test_the_path_line_is_information`), and a port other than the router rule's is one, in the Tailscale section alone
  and in every section (`test_a_port_the_router_rule_does_not_name_is_to_do_in_every_view`). The router's: what its
  status read returns, worked out by `status_router`; a healthy router needing nothing; one not read a source not read;
  a series outside `status_router_series`; a privilege the key lacks (its parts not read, the grant's command, none on
  an untested series, where the grant is refused); each of the update check's outcomes (never since it booted, packages,
  sets, a mirror that failed); a file system at 79, 80, 89 and 90%; the clock 59 s either way nothing and 60 s a thing
  to do; Unbound or Dnsmasq stopped; ISC still serving, which judges no lease, and an idle ISC plugin beside a running
  Dnsmasq, which judges them; a reserved machine leased elsewhere and its address taken (2026-12-29's case), within the
  report's width with the longest names and addresses; one without a lease, a stopped VM or no VM of this setup's shown,
  a running one a thing to do; no backup, one older than the running revision, or one the router's history no longer
  holds (the restore or the acceptance); a source the inventory has no host for, each of the four, said so; a read that
  failed among the reads that failed; the setup line naming it; and
  `test_just_status_shows_the_router_as_just_status_router_does`, the union rule for its section. Root's sign-in: each
  pair of sshd's settings that takes its password or does not (`test_whether_sshd_takes_roots_password`), each kind of
  second factor, one switched off and another user's (`test_root_pams_second_factor`), and neither judged when it was
  not read (`test_a_sign_in_not_read_is_never_judged`).
- `tests/unit/test_opnsense_status.py`: roles/opnsense's `opnsense_status`, against a scripted API built from
  `fake_opnsense.py`'s answers: the uptime in another language than English, the load, the last check's time read in
  the router's offset (5 h 45 m too), the updates counted by distinct name or by set, a failed check, the memory and
  file systems with no device name, each reserved machine's leases by its MAC with no MAC returned (another address,
  its address taken, IPv6 ignored), the backups' order agreeing with roles/opnsense's own, a newest backup the history
  no longer holds being what the backup stage calls diverged, the reads' order with GETs
  alone, a refused privilege leaving its parts out, the first read's failure (401, nothing answering, another
  certificate) failing the module and a later one only its part, the `Date` header kept, and the privilege names
  agreeing with roles/opnsense's map and the fake's ACL.
- `tests/unit/test_truenas_modules.py`: `truenas_info`'s `status` read, against a scripted API that records each call's
  parameters and answers alike whatever they filter on: `sharing.smb.query` once, one `pool.snapshot.query` with exactly
  the fast path's filter and select, for the enabled Time Machine shares on a dataset, and none without one
  (`test_no_snapshot_is_read_without_an_enabled_time_machine_share_on_a_dataset`); each backup's time from its own
  dataset's snapshots, though another Mac's is newer, a disabled share's never read, a time in 2100 or in the year 10000
  ignored, and a share whose path names no dataset said so, without sizes
  (`test_each_time_machine_backup_is_its_own_datasets_newest`); each PC's newest backup file, the share and each folder
  directly in it listed by name and type, never a dot folder or one deeper, each `.vbk` and `.vib` read whatever the
  case of its extension, never the `.vbm`, a disk image, its checksum, a dot file or a link, a time in 2100 ignored, a
  disabled share, a missing dataset and a name the NAS has no share of not read
  (`test_each_pcs_newest_backup_file_is_read`, `test_no_file_is_read_without_an_enabled_pc_share_on_a_dataset`), and a
  listing or a time refused, timed out or null ending that share's read with why, the rest of the NAS whole
  (`test_a_pcs_files_that_cannot_be_read_leave_the_rest_whole`); each pool's disks, a gone one by the disk TrueNAS knew
  there or its guid, a cache disk too; every disk's temperature, `disk.temperatures` asked `[]` and `true`; the NFS
  clients' addresses once each, without their ports, with how many live clients each is, two NFSv4 clients behind one
  address, and none that is courtesy, expirable or unconfirmed, `nfs.get_nfs4_clients` asked for `info.address` and
  `info.status` alone; the clock with this machine's during the read; the three reads last, each given 10 s; and no
  model, vdev name, MAC, client's own name or open file returned. TrueNAS's alerts as its sources word them, each serial
  and model by the disk's device name, a gone disk's by the name TrueNAS last knew there, the NAS's serial and a model
  alone left out (`test_no_alert_keeps_a_disks_serial_or_model`), and a serial matched whole, never inside a longer one
  (`test_a_serial_is_matched_whole`). A refused `disk.temperatures`, `nfs.get_nfs3_clients` (after which
  `nfs.get_nfs4_clients` is not asked) or `nfs.get_nfs4_clients` leaves its part null and says why, the rest whole
  (`test_a_read_that_fails_on_its_own_leaves_its_part_out`), and so does one that times out
  (`test_a_read_that_times_out_leaves_its_part_out`) or answers null
  (`test_a_null_answer_is_said_among_the_reads_that_failed`).
- `tests/unit/test_status_callback.py`: the callback's `Progress`, which is pure: the sections in order whatever host
  answers first (the router's section waiting for the router and the Proxmox host), the lines below them, and that
  what it prints in the end is the report play's own text, masked too (`test_masked_on_a_terminal_too`).
- `tests/unit/test_status_read.py`: the read list, every form allowed and others refused, and the parallel runs, as
  many as the machine has CPUs, 8 at most, unless told, and a command's own time; the API read list likewise, against
  an HTTPS server in the test's process: the data as `pvesh` prints it, an agent's reply unwrapped, a failure's
  reason, a refused token, and no request at all to a server with another certificate, nor without a certificate
  file, a token or an https address; and the kept simulation: its key following each file it depends on (one
  added, grown or touched, a file rewritten with its old time, symbolic links, a name that is not UTF-8), the host and
  the command, the kept answer used while the key holds and only for the simulation, and a key that cannot be made only
  running it.
- `tests/unit/test_status_write_json.py`: the action plugin that writes the report and the kept answer: its modes, the
  text the copy module wrote, a dry run that writes nothing, and a failed write that leaves the old report whole.
- `tests/unit/test_status_probe.py`: the probe, against servers in the test's process, and in a process of its own with
  a lookup that takes a minute, which neither its answer nor its end may wait for.
- `tests/policy/test_roles.py`: `test_status_reads_only_through_status_read` keeps every other task of the role to a
  short list of modules, delegated to localhost alone, and the report entry point's two writes, its own action, to
  `status_report_file` and `status_upgrades_kept_file` alone; `test_status_reads_the_nas_as_its_play_reaches_it`, that
  `status_nas_static_address` is the first address the NAS play tries, the static one, that `status_nas_macs` names the
  shares the NAS is handed for `local.yml`'s Macs, retired as it says, and `status_nas_pcs` and
  `truenas_status_veeam_shares` those it is handed for its PCs, that
  `status_nas_services` is `truenas_services` with SMB's state as the SMB stage keeps it, without a Mac and with one,
  and that `status_nas_known_clients` names the Proxmox host and each node by `local.yml`'s addresses;
  `test_status_reads_the_router_as_its_play_reaches_it`, that the router is read only with one and only when a section
  shown needs it, through roles/opnsense's own connection settings, judging the DHCP only when the setup gives it to
  the router, with `router_settings_error` asserted first; and
  `test_status_commands_name_every_command_the_report_raises`, that `status_commands` gives exactly the keys the filter
  asks for.
- `tests/integration/test_status.py` runs the real `status.yml`, callback and `just status` in a scratch tree against
  the fake Proxmox host, its API (`fake_pve_api.py`, an HTTPS server per test that answers from the fake host's own
  routes and state, wraps the agent's replies in `result`, refuses a request without the token and logs whether each
  carried it), the fake cluster and, in `local.yml.example`'s setup, `fake_truenas.py` (`fake_kubectl.py` lists the
  kinds the role reads, makes pods up from the Deployments and answers kubelet's statistics and amtool, `fake_talos.py`
  answers `git ls-remote`), with HOME and the credentials the test's own. It checks the exit codes, `--json`, another
  cluster's kubeconfig, a stopped cluster, a host that refuses the connection, probes that get no answer, a NAS that
  does not answer or presents another certificate, a NAS whose static address does not answer while its bootstrap one
  does (127.0.0.2, where nothing listens, tried first: `test_a_nas_at_its_bootstrap_address`), one login to the NAS with
  nothing but reads and no secret in the
  report, the Macs' Time Machine backups judged by `timemachine_backups` (`sharing.smb.query` once, one
  `pool.snapshot.query` whose parameters the fake's call log shows, none without a Time Machine share, a retired Mac's
  share listed, and laptop's backup late while desk's is an hour old: each Mac's time from its own dataset), the PCs'
  beside them (`test_the_pcs_backups_are_read_from_the_nas`: the share and its job's folder listed, the backup files'
  times read and never the metadata's or a disk image's, a retired PC's share not read, the `PCs` line after the `Macs`
  line, then a late one), no file read without a PC, the NAS
  section's details (`test_the_nas_sections_details`: the `Network`, `Disks`, `NFS` and `Services` lines exactly and in
  order after the header, matched whether or not it gives the address the NAS answered at, a hot disk, one with checksum
  errors and its pool's problem naming them, ssh running, two NFSv4 clients behind the Proxmox host's address, an NFS
  client of no machine of this setup and one gone quiet, courtesy, which no longer counts, and the clock 95 s behind,
  each item with what deals with it from `status_commands`, the three new reads once each with their parameters, and no
  disk's serial or model, NFS client's name or open file in the report; then the temperatures and the NFSv4 clients
  refused, the NAS read all the same without them, saying so), TrueNAS's alerts that quote a disk's serial or model, a
  disk at its critical temperature, a failed SMART self-test and a pool degraded by a gone disk, each by the disk's
  device name in the text, the report and `--json`, and the gone disk on the `Disks` line by the name TrueNAS last knew
  there (`test_no_disks_serial_or_model_reaches_the_report`), a failed and a not yet made backup with the reason from
  the run's log (`fake_pve.backup_run` seeds runs as vzdump leaves them), the host's Tailscale through
  `fake_tailscale.py` (after `fake_pve_bin` on PATH: a served and an unapproved route, `tailscaled` down, and no other
  device's or the tailnet's name in the report; the path line and the port tailscaled listens on, and neither the host's
  public address nor a peer's in the report), each of the four setups' sections and
  attention list against what it should have, every Proxmox read but the two listings made through the API with the
  token and the token in nothing
  written or printed, a token missing or refused (the host not read, the runbook as the thing to do), a server with
  another certificate sent nothing, the upgrade simulation kept and answered from on the next run while its package list
  is unchanged (the fake's `apt_get_runs` count), simulated again when the list changes and kept anew, a run that reads
  no upgrades leaving the kept file as it was, and that no fake's state changes. It also runs `just status` on a
  pseudo-terminal, replays what it wrote through `tests/vt.py`'s terminal and compares the result with the piped report,
  with no frame wrapped and no sequence a terminal would not know; and `just status --mask`, piped and on a terminal,
  with no address of the plain run's left and the same lines, while `--json` keeps them
  (`test_mask_shows_no_address_and_the_report_keeps_them`). Against `fake_opnsense.py` (a fixture of its own, as
  `test_opnsense.py` runs it, its calls logged): the router read with a GET of each of its reads and nothing else, no
  secret and no MAC in the output or the report, its section's lines, the Proxmox host reserved at its static address
  needing nothing; a node leased another address than its reserved one (exit 1, `just deploy router`) on a router of a
  series roles/opnsense was not tested on, which proves `opnsense_tested_series` reaches the filter through
  `status.yml`'s import; and an inventory made before the router group, with a router, the router not read for want of a
  host, and nothing sent to it. A router that does not answer, a key without "Lobby: Dashboard" and an idle os-isc-dhcp
  beside Dnsmasq are the filter's and the entry point's unit tests, and the grant of "Lobby: Dashboard" through
  `router.yml` is `test_opnsense.py`'s privileges test.
- The fake NAS's alerts, scans and topology follow TrueNAS 25.10's API reference, not a capture (the home NAS's key was
  not at hand). It reports the used and available space of any dataset its state's `space` names, and what a dataset's
  snapshots hold from `snapshot_space`. It answers `pool.snapshot.query` from the snapshot names in its state, with the
  `=`, `^` and `in` filters, and follows TrueNAS's fast path as `plugins/zfs_/snapshot.py` has it at TS-25.10.7: a
  select of `name` alone, filtered on name, pool or dataset alone, reads no property, so its entries have none, and
  asked nothing more than that select and `=` or `in` on pool or dataset, it returns libzfs's entries whole. Its disks,
  NFS clients, links and clock follow TrueNAS 25.10.7's middleware source: each pool's topology with the `disk` and
  `device` `pool.transform_topology` adds, a pool not healthy (`FAILING_DEV`) once ZFS counts errors on any of its disks
  but a spare, as libzfs works it out, `disk.details`' used disks by pool, the boot pool's included, with stand-in
  serials and models, the alerts that quote them as TrueNAS's alert sources word them (`fake_truenas.alert`),
  `disk.temperatures` from the state's `temperatures` (nulls for a disk it leaves out), rmtab's and the kernel's NFS
  clients from `nfs3_clients` and `nfs4_clients`, the latter selected on dotted paths as `filter_list` selects, each
  interface's `link`, `mtu` and `media`, and `system.info`'s `datetime` set apart from this machine's by `clock_offset`.
  A method in the state's `refused` is refused as TrueNAS refuses a call the key may not make. The shapes were checked
  against the middleware source and a read-only read of a real NAS (2026-11-18), not a capture written out here.

## Example

```yaml
- name: Read the machines
  hosts: proxmox:kubernetes
  strategy: free
  roles:
    - role: status
      vars:
        status_vms:
          - {vmid: 310, name: homeassistant, start: qm start 310, guest_agent: true,
             app: {name: homeassistant, port: 80}}
        status_budget_storages: [local-lvm]
        # The Proxmox host is read through its API on its own loopback, with a read-only token
        # (scripts/runbooks/proxmox-token.md) and the node's own certificate; without them it is not read.
        status_proxmox_run_dir: /run/qemu-server
        status_proxmox_api_url: https://127.0.0.1:8006/api2/json
        status_proxmox_token_id: status@pve!status
        status_proxmox_token_secret: "{{ vault_proxmox_token_secret }}"
        status_proxmox_api_cert_files: [/etc/pve/local/pveproxy-ssl.pem, /etc/pve/local/pve-ssl.pem]
        status_cluster_kubeconfig: /home/me/.talos/homeserver/kubeconfig
        status_cluster_apps_path: k8s/apps

- name: Report
  hosts: localhost
  tasks:
    - ansible.builtin.import_role:
        name: status
        tasks_from: report
      vars:
        status_hosts: "{{ groups['proxmox'] + groups['kubernetes'] }}"
        status_report_file: /tmp/status.json
```

(`status_source` is `proxmox` on the Proxmox host and `cluster` on the cluster's, set in each group's vars.)

## Reference

[REFERENCE.md](REFERENCE.md) is docsible's page for this role, written by `just fix docs` from the role itself:
its argument specs, defaults and vars, and each tasks file as a table and a flow graph. Never edit it by hand.
