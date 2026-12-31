# The OPNsense router, through its API

`just deploy router` reaches the router through its HTTPS API from this machine (`roles/opnsense`). It checks the
router is the one the certificate pin names, accepts the key pair and runs a release the role supports, and reports
that release and its plugins. With a cluster it keeps the apps' wildcard DNS record in the router's Unbound, and with
`router_dhcp_range` the LAN's DHCP on its Dnsmasq. Then it backs the router's configuration up whenever it changed,
and on request restores a backup, onto the router or onto a fresh install: the configuration file is the source of
truth for rebuilding the router. This runbook covers what only the router's web UI or console can do (the role's user
and its key pair, the certificate pin, updating the router), the DNS record, the DHCP and its takeover from ISC's, and
the backups and restores.

Values are named by their variable in `group_vars/all/local.yml`; examples use RFC 5737 placeholders, `192.0.2.1` for
the router (`opnsense_address`).

## 1. A user and key pair for the role

In the web UI, open System → Access → Users and add a user of its own for this project:

- **Username:** `homeserver`, or any name that says what it is for.
- **Password:** a long random one, kept nowhere: nobody logs in as this user. Tick "Generate a scrambled password" if
  the form offers it.
- **Login shell:** none.
- **Privileges:** none here; the role grants them (below).
- Not "Deny config write" (`user-config-readonly`): since 26.7 it refuses every save through the API, with "denied for
  write access (user-config-readonly set)".

Save, then under the user's "API keys" add a key. The browser downloads a file holding `key=` and `secret=` lines,
once. Put both in the vault, `just vault` (or `just init`), as `vault_opnsense_api_key` and
`vault_opnsense_api_secret`, then delete the file.

**The privileges.** Every run proves, through the key, that its user holds the privileges the stages it reaches need,
and stops before changing anything when one is missing, naming it. `just deploy router --tags opnsense_privileges -e
opnsense_grant_privileges=true` grants every one the setup needs and changes nothing else, logged in as root with
`vault_opnsense_root_password`, adding the user to each privilege's holders and keeping every other user and group
that holds it; `just check router --tags opnsense_privileges -e opnsense_grant_privileges=true` logs in and says what
it would grant. A dry run cannot read what the user may not read yet, so one that would grant ends there; run it
again after the grant. They are:

- "System: Firmware" (`page-system-firmware-manualupdate`), which covers `api/core/firmware/*`: the release the role
  checks, and the removal of os-isc-dhcp in the takeover (section 8). OPNsense has no narrower one: the same
  privilege can also update and reboot the router.
- "Diagnostics: Configuration History" (`page-diagnostics-configurationhistory`), which covers `api/core/backup/*`:
  the history the backups read and download. It can also revert to and delete history entries.
- "Services: Unbound" (`page-services-unbound`), which covers `api/unbound/*`: the DNS record (section 7) and the
  DHCP's forwards (section 8). The narrower "Services: Unbound DNS: Edit Host and Domain Override" covers the record
  but not applying it, which only this one does; it covers the rest of Unbound's settings too.
- "Services: Dnsmasq DNS/DHCP: Settings" (`page-services-dnsforwarder`), which covers `api/dnsmasq/*`: the DHCP
  (section 8).
- "Firewall: NAT: Source NAT" (`page-filter-snat-api`), which covers `api/firewall/source_nat/*`: the rule for direct
  tailnet connections, the outbound NAT mode and the filter reload that applies them. It covers every other source NAT
  rule too, which the role never edits.
- "Diagnostics: Show States" (`page-diagnostics-showstates`), which covers listing the firewall's states and dropping
  one (`api/diagnostics/firewall/query_states`, `del_state`): the NAT stage drops the states of its rule's source made
  before the rule. It also covers dropping states by host and flushing the whole table, which the role never calls.
