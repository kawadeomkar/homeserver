# opnsense

Configures an OPNsense router through its HTTPS API, from the controller: nothing goes over SSH, and no UI click is
part of the setup. It checks that the server is the router the certificate pin names, that the router accepts the API
key pair, and that it runs a release the role supports (`opnsense_min_version`, 26.7.2), and reports that release,
the kernel and base sets that carry FreeBSD's fixes, and the plugins installed. It changes the router only on a series
it was tested on (`opnsense_tested_series`, 26.7). With only its defaults it connects
nowhere: the playbook ends before the role runs when there is no router address.

The API is `https://<router>/api/<module>/<controller>/<action>`, with the key pair as HTTP basic authentication. The
release comes from `GET /api/core/firmware/info` (`opnsense_info`), of which the role keeps the version, the kernel
and base sets and the plugins, never the product record, whose mirror and repository settings are the router's
business; the firmware information lists what the router already knows of, and runs no update check.

**Nothing goes to another certificate.** A default install's web certificate is self-signed, so certificate
validation is off and `opnsense_api_cert_sha256` pins its SHA-256. The client opens a connection for each request,
compares the certificate the server presents, and only then sends the request, with the key pair or, for a restore, a
password. Another certificate stops the run before anything is sent. With neither a pin nor validation, the input
checks and the client refuse before connecting. Replacing the router's certificate means updating the pin. The
client speaks TLS 1.2 or later, as Python's default already does, and says so for code scanning.

**An older router is refused, in a dry run too.** 26.7.2 is the first release with FreeBSD-SA-26:52's WireGuard fix,
and 26.7 the series whose API the role was written against. A hotfix is written `26.7.8_2` or, as the lab router's
firmware API named the newest 26.7 on 2026-12-29, `26.7.11p3`; both are their release, 26.7.8 and 26.7.11. A
development release has no release number to compare, and is refused with the rest. The role never updates the router: that stays by hand (System > Firmware, a major
release at a time, `scripts/runbooks/opnsense.md`, section 3).

**The configuration file is the source of truth** for rebuilding the router (`scripts/runbooks/opnsense.md`, sections
4 and 6). Every save on the router is a revision, whose copy `/conf/backup/config-<microtime>.xml` the API lists and
downloads; the router keeps the last 100.
- **Backups.** With `opnsense_backup_dir`, `opnsense_backup` reads the router's configuration history
  (`api/core/backup/backups/this`), whose newest entry is the running configuration, and compares it with the newest
  backup by history id: none yet, or the newest backup's revision still in the router's history with a newer one
  after it, and it downloads the router's revision (`download/this/<id>`) and writes it encrypted in OPNsense's own
  format (AES-256-CBC, PBKDF2-SHA512, 100000 iterations, `module_utils/opnsense_crypt.py`) with
  `opnsense_backup_password`, mode 0600 in a 0700 directory, after proving it reads back. The same revision: nothing.
  Any other history (restored or reinstalled by hand, a new key on a fresh install, or more revisions than the router
  keeps): the run stops, unless `opnsense_backup_accept` keeps the router's configuration as the newest backup, so a
  stray configuration never becomes the newest backup, which a restore would then bring back instead of the backup's.
  A dry run writes nothing. No backup is ever deleted, and the configuration is never returned.