- "Lobby: Dashboard" (`page-system-login-logout`), which covers the dashboard's reads
  (`api/diagnostics/system/system_time`, `system_resources`, `system_disk` and a few more: the router's uptime, load,
  memory and disks) for `just status`, which reads the router with GETs alone and otherwise with the privileges above.
  It also covers `api/core/dashboard/*`, whose `saveWidgets` and `restoreDefaults` save the key's own user's dashboard
  layout to the configuration; `just status` never calls them. No stage of the role needs it, so only a run with `opnsense_grant_privileges` grants it; until
  then `just status router` says it was not read and names that command. "System: Gateways" is never granted, since it
  also lets the key change the gateways, nor "Status: Services" or "Status: Interfaces".

So treat the key pair as an administrator's credential. A run whose tags leave a stage out needs none of its
privileges (`just deploy router --tags opnsense_backup` needs no DHCP privilege).

To revoke the pair, delete the key under the same user; a new one goes in the vault the same way. The user and its key
are part of the router's configuration, so a restore brings them back with it (section 6).

## 2. The certificate pin

The key pair goes only to a server presenting the certificate `opnsense_api_cert_sha256` names. Read its SHA-256 from
this machine, at home:

```bash
openssl s_client -connect 192.0.2.1:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256
```

Compare it with the web UI's certificate, System → Trust → Certificates (the one System → Settings → Administration
names as the web GUI's), and set it in `local.yml`, beside `opnsense_address`:

```yaml
opnsense_address: 192.0.2.1
opnsense_api_cert_sha256: "AA:BB:...:99"
```

Replacing the web certificate means updating the pin: until then every run stops with "presented certificate SHA-256
…, not the pinned one; the API key was not sent". A restore brings the backup's certificate back, so the pin holds
across a reinstall.

## 3. Updating the router

The role runs only against OPNsense 26.7.2 or later (`opnsense_min_version`): the first release with
FreeBSD-SA-26:52's WireGuard fix, in the series whose API the role was written against. It never updates the router;
that is done here, from home, at a quiet time, since a major upgrade reboots it and takes the internet down for a few
minutes.

1. System → Firmware → Status → "Check for updates". Install what it offers and reboot when it asks.
2. A major release is offered only from the latest minor release of the series before it (26.7 from 26.1.11, say).
   Once that is installed, the Status tab offers the major upgrade: read its notes, run it, and reboot.
3. Check for updates again, and install the latest minor release of the new series.
4. Check the router still does what it did: the firewall rules (a major upgrade can move them, as 26.7 moved the
   legacy rules page to the `os-firewall-legacy` plugin), DHCP and DNS. `just check router` reads the DNS record and
   Dnsmasq's DHCP, changes nothing, and lists the lease each machine holds, so one that lost its address shows.

Never trust the "latest version" the firmware page's status shows before a check: it was stale on this router
twice, naming an older release than the check then found.

**A new series.** The role changes the DNS record and the DHCP only on a series it was tested on
(`opnsense_tested_series`, 26.7): on another, those stages refuse, in a dry run too, since an API that changed
between series could break the LAN, and the backups still run (`just deploy router --tags opnsense_backup`). Before
a major upgrade, run the role's tests against the new series, then add it to `opnsense_tested_series` in the role's
defaults.

## 4. The backups

Every save on the router makes a revision of its configuration, and its configuration history keeps the last 100
(Diagnostics → Configuration History). Every `just deploy router` compares the newest of them, the configuration the
router runs, with the newest backup on this machine, by its history id, and:

- backs it up when there is no backup yet, or when the router has changed since the newest backup (whose revision is
  still in its history);
- does nothing when the router runs the newest backup's revision;
- stops when the router's history lacks the newest backup's revision, changing nothing: the router was restored or
  reinstalled by hand since, or it made more than 100 revisions since the last run. `-e opnsense_restore=latest`
  puts the backup back on it (section 6); `--tags opnsense_backup -e opnsense_backup_accept=true` keeps the router's
  configuration as the newest backup instead (the tag, since the DHCP stage runs first and may refuse).

`just check router` says what it would back up and writes nothing.

The backups go to `~/.opnsense/homeserver` (`router_backup_dir` in `local.yml` for another place, outside the
repository), mode 0700, each named after its revision's history id (`config-<time>.xml`) and never deleted. Each is
encrypted in OPNsense's own format (AES-256-CBC, PBKDF2-SHA512, 100000 iterations), with the password in the vault as
`vault_opnsense_backup_password`: the router's own Restore page opens them with it, and so does `openssl enc -d
-aes-256-cbc -md sha512 -pbkdf2 -iter 100000` on the base64 between the `----` lines. Make it long and random, and
keep it, and a copy of the backups directory, in your password manager: nothing else opens them, and a backup that
lives only on this machine dies with it.

A run backs up only what it finds, so a change made in the web UI reaches a backup at the next `just deploy router`.
Run it after changing the router by hand.

## 5. The run

1. Set `opnsense_address` and `opnsense_api_cert_sha256` in `local.yml`, and the key pair and the backups' password in
   the vault.
2. `just check router`. Expect `OPNsense <version> at 192.0.2.1`, its kernel and base sets and its plugins, and "Would
   back up config-<time>.xml". An older router stops with "The router runs OPNsense 26.1.2; this role needs 26.7.2 or
   later": update it (section 3) and run it again.
3. `just deploy router` makes the first backup. A second run says "The newest backup is the revision the router runs".

An inventory made before the router group was added has none, and the run says to add `[router]` and `opnsense` to
`inventory`, as in `inventory.example`.

## 6. Restoring

A restore is never automatic: `-e opnsense_restore=latest` restores the newest backup, `-e
opnsense_restore=config-<time>.xml` a given one. OPNsense's API cannot upload a configuration, so the role logs in to
the web UI as root, with `vault_opnsense_root_password`, and restores it on the Restore page (System → Configuration →
Backups) as a person would: the whole file, the history flushed, the console settings kept, then a reboot, which takes
the internet down for a minute or two. It uploads the backup still encrypted, with its password. `just check router
-e opnsense_restore=latest` logs in, checks the backup's password and says what it would restore, restoring nothing.

**Onto the router** (it answers at `opnsense_address` with the pin and the key pair), to undo changes: the role backs
up what the router runs first, so nothing is lost, and restores nothing when the router runs that backup already.

**Onto a fresh install**, after a disk or the whole router died:

1. Install the same release as the backup or a newer one (the backup's first lines name its release: `head -2
   ~/.opnsense/homeserver/<newest>`), on the same hardware or one with the same network interfaces. In the installer,
   give root the password in the vault (`vault_opnsense_root_password`).
2. Connect this machine to the fresh router's LAN port. It answers on its factory LAN address (the console shows it)
   with a new certificate of its own and hands out addresses by DHCP. Set `opnsense_bootstrap_address` in `local.yml`
   to that address if it is not the router's usual one.
3. `just deploy router -e opnsense_restore=latest`. The router does not answer as the one known at `opnsense_address`,
   so the run reads the certificate the fresh install presents, prints its SHA-256 and stops, having sent nothing.
   Compare it with the one a browser shows at `https://<its address>`.
4. `just deploy router -e opnsense_restore=latest -e opnsense_bootstrap_cert_sha256=<it>`. The run logs in as root,
   restores the backup, and waits up to 15 minutes for the router to come back at `opnsense_address` with its old
   certificate and API key, which the backup holds. This machine may need its DHCP lease renewed meanwhile, since the
   LAN changes back to the usual one (reconnect the cable, or turn Wi-Fi off and on). The run then backs up what the
   restore left.