- **The format.** `opnsense_crypt.py` writes and reads what `openssl enc -aes-256-cbc -md sha512 -pbkdf2 -iter
  100000` makes, salted, base64 between the router's `---- BEGIN config.xml ----` lines and headers (opnsense/core's
  `OPNsense/Backup/Base.php`), so the router's Restore page and its installer open a backup with its password, and a
  backup the router made reads here. That is proven against the openssl command both ways. A backup is named by its
  history id, `config-<microtime>.xml`, with `_<nanoseconds>` when two saves shared a microsecond
  (`OPNsense/Core/Config.php`'s `backup()`).
- **Where they go.** `opnsense_backup_dir` must be outside the repository, which the input checks refuse otherwise: a
  backup holds every secret of the router, and a commit would publish it. A directory readable by others is refused.
  Only their password opens the backups, so keep it in a password manager too.
- **Restores**, only with `opnsense_restore` (`latest` or a backup's name). The API cannot upload a configuration, so
  `opnsense_restore` logs in to the web UI as `opnsense_gui_user` and restores the file, still encrypted with its
  password, on the Restore page (`diag_backup.php`: the CSRF token the legacy pages ask for, the whole file, the
  history flushed, the console settings kept, a reboot). The file is decrypted on the controller only to prove the
  password, and never written anywhere. Onto the router as it is known (its API answers with the pin and the key pair)
  it backs the router up first and does nothing when the router runs that backup already. Onto anything else, a fresh
  install at `opnsense_bootstrap_host`, the certificate is unknown: without `opnsense_bootstrap_cert_sha256` the role
  prints the fingerprint the router presents and stops, having sent nothing. The router reboots into the backup,
  which brings back its address, its certificate and the API user and key, so the role then waits for the router's
  API at its own address with the pin and the key pair (`opnsense_restore_wait`) and backs up what the restore left.
  A dry run logs in and proves the backup's password, restoring nothing. When the backup names interfaces the machine
  lacks, the router postpones its reboot and the run stops for the console: assign the interfaces there, reboot, and
  run again (section 6).

**DNS records**, with `opnsense_dns_records` (null leaves Unbound alone): `opnsense_unbound_hosts` keeps them among
Unbound's host overrides (`api/unbound/settings/*_host_override`), marked as the role's by a description starting
"`opnsense_owner`:", and adds, corrects and deletes only those (`module_utils/opnsense_unbound.py`). A hostname of `*`
is a wildcard, every name under the domain, which OPNsense writes as a redirect zone. One for the router's own domain
or a DHCP domain (read from the newest configuration revision), under which Unbound keeps the router's own name, or one
with another override or an alias of one inside its domain (the search lists an override's aliases under its
`_children`), is refused before anything is written: Unbound does not start with a zone declared twice or a name inside
a redirect zone. A record that moves to another domain is corrected in place, and one carrying aliases the role did not
make is not deleted, since deleting an override deletes its aliases. A change is applied with
`api/unbound/service/reconfigure`, which restarts Unbound and answers ok whether it starts or not: in 26.7 Unbound
starts in the background and `pluginctl -c` exits 0 either way, so the module then asks `api/unbound/service/status`
until it says running, for `opnsense_service_wait` seconds. If it does not, the overrides are put back and applied
again, and the run fails. The API cannot tell what Unbound runs from what is saved, so a run that changes an override
first writes `dns-restart.json` beside the backups (mode 0600, through a temporary file synced before its rename,
`module_utils/opnsense_record.py`), naming the restart it owes, and removes it once Unbound runs with what is saved: a
run cut off in between leaves it, and the next run restarts Unbound with what is saved, with nothing to change too, and
says why. An unreadable record counts as one, with a warning; a restore, whose reboot starts Unbound with what it
saved, deletes it; without `opnsense_backup_dir` there is none. Its user needs "Services: Unbound" and not "Deny
config write" (`scripts/runbooks/opnsense.md`, sections 1 and 7). The play asserts the cluster's settings
(`kubernetes_settings_error`) as well as the router's: a misspelt `kubernetes_node_addresses` would read as no cluster
and delete the record.

**The LAN's DHCP**, with `opnsense_dhcp` (null leaves it alone), is the router's Dnsmasq's (`opnsense_dhcp`,
`module_utils/opnsense_dnsmasq.py`): its general settings the role names (on, DNS on port 53053 of the router itself so
that Unbound keeps port 53, the LAN's interface, the domain, authoritative, a ping before an address is offered), one
range on the LAN, a host entry for each machine this repo knows, with its reserved address or only its name, and two of
Unbound's query forwards, the LAN's domain and its reverse zone, to Dnsmasq, so every name and address on the LAN
resolves through Unbound. A host entry is in the LAN's domain: OPNsense writes one with an address into dnsmasq's hosts
file, whose first name is the one a reverse lookup answers, and without the domain that is the bare name, ahead of the
lease's qualified one (the lab router, 26.7). Each object is marked as the role's by its description, as the DNS records
are; the router's own objects are never changed, and one that clashes (a host with one of the role's MACs, addresses or
names, another range on the LAN, a forward for the LAN's domain) is refused before anything is written, as Kea's DHCPv4
is. A change restarts Dnsmasq (and Unbound when a forward changed) and reads each one's status until it runs. If one
does not, or a write is refused, the run puts the router back as it found it, inferring nothing: it undoes every write,
the forwards with Dnsmasq's objects; stops each service that did not run at the run's start (`service/stop`, whatever
Dnsmasq's enable says: a dnsmasq that runs reads as running even when disabled, since the status asks rc.d first) and
starts each that did; then reads every status, Dnsmasq's settings, hosts and ranges and Unbound's forwards again and
compares them, uuids aside, with what it found. It fails either way, saying that the router is as before the run, or
what is not and the restore that brings it back. An object the role deletes is read whole first (`get_host`,
`get_range`, `get_forward`), so putting it back loses none of the fields the role does not compare. An address handed
from one of the role's hosts to another, or two swapped, is taken from the host giving it up first, since the router
refuses an address another DHCP host holds. A run that changes nothing restarts nothing but reads whether Dnsmasq and
Unbound run, and starts one a failed restart left stopped; the report lists each host's lease, so a machine Dnsmasq does
not know shows on every run. No API reads what a service runs as against what is saved (opnsense/core `stable/26.7` has
no such read and no flag for unapplied changes), so a run that writes keeps a small record beside the takeover's,
`restart.json`, written the same way (mode 0600, through a temporary file synced before its rename, as the
takeover's record is, by `module_utils/opnsense_record.py`): before its first write, naming the services it will
restart, removed once they run or once its put-back has put the router back as it was. A run killed in between leaves
it, and the next run restarts those services with what is saved, with nothing to write too, and says why; one it cannot
read, or did not write, names both, with a warning; a restore, whose reboot starts every service with what it saved,
deletes it. With no `opnsense_backup_dir` there is no
record, nor any takeover. The guard refuses a range that shares an address with MetalLB's, and a DHCP domain that is
the apps' domain or under it, inside its wildcard record.
- **The takeover from ISC's DHCP**, once, with `opnsense_dhcp_takeover`. While os-isc-dhcp is installed, a run
  refuses: when its configuration enables ISC on the LAN (read from the newest revision, since ISC has no settings
  API), since Dnsmasq cannot serve beside it, and when it enables ISC nowhere too, since only the takeover removes the
  plugin, so that no later change to ISC's settings starts a second DHCP server. It names the takeover only while ISC
  serves no interface but the LAN; with another, the takeover refuses too, and deleting `router_dhcp_range` is the
  way on.
  The takeover logs in as root, whose session may call ISC's service API that no API privilege grants, reads ISC's
  status and active leases, and refuses first what would leave a client without DHCP or with two answers: ISC on
  another interface too, a range that is not ISC's (the takeover keeps it, so clients keep their addresses), Kea on,
  or a reserved address ISC has leased to another device. Then it backs the router up (the fallback, named in the
  report) and writes its record, `takeover.json` beside the backups, mode 0600, replaced whole through a temporary
  file each time: the fallback's name; what it found (whether os-isc-dhcp is installed, the interfaces ISC's
  configuration serves, whether ISC, Dnsmasq and Unbound run, and Dnsmasq's settings, hosts and ranges and Unbound's
  forwards, every field); and its phase, the last step that finished. It writes Dnsmasq's objects leaving Dnsmasq's
  enable as it is, deleting the router's own hosts that share a name, a MAC or an address with the role's (phase
  `writing`); stops ISC (`isc stopped`, written before ISC is told to stop, so `writing` means ISC was not touched),
  read until its status says `stopped`, or `disabled` when its configuration enables it on no interface (an ISC that
  ran with its settings changed and not applied); turns Dnsmasq on, starts it and restarts Unbound, each read until its
  status says so (`serving`); and removes
  os-isc-dhcp (`removed`) (`api/core/firmware/remove`, a background job whose log `api/core/firmware/upgradestatus`
  reads until it says done, once it is this job's: the log is read before the removal, since the first polls may
  still read the job before it, and one done counts once it changed, once a poll saw it under way, or after 30
  seconds; then the installed plugins are read, since the job is done whether pkg worked or not). A step before the
  removal that fails runs the put-back above, against the record: every write undone, ISC started again if it ran,
  Dnsmasq stopped or started as it was. The phase becomes `put back` when the router reads as the record has it;
  otherwise it stays `putting back`, and the message says what differs and names the restore of the fallback. A failed
  removal leaves Dnsmasq serving and ISC stopped, in phase `serving`; when the router finishes the removal without the
  run that asked for it (the play killed, or its poll of the job failed), the next real run that finds the plugin gone,
  with a range or without, moves the record to `removed`. A dry run logs in, reads ISC and the record and prints the
  steps. The diverged refusal before the backup names
  `just deploy router --tags opnsense_backup -e opnsense_backup_accept=true`, the tag since this stage runs before the
  backup stage and refuses while os-isc-dhcp is installed.
- **The fallback** is the restore of that backup (`-e opnsense_restore=<backup>`). Every takeover run, its dry run
  too, reads the record first, and resumes only from a step that finished. With no record, or one that says `put
  back`, the run is a first attempt; the role's objects on a router that still has os-isc-dhcp and no record are
  refused, since nothing says which backup is from before them. A record that says `serving` resumes only on a router as
  that run left it (ISC's status `stopped`, or `disabled` when the record says its configuration enabled it on no
  interface, which OPNsense reads for a service not running and not enabled; Dnsmasq on and running, the role's objects
  as the settings give them, Unbound running): the run takes no backup, writes and restarts nothing, removes the plugin
  and names the record's backup; a router whose objects differ from what the settings give is refused, sending nothing;
  the record keeps no copy of the objects that run wrote, so the message names both causes, the settings in `local.yml`
  changed or the router's objects changed, and shows what the router holds beside what the settings give. A router not
  as `serving` says (a reboot after a failed removal starts ISC again where its configuration enables it, and Dnsmasq
  cannot take the DHCP port beside it; the failed removal's message says which a reboot does), or a record that says
  `writing`, `isc stopped`
  or `putting back`, stops the run with nothing sent but reads, naming the restore of the record's backup and what the
  LAN may have meanwhile. A run without the switch reads the record too, since the configuration alone would say ISC
  serves the LAN when Dnsmasq may serve it or nothing does: while os-isc-dhcp is installed and the record says a
  takeover did not finish, it stops with nothing sent but reads, saying what the record says and what the key reads
  (whether Dnsmasq and Unbound run; ISC's own status needs the root login), and names the takeover's command when the
  router is as a `serving` record left it, else the restore of the record's backup. Without a range, the refusal of the
  role's objects names that backup. A restore of that backup deletes the record once the router runs it, so the next
  takeover is a first attempt; a restore of any other leaves it. The design and the 19 review findings it closed are in
  the build plan's section 4.8; the record replaced code that worked out from the router alone what ran before the first
  attempt. A restored configuration lists its
  plugins (`system.firmware.plugins`) but the router keeps the packages it has, so after the reboot `opnsense_plugins`
  installs the plugins the configuration lists and the router lacks (`api/core/firmware/syncPlugins`, the router's
  own "reinstall the configured plugins") and, when os-isc-dhcp was among them and the configuration enables ISC,
  starts it as root (`api/dhcpv4/service/reconfigure`) and reads its status. ISC's start writes its configuration into
  a chroot, `/var/dhcpd`, that only the plugin's boot hooks make, so on a router that has not booted with the plugin
  installed (a fresh install, as the lab router showed on 2026-12-29) dhcpd exits at once; when ISC does not run, the
  role reboots the router once through the API (`api/core/system/reboot`) and waits, as long as for the restore's
  reboot, until ISC says it runs. A router whose chroot outlived the plugin's removal starts it without one, so the
  dry run, which cannot know which the router is, says it may reboot once more. This is the only install the role
  makes, and its only reboot besides the restore's own. A restore never removes a plugin, so
  onto a router that has os-isc-dhcp the restore refuses, before it uploads anything and in its dry run too, a backup
  that lists no os-isc-dhcp but still enables ISC on an interface (one taken after the takeover removed the plugin,
  since the role never changes ISC's settings): ISC would serve there, and Dnsmasq could not run beside it. Its
  message names the takeover, run on the router as it is. It refuses too, the same way, a backup that holds the role's
  DHCP objects (marked hosts, ranges and forwards, read from the decrypted file) when os-isc-dhcp would be installed
  after it, because the router has the plugin or the backup lists it: one taken while a takeover had not finished (the
  backup a restore takes first, of a router left after a failed removal), or from after a takeover of an ISC enabled
  nowhere, onto a router that has the plugin back. No DHCP run could tell which backup is from before those objects,
  so each would refuse. Its message names the takeover on the router as it is, when the router has the plugin, and
  the restore of the backup the takeover's record names, when there is a record, which the restore reads before it
  uploads. The two refusals of the role's objects beside os-isc-dhcp, the takeover's and the one without a range,
  name that backup when there is a record and no restore when there is none: only a change outside the role leaves
  them so.
  A run that restores leaves the LAN's DHCP as the backup has it; the next run refuses while ISC serves the LAN.
- **Without `opnsense_dhcp`** the stage only refuses a router whose Dnsmasq or Unbound holds the role's objects, its
  forwards counted with them, whether Dnsmasq is on or off, which no run would correct any more: the role hands the
  LAN's DHCP to nothing else by itself.

**Direct tailnet connections**, with `opnsense_tailscale_direct` and a Tailscale node's LAN address
(`opnsense_tailscale_address`): `opnsense_source_nat` keeps one source NAT rule of the role's own, UDP from that
address and `opnsense_tailscale_port` (41641) out `opnsense_wan_interface`, translated to the interface's address, with
**Endpoint Independent** on. OPNsense's outbound NAT otherwise gives each destination a new source port (Tailscale's
`netcheck` says `MappingVariesByDestIP: true`), so two peers behind NAT cannot punch a direct path and Tailscale relays
through DERP: a Mac backing up from away reached the Proxmox host at 0.3 MB/s that way on 2026-12-30. With the rule
the router keeps one public port for the node whatever the peer (full-cone UDP, which OPNsense 26.7.2 added; Tailscale's
OPNsense guide says it replaces the older static-port rule), so a peer behind an easy NAT, or on a public address, gets
a direct path, and Tailscale still relays whenever it cannot. Its tag is `opnsense_nat`.

- **What it reads.** Every source NAT rule through the CSV export (`api/firewall/source_nat/download_rules`), which
  lists them in every mode (`search_rule` lists the manual ones only in Hybrid or Manual mode), and the outbound mode
  (`api/firewall/source_nat/get`). The rule is the one whose description is `homeserver: tailnet direct connections
  (roles/opnsense)` (`opnsense_owner` first); it compares the fields that decide what the rule matches and how it
  translates, and leaves its sequence, logging, categories and tag as found. While the rule is on, and after a change
  while it is off, it reads the states of the rule's source (`api/diagnostics/firewall/query_states`, searched for its
  address and port, 500 to a page) and the interface's device in the newest configuration revision.
- **What it changes.** Absent, it adds the rule (`add_rule`); different, it sets back each field that differs
  (`set_rule`, showing the difference); equal, nothing. OPNsense loads a source NAT rule only in Hybrid or Manual mode
  (`plugins.inc.d/pf.inc`; on the lab router a rule saved in Automatic mode left pf's NAT unchanged), so it sets
  Automatic to Hybrid (`api/firewall/source_nat/set`), which keeps every automatic rule, and applies the change
  (`api/firewall/source_nat/apply`, which reloads pf). Hybrid loads every enabled manual rule too, so before it sets
  Hybrid it lists each one but its own, by description, interface, source and translation; with
  `-e opnsense_nat_load_manual_rules=true`, for that run, the dry run and the run name them as Hybrid loads them.
- **The states it drops.** pf translates a connection only when it makes its state, and keeps the state while traffic
  refreshes it, which tailscaled's does every few seconds: on the home router on 2026-12-31, after a run had added the
  rule and set Hybrid, pf still held six states from the node's port, 2 to 18 hours old, each with its own outside
  port, and the tailnet still relayed. So the stage drops the states of the rule's source, each by its id
  (`api/diagnostics/firewall/del_state/<id>`): every one right after it applied a change to the rule or the mode (added,
  set back, turned on or off), since each holds the mapping from before, and, with the rule on and nothing to change,
  every one when they map to more than one outside port, which Endpoint Independent never makes. tailscaled makes them
  again within seconds, with the rule's mapping: on the lab router the next states shared one port. They are the UDP
  states translated from the rule's address and port out its interface: bound to that interface, or floating, as
  OPNsense keeps states by default, and routed out of it by the firewall's own outbound rule, its "force gw" rule
  (`route-to <gateway>@<device>`, the only trace of its interface a floating state's listing carries). It drops no
  other state: never the node's TCP (DERP and control, which carry remote access), the LAN's side of a connection,
  another address or port, a state out another interface, and never by host or the whole table; a state of the source
  that names no interface is left, and the report counts it. The dry run says how many it would drop and why, and
  drops none. It reads what is saved, not what pf runs, so a rule saved by hand and never applied would have every run
  drop the states again.
- **What it refuses**, before writing anything and in a dry run too: two rules carrying the description, since it
  cannot tell which is its own; an outbound NAT in Manual or Disabled mode, which someone chose, and in which a rule of
  its own would mean the role took over the LAN's NAT; Automatic mode while the router holds another enabled manual
  rule, which Hybrid would start loading unasked (a "no NAT" rule left there would turn off the LAN's outbound NAT),
  naming each, unless `opnsense_nat_load_manual_rules` (a boolean: any other string is refused, false is the default);
  and a release series not in `opnsense_tested_series`. It never edits, moves or deletes another rule, and never
  deletes its own.
- **Applying safely.** 26.7 has no savepoint or 60-second rollback for source NAT (25.7's and 26.1's
  `FilterBaseController` had them; on 26.7.11 `savepoint`, `revert` and `cancel_rollback` answer 404 under
  `firewall/source_nat` and `firewall/filter` alike). So the stage backs the router up first, when it would change
  something, refusing a router whose history lacks the newest backup as the takeover does; applies; confirms the router
  still answers through its API and reads the rule and the mode back, failing when either differs from what it wrote;
  and names the undo: the restore of that backup, or the setting turned off. A run cut off between saving and applying
  leaves its record, `nat.json` beside the backups, which names that backup, and the next run applies what is saved,
  with nothing to write too, since the API cannot tell what pf runs from what is saved; it takes no backup of its own,
  which would hold the change, and names the record's as its undo, as the DHCP takeover does. A change that did not
  read back as written leaves the record too, and its undo is a restore: a restore deletes `nat.json`, as it deletes
  the DNS and DHCP stages' restart records, since its reboot loaded the backup's NAT into pf and nothing is left to
  apply. The states go once the change reads back as written; what tailscaled's next states look like is not checked.
  Dropping states changes no configuration, so a run that only drops them takes no backup and keeps no record: one
  that stops partway says how many it dropped, and the next run drops those left while they map to more than one port.
- **Turned off** (`opnsense_tailscale_direct: false`, or no address, as when Tailscale is off on the Proxmox host), it
  turns the role's rule off (`toggle_rule/<uuid>/0`) and applies, never deletes it, drops the states of its source,
  which held its mapping, and leaves the mode Hybrid, which with no rule of its own makes what Automatic makes. A key
  whose user may not read source NAT is reported then, not a failure: the stage needs no privilege of its own while it
  is off. One whose user may not read the states leaves them, saying so. A cut-off run's record is then left as it is,
  and the report says so, never that it was applied: it says "applied" only when pf was reloaded.
- **What it leaves alone, saying why**: a release before `opnsense_nat_min_version` (26.7.2, the first with Endpoint
  Independent; the role's own floor is the same today), and a run that restored a backup, which leaves the NAT as the
  backup has it, so that a restore stays the undo, and reads no state, since the restore's reboot started pf with
  none. The tailnet then relays as before.

**Privileges.** Each run proves, through the key, that its user holds what the stages the run reaches need
(`opnsense_privileges`: a page of each, which the router answers 403 without it): "System: Firmware" for every run,
"Diagnostics: Configuration History" for the backups, "Services: Unbound" and the history for the DNS records, which
read the newest revision, "Services: Dnsmasq DNS/DHCP: Settings" with the other three for the DHCP, and "Firewall: NAT:
Source NAT" (`page-filter-snat-api`, whose patterns cover the rules, the mode and the reload) and "Diagnostics: Show
States" (`page-diagnostics-showstates`, which covers listing and dropping states, and the flushes the role never calls)
with the history for the NAT. A stage counts when its settings ask for it and the run's tags reach it;
`--tags opnsense_privileges` reaches every stage the settings ask for and runs none, a run that restored a backup leaves
the DHCP and NAT stages out, as they do, and the NAT stage counts only while it is on and the release has Endpoint
Independent. A missing one stops the run before anything changes, unless `opnsense_grant_privileges`, which logs in as
root, finds the key's user among the API keys (`api/auth/user/search_api_key`) and sets each missing privilege's holders
to the same users and groups plus that user (`api/auth/priv/set_item`, which replaces them, so none is lost). It never
takes a privilege away, and never changes a user, a group or a key, and a grant on a series not in
`opnsense_tested_series` is refused before anything is written. A dry run cannot read what the user may not read until
the grant, so one that would grant ends the role after saying so. The map's `status` stage, "Lobby: Dashboard", is
`just status`'s: no stage of the role needs it, so it counts only in a run with `opnsense_grant_privileges`, which then
grants it too.

**A second entry point, `status`** (`tasks_from: status`), is `just status`'s read of the router (`status.yml`,
roles/status), read-only and never failing (`failed_when: false`): `opnsense_status` asks, each with a `GET` and none
with a `POST`, the firmware information (the release, the plugins, and what the last update check found, which the
router keeps until it reboots; no check is started), the dashboard's time, resources and disks ("Lobby: Dashboard":
uptime, load, memory, file systems), Unbound's service status, with `opnsense_dhcp` Dnsmasq's service status and
leases, and the configuration history's revisions, never their content, against the newest backup in
`opnsense_backup_dir`, with whether the history still holds that backup, as the backup stage's `diverged` asks. Each
reserved machine's leases are found by its MAC (`opnsense_dhcp`'s hosts) and returned under
its name, never with a MAC; neither the router's name (`system_information` is not read) nor a client's own hostname
is returned. The router's clock is the first answer's HTTP `Date` header. A router that does not answer, refuses the
key or presents another certificate than the pinned one leaves `opnsense_status` without an `api_host`, with why in its
`msg`, and the key goes to no other server; each read waits 10 s at most. A read refused for a privilege the key lacks
leaves its part out and names the privilege, and any other failure of a read after the first leaves its part out with
why. What roles/status makes of it is that role's README.

The modules are `opnsense_info`, `opnsense_backup`, `opnsense_restore`, `opnsense_unbound_hosts`, `opnsense_privileges`,
`opnsense_dhcp`, `opnsense_plugins`, `opnsense_source_nat` and `opnsense_status`, with one client in
`module_utils/opnsense_api.py` (the API with a key pair, the web UI with a session that may call the API too, its POSTs
carrying the session's CSRF token; Python's standard library only), each stage under a tag of its own, as
`roles/truenas`'s stages are. The input checks, the connection and the privileges' check run under every tag; a restore
(`opnsense_restore`) runs first, when asked, so it brings a fresh install back before anything reads it, the DNS records
(`opnsense_dns`), the DHCP (`opnsense_dhcp`) and the rule for direct tailnet connections (`opnsense_nat`) follow, and
the backup (`opnsense_backup`) last, so it holds what the stages before it left. The filter `opnsense_backup_pick`
orders the backups by their revision's time. The plan for later stages is in the gitignored `docs/WIREGUARD-PLAN.md`
(§0.1).

## Variables

| Variable | Default | Meaning |
|---|---|---|
| `opnsense_api_host` | `""` | The router's address |
| `opnsense_api_port` | `443` | HTTPS port of its web server |
| `opnsense_api_key`, `opnsense_api_secret` | `""` | The API key pair of the router's user for this role; keep them in the vault |
| `opnsense_validate_certs` | `false` | Verify the certificate against the controller's trusted authorities instead of pinning it |
| `opnsense_api_cert_sha256` | `""` | The certificate's SHA-256, colons optional; required while `opnsense_validate_certs` is off |
| `opnsense_api_timeout` | `60` | Seconds to wait for the connection and each answer |
| `opnsense_min_version` | `"26.7.2"` | The oldest release the role runs against |
| `opnsense_tested_series` | `["26.7"]` | The release series the role was tested on; on another, the DNS records', the DHCP's and the NAT's stages refuse, and the backups still run |
| `opnsense_backup_dir` | `""` | Where the backups go, outside any repository; empty, none are made |
| `opnsense_backup_password` | `""` | The backups' password; keep it in the vault |
| `opnsense_backup_accept` | `false` | Back up a router that does not descend from the newest backup, for one run |
| `opnsense_restore` | `""` | `latest` or a backup's name, for one run; empty, nothing is restored |
| `opnsense_gui_user`, `opnsense_gui_password` | `root`, `""` | The web UI login a restore uses; keep the password in the vault |
| `opnsense_bootstrap_host`, `opnsense_bootstrap_port` | `""`, `443` | Where a fresh install answers; empty, the router's own address |
| `opnsense_bootstrap_cert_sha256` | `""` | The fresh install's certificate, once checked, for one run |
| `opnsense_restore_wait`, `opnsense_restore_poll` | `900`, `15` | Seconds to wait for the router after a restore, and between questions |
| `opnsense_service_wait` | `30` | Seconds to wait for a service restarted to say it runs (or stopped, that it stopped) before putting the change back |
| `opnsense_dns_records` | `null` | DNS records kept among Unbound's host overrides, each `{hostname, domain, address, description}`; null leaves Unbound alone, `[]` deletes the role's own |
| `opnsense_dhcp` | `null` | The LAN's DHCP on Dnsmasq: `{interface, range_start, range_end, domain, lease_time, host_lease_time, hosts}`, each host `{name, mac, address, description}`; null leaves it alone |
| `opnsense_dhcp_takeover` | `false` | Take the LAN's DHCP over from ISC's, as root, for one run |
| `opnsense_grant_privileges` | `false` | Grant the key's user the privileges the run needs, as root, for one run |
| `opnsense_tailscale_direct` | `false` | Keep the source NAT rule for direct tailnet connections; off, the role's rule is turned off when there is one |
| `opnsense_tailscale_address` | `""` | The Tailscale node's LAN address, the rule's source; empty, no rule is kept |
| `opnsense_tailscale_port` | `41641` | The UDP port the node's tailscaled listens on, the rule's source port |
| `opnsense_wan_interface` | `wan` | The WAN interface the rule translates on, as OPNsense names it |
| `opnsense_nat_min_version` | `"26.7.2"` | The first release with Endpoint Independent; an older router keeps no rule, and the run says so |
| `opnsense_nat_load_manual_rules` | `false` | Set Hybrid from Automatic though the router holds other enabled manual source NAT rules, which Hybrid loads too, for one run |
| `opnsense_owner` | `homeserver` | What marks the router's objects as the role's, at the start of their description |

## Example

```yaml
# group_vars/router/connection.yml
opnsense_api_host: 192.0.2.1
opnsense_api_key: "{{ vault_opnsense_api_key }}"
opnsense_api_secret: "{{ vault_opnsense_api_secret }}"
opnsense_api_cert_sha256: "AA:BB:...:99"
# group_vars/router/backup.yml
opnsense_backup_dir: ~/.opnsense/homeserver
opnsense_backup_password: "{{ vault_opnsense_backup_password }}"
opnsense_gui_password: "{{ vault_opnsense_root_password }}"
# group_vars/router/dns.yml, with a cluster
opnsense_dns_records:
  - {hostname: "*", domain: homeserver.internal, address: 192.0.2.40, description: "the apps' domain, to Traefik"}
# group_vars/router/dhcp.yml, as it renders
opnsense_dhcp:
  interface: lan
  range_start: 192.0.2.100
  range_end: 192.0.2.199
  domain: lan.internal
  lease_time: 86400
  host_lease_time: 604800
  hosts:
    - {name: homeserver-cp-1, mac: "<mac>", address: 192.0.2.30, description: "the cluster's control plane"}
    - {name: homeassistant, mac: "<mac>", address: "", description: Home Assistant}
# group_vars/router/nat.yml, with Tailscale on the Proxmox host
opnsense_tailscale_direct: true
opnsense_tailscale_address: 192.0.2.10
opnsense_tailscale_port: 41641
```

`just deploy router -e opnsense_restore=latest` restores the newest backup.

## This repo's router

`router.yml` runs the role, and `site.yml` leaves it out. `just check router` is its dry run: the router's release
against `opnsense_min_version`, its plugins, the privileges, the apps' DNS record, the LAN's DHCP, and its
configuration against the newest backup; `just deploy router` keeps the record and the DHCP and backs the router up
when it changed. Each for one run: `-e opnsense_restore=latest` (or a backup's name) restores, `--tags
opnsense_backup -e opnsense_backup_accept=true` keeps a router that does not descend from the newest backup (the
tag, since the DHCP stage, which runs first, may refuse), `-e
opnsense_bootstrap_cert_sha256=…` pins a fresh install's certificate, `--tags opnsense_privileges -e
opnsense_grant_privileges=true` grants the privileges the setup needs and changes nothing else, and `-e opnsense_dhcp_takeover=true` takes the LAN's DHCP over from ISC's
(`scripts/runbooks/opnsense.md`, section 8).

- `group_vars/all/router.yml` holds `router_present`, worked out from `local.yml`'s `opnsense_address` and never set,
  and `router_settings_error`. That refuses `router_present` given with `-e` (a string, which counts as true even
  when it says false), an address or a fresh install's address that is not an IPv4 address, a restore, an accept or
  a bootstrap pin asked for without an address (the run would otherwise leave the router alone without a word about
  it), and the section's other settings without an address, which is what a misspelt address looks like.
  With `router_dhcp_range`, it refuses a range that is not two IPv4 addresses in one /24, `truenas_mac` or
  `proxmox_mac` not written as six pairs of hex digits, or `truenas_mac` without the NAS's static address; a reserved
  address outside the range's /24 or given to two machines, a MAC given to two; and a DHCP domain that is the apps'
  domain, whose wildcard record would answer for every machine's name. Without it, `truenas_mac` or `proxmox_mac` is
  refused as a misspelt range would look.
- `router.yml`'s first play, on localhost, asserts `switches_error` first, as every playbook does
  (`group_vars/all/switches.yml`), so a `router_present` given with `-e` is refused for what it is; then it asserts
  `router_settings_error`, the NAS's, the cluster's and Home Assistant's (`nas_section_error`,
  `kubernetes_settings_error`, `haos_settings_error`), whose machines the DHCP hosts and the DNS record follow, and
  refuses an inventory without the `router` group, which an inventory made before it lacks: the router play would
  match no host and end without a word. The router play asserts it again, and without
  `opnsense_address` says so and ends the host before the role runs: the router stays configured by hand.
- `group_vars/router/connection.yml` says how the role reaches the router: the address from `opnsense_address`, the
  key pair from the vault (`vault_opnsense_api_key`, `vault_opnsense_api_secret`); `local.yml` sets the pin
  `opnsense_api_cert_sha256` itself.
- `group_vars/router/backup.yml` holds the backups: `~/.opnsense/homeserver`, or `local.yml`'s `router_backup_dir` (an
  `opnsense_backup_dir` in `local.yml` would lose to this file), the vault's `vault_opnsense_backup_password`, and
  `vault_opnsense_root_password` for a restore's login as root. On a fresh install that is the password set in its
  installer, which should be the router's own root password, so that the one in the vault serves both. A fresh
  install's address is `local.yml`'s `opnsense_bootstrap_address`, or else the router's own.
- `group_vars/router/dns.yml` holds the DNS records: with a cluster (`kubernetes_present`, from
  `group_vars/all/kubernetes.yml`, and `local.yml`'s `kubernetes_lb_traefik_ip`), `*` under the apps' domain
  (`kubernetes_domain`, `homeserver.internal` by default) to Traefik's address; without one, none, so a record a
  cluster left is deleted.
- `group_vars/router/dhcp.yml` holds the LAN's DHCP: with `local.yml`'s `router_dhcp_range`, the pool on `lan`, a day's
  leases from it and a week's for a machine with its own entry, so a router outage shorter than that leaves every
  machine its address; a host entry for each cluster node and, with their MACs (`truenas_mac`, `proxmox_mac`), the NAS
  and the Proxmox host at their addresses, under the names their entries had when they were made by hand (`truenas`,
  `pve`); and Home Assistant by name, with an address from the pool. The domain, `router_dhcp_domain`, is in
  `group_vars/all/lan.yml` (`lan.internal`), which the guard on the controller reads too, and which a value in
  `local.yml` overrides. Without a range, null.
- `group_vars/router/nat.yml` holds the rule for direct tailnet connections: the Proxmox host's address while
  Tailscale runs there (`tailscale_on`, `group_vars/all/tailscale.yml`), else none, and `tailscale_port`. The setting
  `opnsense_tailscale_direct` (on) and `tailscale_port` (41641, the package's default in `/etc/default/tailscaled`,
  which `roles/proxmox_tailscale` does not pin) are in `group_vars/all/lan.yml`, so `local.yml` overrides them, and
  neither is a `just init` question. `tailscale_direct_present` (`group_vars/all/router.yml`) is the stage's switch,
  worked out and never set: the router managed, Tailscale on, the setting on. `just status tailscale` and `just deploy
  proxmox` say when the host's tailscaled listens on another port than the rule names. `router_settings_error`
  refuses an `opnsense_tailscale_direct` or a `tailscale_enabled` that is not true or false, before anything is written
  (given with `-e`, `tailscale_enabled` is a string, which the Proxmox host's play refuses too, and which this play
  would otherwise read as Tailscale off and turn the rule off), and a `tailscale_port` that is not a UDP port.

## Tests

`tests/integration/test_opnsense.py` runs `router.yml`'s play (`tests/integration/router.yml`: this repo's group_vars
for the router, and the router play's pre-tasks and role, which `tests/policy/test_roles.py` holds to the real play's)
against `tests/integration/fake_opnsense.py`, an HTTPS server written from OPNsense 26.7's source (opnsense/core
`stable/26.7`: `FirmwareController`'s info, remove, syncPlugins and upgradestatus, whose jobs run in the background and
log `***DONE***` whether pkg worked or not; `BackupController`'s backups and download; Unbound's host overrides with
their aliases, its forwards, its reconfigure, which answers ok whether Unbound starts or not, its stop, and its status,
the overrides and forwards the running Unbound serves kept apart from those saved; Dnsmasq's settings, hosts, ranges,
service and leases, with `Dnsmasq.php`'s validations, its status `running` whenever dnsmasq runs, its enable off too
(`ApiMutableServiceControllerBase::statusAction` asks rc.d first), and its stop, whatever the enable says; the auth
module's API keys and privileges, each module's ACL enforced on the key's user, and root's session on the API with its
CSRF token; opnsense/plugins' os-isc-dhcp service and leases, gone once the plugin is removed; and
`www/diag_backup.php`'s restore behind `www/authgui.inc`'s login form and `www/csrf.inc`'s CSRF check, which brings back
the uploaded configuration's DHCP, Kea switch and plugin list). Its configuration file renders the state the role reads
back. Told to (`drop_after`), it stops answering after a request, as a router that goes away half way through a run. It
listens on two ports, the router's own address with the pinned certificate and a fresh install's with a certificate of
its own, and serves the history, the download, the login form, the CSRF check (403 without the session's token) and the
Restore page, a wrong key pair answered 401. It decrypts an upload with the openssl command, as the router does, answers
anything else 404, so an unexpected call fails the test, and logs whether each request carried credentials, so a test
proves none reached a server whose certificate was not the pinned one. The tests cover the read and the release floor,
another certificate, no pin, a refused key, no address, the backups (first, unchanged, a new revision, a router that
does not descend from the newest backup) and the restores (onto the router as it is known, onto one that runs the backup
already, onto a fresh install, a wrong root password, an interface mismatch, the record of a restart Unbound is owed
deleted by a restore), and the DNS record (added, unchanged, drift corrected keeping an alias made by hand on it,
deleted without a cluster but not while it carries that alias, an override made by hand left alone; refused for a DHCP
domain; put back when Unbound does not start, its restart still owed when Unbound does not start again either; cut off
after saving and before Unbound's restart, which the next run makes, its dry run saying so), and the LAN's DHCP (the
takeover from ISC, refused without its variable, its dry run, the router's own entry for a host replaced and another
kept, the fallback named, a second run and a second takeover changing nothing; the steady state without ISC, a host
moved and deleted, a stopped service started by a run with nothing to change, the role's objects refused without a
range, a forward alone among them; refused before writing for a reserved address ISC leased to another device and for a
host made by hand; ISC put back when Dnsmasq or Unbound does not start, from Dnsmasq off and from Dnsmasq serving DNS
alone, or when ISC does not stop, each service and object as the record has it and the next run a first attempt; the
record written whole, mode 0600, phase by phase; a failed removal resumed with no backup, write or restart, its fallback
the record's backup; an idle ISC, running though enabled on no interface: refused without the switch, taken over though
its status reads `disabled`, its failed removal saying a reboot starts Dnsmasq and no ISC, resumed, its fallback
restored and the backup from the takeover's end refused; on a failed removal, every run that cannot finish it refused
with nothing sent: a changed setting and a host added on the router, each shown beside the settings, the role's objects
without a record, an unfinished phase, a run without the switch saying what the record says and naming its backup, with
a range and without, and a reboot; the play killed while T4 waits for Dnsmasq, then refused, a run without the switch
and one without a range naming its backup; the router cut off right after the takeover deleted its own host, then
restored with it whole; the router's own host put back whole; the record moved on when the router finished the removal
by itself; the router put back when Unbound does not start after a change of the domain, its running forwards included;
a run killed before its restarts, which the next run makes with what is saved, saying why; two addresses swapped, and a
swap undone half way; the diverged refusal's command backing the router up; the fallback restore reinstalling
os-isc-dhcp and starting ISC and deleting the record, its dry run saying it may reboot once more, and onto a fresh
install rebooting once; a backup from after the takeover refused onto a router with the plugin back, and one that would
put the role's objects beside it; privileges refused, not needed by a run whose tags leave the DHCP out or by a restore,
whose reboot deletes the record of restarts owed, granted keeping their other holders, the `status` stage's "Lobby:
Dashboard" with them, not granted on an untested series; an untested series refused by the DHCP stage itself); no
password, key or secret the configuration holds may reach Ansible's output. For the `status` entry point the fake also
answers the dashboard's time (its uptime through gettext and its local time as PHP's `date()` writes it), resources and
disks, the last update check as `firmware/info` carries it (written as `date(1)` writes it), a clock of its own in the
`Date` header, and `"Lobby: Dashboard"`'s ACL; `tests/integration/test_status.py` runs `just status` against it, and the
privileges' test above grants that privilege through `router.yml` with the rest.

`tests/integration/test_opnsense_nat.py` runs the same play against the same fake for the NAT stage, whose source NAT
answers as the lab router, 26.7.11, answered (`SourceNatController`: the mode, the CSV export in every mode, `add_rule`,
`set_rule`, which merges what it is given, `toggle_rule` and the reload, which loads the enabled rules into pf only in
Hybrid or Manual mode; no savepoint or rollback): an enabled rule made by hand named and refused, in a dry run too, then
the rule added with `opnsense_nat_load_manual_rules`, which the dry run and the run name, and a second run, the backup
taken first holding the router without it, drift set back once, turned on again, the rule made by hand untouched; turned
off by the setting, kept and never deleted, the mode left Hybrid; each privilege missing for a run that needs it; an
untested series refused while on and not read while off; a run cut off before applying, applied by the next, which names
the cut-off run's backup as its undo, when the router stops answering after the reload too, and left, never said to be
applied, by a run whose user may not read source NAT, which only reports it; and a rule the router does not read back as
written (its model leaving Endpoint Independent out) failing with the fields that differ and the undo named, the backup
taken first, whose restore leaves the NAT as the backup has it and deletes the record, so the next run has nothing to
apply and reads no state. Its pf holds states as the lab router's `query_states` lists them, tailscaled's traffic making
them (a port each without the rule, one with it, a state kept while it is there) and `del_state` dropping them by id:
the states from before a change dropped after it is applied (added, set back, turned off), none in its dry run; the home
router's six states from before the rule dropped by a run with nothing else to change, and only those (not the node's
TCP, another node's port, a state out another interface, one that names no interface, which is reported), with no backup
taken, then nothing to drop; and, turned off, a key that may not read the states leaving them, saying so.

`tests/unit/test_opnsense_client.py` covers the client, the router's refusals it names (a refused key, a page's
privilege lacking, "Deny config write"), `opnsense_info`'s parsing, the encrypted format against the openssl command
both ways, the web pages' parsing, the wait for a service's status, the firmware jobs' log and wait (a previous
removal's log not taken for this one's), and the privileges' helpers (each stage's privileges, the `status` stage's too,
"Services: Unbound" for the DNS record's among them); `tests/unit/test_opnsense_status.py` the `status` entry point's
reads, their order and refusals, against answers built from the fake; `tests/unit/test_opnsense_filters.py` the backups'
names and order; `tests/unit/test_opnsense_unbound.py` the DNS records' plan and refusals (the router's own domain, a
DHCP domain, an override or an alias inside the domain), the domains read from the router's newest revision, and the
restart the record of an earlier run owes (none, the role's, unreadable, or not the role's);
`tests/unit/test_opnsense_record.py` the records beside the backups, synced before their rename;
`tests/unit/test_opnsense_source_nat.py` the NAT stage's decisions (the role's rule found by its description and two
refused, Manual and Disabled refused, the rules Hybrid would load, each described and refused unless asked for, the
plan, and the states: which are the rule's, why they are dropped, read page by page and dropped by an id checked first,
and the interface's device); `tests/unit/test_opnsense_dnsmasq.py` the DHCP's objects, plan, clashes, ISC's state read
from a configuration, a revision told from before the takeover, the takeover's refusals and a run's without the switch
(ISC enabled on another interface naming no takeover), and three of the stage's modules' decisions in process: what a
resumed takeover finds changed since the run it resumes (ISC enabled or disabled since, a reboot), the services a
restart record names (empty, not the role's, or one that once crashed the module, read as naming both), and ISC's status
waited for after a restore's reboot. `tests/policy/test_roles.py` runs the play's argument-spec pass, the DNS records
with and without a cluster, the DHCP as it renders, and checks each of `router_settings_error`'s refusals
(`tailscale_enabled` given with `-e` among them, which would read as Tailscale off and turn the NAT stage's rule off),
the NAS's, the cluster's (a misspelt cluster section among them, which would read as no cluster and delete the record)
and Home Assistant's, the inventory without the `router` group, and `opnsense_tailscale_address` and the port the host
must listen on as each setup renders them (the host's address while Tailscale is on, none while it is off;
`tailscale_port` while the router keeps the rule, 0 otherwise).

## Reference

[REFERENCE.md](REFERENCE.md) is docsible's page for this role, written by `just fix docs` from the role itself:
its argument specs, defaults and vars, and each tasks file as a table and a flow graph. Never edit it by hand.