If the backup's interfaces are not all on the new machine, the router restores it but does not reboot, and the run
stops: at the router's console choose 1) Assign interfaces, give each a device, then 6) Reboot, and run `just deploy
router` again.

**Plugins the backup lists.** A restored configuration names its plugins, but the router keeps the packages it has, so
after the reboot the role installs the plugins the backup lists that the router lacks, through the router's own
"reinstall the configured plugins" (`api/core/firmware/syncPlugins`), and reads them again. When os-isc-dhcp was among
them and the backup has ISC's DHCP serve an interface, it starts ISC as root and reads its status: this is how the
takeover's fallback brings ISC back (section 8). The dry run names the plugins it would install, and when it would
install os-isc-dhcp from a backup that enables ISC, says the router may reboot once more to start it. This is the only
install the role ever makes, and nothing removes a plugin: onto a router that has os-isc-dhcp, the run refuses a backup
from after the takeover, which lists no os-isc-dhcp but still enables ISC, since ISC would serve the LAN there and
Dnsmasq could not run beside it, and a backup holding the role's DHCP objects when os-isc-dhcp would be installed after
it (one taken while a takeover had not finished, or from after a takeover onto a router with the plugin back), since no
run could tell which backup is from before them. Both name the takeover on the router as it is when it has the plugin;
the second also names the fallback, while the takeover's record names one. To go forward to Dnsmasq from the fallback,
run the takeover again. A run that restores leaves the LAN's DHCP as the backup has it; the next one refuses while ISC
serves the LAN (section 8).

**Without this repository**, the same backup restores by hand: the router's System → Configuration → Backups →
Restore, ticking "Decrypt" with the backups' password; or the installer's "Import configuration" from a USB stick
holding `conf/config.xml`, the backup, with `conf/config.secret`, its password (`opnsense-importer(8)`), both wiped
afterwards.

## 7. The apps' DNS record

With a cluster (`kubernetes_node_addresses` and `kubernetes_lb_traefik_ip` in `local.yml`), every `just deploy router`
keeps one host override in the router's Unbound: `*` under the apps' domain (`kubernetes_domain`, `homeserver.internal`
by default), to Traefik's address. Every name under the domain answers with it, the domain itself too, where Homepage
is. It shows in Services → Unbound DNS → Overrides, its description starting `homeserver:`, which marks it as the
role's: the role adds, corrects and deletes only overrides so marked, and never touches the others.

- **A change restarts Unbound:** OPNsense applies overrides by stopping Unbound and starting it again, a few seconds
  without DNS on the LAN. A run that changes nothing restarts nothing.
- **Refused before anything is written:** a wildcard for the router's own domain (System → Settings → General) or a
  DHCP domain, under which Unbound already answers for the router's own name, and an override or an alias inside the
  apps' domain: Unbound does not start with either. Give the apps another domain (`kubernetes_domain`). The role does
  not delete its record while an alias you made is bound to it, since that would delete the alias too.
- **Put back if Unbound does not start:** the restart answers ok either way, so the role reads Unbound's status for
  half a minute; if it is not running, the role restores the overrides as they were, applies them again and fails,
  saying whether Unbound started then. If it did not, the LAN has no DNS until it does, or until the router is
  restored (`just deploy router -e opnsense_restore=latest`, section 6).
- **Without a cluster** the role keeps no record, and deletes one a cluster left; a setup without the router in
  `local.yml` needs the record made by hand.

`just check router` says what it would add, correct or delete. Home Assistant keeps the name the router's DHCP gives
it, `homeassistant.lan.internal` with section 8's DHCP, never under the wildcard (`scripts/runbooks/haos.md`).

## 8. The LAN's DHCP

With `router_dhcp_range` in `local.yml`, the router's Dnsmasq serves the LAN's DHCP, and every `just deploy router`
keeps it: the pool, a day's leases from it; a host entry for each machine this repo knows, with a week's leases so
that a router outage shorter than that leaves every machine its address: the cluster's nodes at their addresses
(`kubernetes_node_macs`), the NAS and the Proxmox host at theirs with their MACs (`truenas_mac`, `proxmox_mac`), and
Home Assistant by name with an address from the pool; and the names, `<machine>.lan.internal` (`router_dhcp_domain`),
which Unbound forwards to Dnsmasq with the LAN's reverse zone, so names and addresses resolve both ways. Dnsmasq
answers DNS on port 53053 of the router itself; the LAN still asks Unbound on 53.

```yaml
router_dhcp_range: 192.0.2.100-192.0.2.199
truenas_mac: "<mac>"
proxmox_mac: "<mac>"
```

Each object the role writes has a description starting `homeserver:`; the role adds, corrects and deletes only those.
A change restarts Dnsmasq (and Unbound when a forward changed), and the role reads each one's status until it runs,
putting the objects back if one does not. Refused before anything is written: a host the router has that shares a
name, a MAC or an address with one of the role's, another range on the LAN, a forward of the LAN's domain, and Kea's
DHCPv4 on. Deleting `router_dhcp_range` does not hand DHCP back to anything: the run refuses while Dnsmasq holds the
role's objects. The report ends with each machine's lease.

**The takeover**, once, from ISC's DHCP (the os-isc-dhcp plugin), which every run refuses while it is installed, even
when its configuration serves no interface, since only the takeover removes it:

1. Set `router_dhcp_range` to ISC's own range on the LAN (Services → ISC DHCPv4 → LAN shows it), so clients keep their
   addresses, and the MACs above. The domain must differ from the apps' (`kubernetes_domain`).
2. `just check router` refuses: the role's user lacks "Services: Dnsmasq DNS/DHCP: Settings". Grant it, which
   changes nothing else: `just check router --tags opnsense_privileges -e opnsense_grant_privileges=true` says what it
   would grant, and `just deploy router --tags opnsense_privileges -e opnsense_grant_privileges=true` grants it.
3. `just check router -e opnsense_dhcp_takeover=true`. It logs in as root, reads ISC's state and leases, and prints
   the takeover's steps and what it would write. Refused, with nothing changed: ISC on another interface too, a range
   that is not ISC's, Kea on, and a reserved address ISC has leased to another device (both would answer at it).
4. `just deploy router -e opnsense_dhcp_takeover=true`. It backs the router up
   first and names that backup as the fallback; writes Dnsmasq's objects with Dnsmasq off, deleting the router's own
   host entries that share a name, a MAC or an address with the role's; stops ISC; starts Dnsmasq and restarts
   Unbound; and removes os-isc-dhcp, so a reboot cannot start both. If ISC does not stop or Dnsmasq or Unbound do not
   start, it puts the router back as it found it, reads it again and fails, saying whether it is as before; when it is
   not, restore the fallback the message names. If only the removal fails, Dnsmasq already serves: run the same
   command again, which only removes the plugin. A takeover interrupted half way, or one whose router changed since
   (a reboot after a failed removal), stops the next run, with the switch or without, with nothing changed, naming
   the fallback: restore it (`just deploy router -e opnsense_restore=<backup>`), then run the takeover again. Its
   record, `takeover.json` in the backup directory, says how far it got; the restore of its fallback deletes it.
5. Clients renew at half their lease, from ISC's within its lease time; a machine whose entry reserves another address
   moves to it at renewal. The cluster's nodes may need their VMs restarted: `just suspend --all`, then
   `just resume --all`. Then `just check homeassistant`.
6. Check: `just check router` changes nothing and lists every machine's lease; `dig homeserver-cp-1.lan.internal
   @192.0.2.1` answers the node's address, and `dig -x` on that address answers the name.
7. **The fallback**, if a check fails: `just deploy router -e opnsense_restore=<the backup step 4 named>`. The router
   reboots into it, the role reinstalls os-isc-dhcp (section 6) and starts ISC, and Dnsmasq is off. To keep ISC's
   DHCP, delete `router_dhcp_range`, `truenas_mac` and `proxmox_mac` from `local.yml`: until then every run refuses.
