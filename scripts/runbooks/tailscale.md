# Remote access through Tailscale

The Proxmox host joins your tailnet (`roles/proxmox_tailscale`, with `tailscale_enabled`), reachable at its tailnet
address. With `tailscale_advertise_routes` it is also the LAN's Tailscale subnet router: every VM on its bridge, the
NAS, the router and every app behind Traefik answer from your tailnet at their LAN addresses, and none of them runs
Tailscale. The role installs and keeps Tailscale on the host. This runbook covers what only Tailscale's admin
console can do (pasting the policy `roles/tailscale_policy` renders, DNS and the auth key), the run itself, and how
to check it all from outside.

Values are named by their variable in `group_vars/all/local.yml`; examples use RFC 5737 placeholders:

- `192.0.2.0/24` for the LAN (`tailscale_advertise_routes`), and `192.0.2.0/23` for the prefix the host advertises,
  one bit wider (section 5);
- `192.0.2.1` for the router;
- `192.0.2.10` for the NAS (`truenas_static_address`);
- `192.0.2.20` for the Proxmox host (`proxmox_address`).

## Why the NAS needs care

With routes only: without them, nothing on the LAN is reachable from the tailnet. As the subnet router, the host
masquerades every tailnet client to its own LAN address, and the NAS exports the VM disks and backups to that address
alone, with root kept as root. Any tailnet client allowed to reach the NAS's NFS ports would be trusted like the host.

Two controls stop that, each enough alone:

- **the tailnet policy below**, which gives the NAS only its HTTPS port, and a Mac that backs up over the tailnet its
  SMB port besides;
- **the role's guard on the host** (`roles/proxmox_tailscale/README.md`), which drops everything else to the NAS
  whatever the policy says.

Both are allow-lists. The NAS's mountd, statd and lock manager listen on random ports, so a list of NFS ports to block
would miss them.

## 1. The policy, before anything else

A new tailnet lets every device reach every other on every port, subnet routes included, and the host would reach
every device of yours. **Put this setup's policy in the tailnet before the host's first run.** `roles/tailscale_policy`
renders it from `local.yml`, and with an OAuth client of the tailnet's writes it there itself; this section says how,
and what each entry is for.

1. **Render it.** In `group_vars/all/local.yml`, beside `tailscale_enabled` or `tailscale_advertise_routes`, set
   `tailscale_login` to your login, as the admin console's Users page shows it (`you@example.com`, or `you@github`).
   Run `just check tailnet`. It changes no machine: it writes the whole policy to `policy.hujson` in this setup's own
   directory under `~/.tailscale/homeserver/` (`tailscale_policy_dir`), outside the repository and readable by you
   alone, and NEXT STEPS says where.
   `just deploy proxmox` and `just deploy` write it too, in their first play.
2. **Keep what is yours.** The file is the whole policy, and pasting it replaces everything in Access controls, the
   rule that allows everything included (under `grants` as `{"src": ["*"], "dst": ["*"], "ip": ["*"]}`, or in an
   older tailnet under `acls` as `{"action": "accept", "src": ["*"], "dst": ["*:*"]}`). Anything else the tailnet's
   policy holds that you mean to keep, such as another project's tags, grants and tests, goes into
   `tailscale_policy_extra` in `local.yml`, in YAML with the policy's own section names
   (`roles/tailscale_policy/README.md`, "Your own entries"); then run `just check tailnet` again.
3. **Let the run write it.** In the admin console, open Settings, Trust credentials, and generate an OAuth client
   with the scope Policy File (write) alone and no tags; the console adds the two read scopes that go with it. Never
   give it Auth Keys, Devices: Core or Feature Settings. Put its id and secret in the vault (`just vault`) as
   `vault_tailscale_policy_client_id` and `vault_tailscale_policy_client_secret`: Tailscale shows the secret once. Then
   run `just check tailnet` again: with a read-only token it reads the tailnet's policy, has Tailscale check the new
   one and shows what the write would change, by section and entry, never the policy whole.

   The first time, the tailnet's policy carries no marker of this project's, so the run refuses to replace it. Once
   `just check tailnet` shows only what you mean to change, write it once, replacing what is there:

   ```bash
   just deploy tailnet -e tailscale_policy_overwrite=true
   ```

   From then on `just deploy tailnet`, and `just deploy proxmox` in its first play, writes each change, after backing
   the old policy up to `backups/` in that directory (never deleted; a write that failed leaves its backup ending
   `.pending`), and turns on the console's lock on Access controls, linking here. A policy saved in the console since is
   refused, with what the write would undo: move what you mean to keep into `tailscale_policy_extra`, then replace it
   with the same switch. To go back, `just deploy tailnet -e tailscale_policy_restore=latest` writes back this setup's
   newest backup of a write that happened (or name one of its files); the next run writes this setup's policy again, or,
   for a backup this setup did not write, such as the policy the first write replaced, refuses it until the overwrite.
   `just status` says on its Tailscale section whether the tailnet holds this setup's policy.
4. **Or paste it.** Without the client, the run only writes the file. In the admin console, open Access controls,
   replace the whole text with the file's, and save; paste it again whenever `local.yml` changes what it renders (the
   routes, the NAS, a Mac's `tailnet_address`, your own entries), which each run says.

Either way, Tailscale runs the `tests` on every save and refuses a policy that fails them. They are the check on the
policy alone: the host's guard would hide a policy that lets too much through, so the checks from outside (step 9)
cannot. A policy that still allows everything fails the NAS's `deny` lines. The file carries its own comments; for a
setup with routes, a NAS and a Mac that backs up over the tailnet it says, with the placeholders above (its header and
marker left out here):

```jsonc
{
  // The host's tag, which only the tailnet's admins may give a device.
  "tagOwners": { "tag:homeserver": ["autogroup:admin"] },
  // The host's route is approved as soon as it is advertised, after a reinstall too: the prefix it advertises, one
  // bit wider than the LAN (section 5). An approver for the LAN's own /24 does not approve it.
  "autoApprovers": { "routes": { "192.0.2.0/23": ["tag:homeserver"] } },
  // The Mac that backs up over the tailnet: its tailnet_address, named for the tests.
  "hosts": { "mac-laptop": "<the Mac's tailnet address>" },
  // The LAN without the NAS, whose NFS shares trust the Proxmox host's address.
  "ipsets": { "ipset:lan-but-nas": ["add 192.0.2.0/24", "remove 192.0.2.10"] },
  "grants": [
    // Your devices: every LAN address but the NAS, on every port (the router's DNS included).
    { "src": ["autogroup:member"], "dst": ["ipset:lan-but-nas"], "ip": ["*"] },
    // The NAS: its web UI and API only. Never NFS (2049), the port mapper (111) or mountd.
    { "src": ["autogroup:member"], "dst": ["192.0.2.10"], "ip": ["tcp:443"] },
    // That Mac alone, its SMB.
    { "src": ["<the Mac's tailnet address>"], "dst": ["192.0.2.10"], "ip": ["tcp:445"] },
    // The host itself, at its tailnet address.
    { "src": ["autogroup:member"], "dst": ["tag:homeserver"], "ip": ["*"] },
    // Your devices among themselves.
    { "src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"] }
  ],
  // Tailscale's own rule for a new tailnet, kept: Tailscale SSH to your own devices. The host runs no Tailscale SSH.
  "ssh": [
    { "action": "check", "src": ["autogroup:member"], "dst": ["autogroup:self"], "users": ["autogroup:nonroot", "root"] }
  ],
  // No grant has tag:homeserver as its source: the host cannot start a connection to any of your devices.
  "tests": [
    {
      "src": "you@example.com",
      // The NAS's web UI, the Proxmox UI at the host's LAN address, and the host's SSH and UI at its tailnet address,
      // so no save, a console edit's included, can cut remote access to it.
      "accept": ["192.0.2.10:443", "192.0.2.20:8006", "tag:homeserver:22", "tag:homeserver:8006"],
      // NFS, the port mapper, SSH and SMB on the NAS.
      "deny": ["192.0.2.10:2049", "192.0.2.10:111", "192.0.2.10:22", "192.0.2.10:445"]
    },
    // The Mac: its SMB, and still no NFS.
    { "src": "mac-laptop", "accept": ["192.0.2.10:445"], "deny": ["192.0.2.10:2049"] }
  ]
}
```

The render picks the variant from `local.yml`, so there is nothing to choose by hand. Without a NAS it leaves out the
`ipsets` entry, the NAS's grants and the NAS's lines in `tests`, and the first grant names the LAN's prefix itself.
Without a Mac that backs up over the tailnet (`scripts/runbooks/timemachine.md`, Away from home) it leaves out
`hosts`, the Mac's grant and its test: SMB stays the LAN's alone. The grants name the LAN, never the other half of the
wider prefix, and the host's guard drops anything sent there besides: tailnet clients reach the LAN's own prefix
alone. **The host alone** (`tailscale_enabled` without routes) keeps `tagOwners`, the host's grant, your devices'
grant and the SSH rule, and its test reaches the host at its tailnet address alone, which is all the tailnet reaches.

## 2. DNS

With routes only. Without them the router is out of the tailnet's reach, and MagicDNS already names the host.

In the admin console's DNS settings, add a nameserver: the router's LAN address, restricted to two domains:

- the cluster's domain (`kubernetes_domain`, `homeserver.internal` by default);
- the router's local domain, the search domain in the Proxmox host's `/etc/resolv.conf`.

Unbound on the router then answers with the same wildcard record as at home. The queries reach it masqueraded to the
Proxmox host's address, which its default access list already allows. Leave MagicDNS as it is.

## 3. Signing in to the Proxmox host

Its web UI and its SSH are now one hop from every device the policy admits, and a fresh install takes root's password
for both. `just status` lists what is left of this section as things to do.

- **Two-factor for `root@pam`**, in the web UI, which shows the app its QR code: Datacenter → Permissions → Two
  Factor → Add → TOTP. Add recovery keys too and keep them in the password manager; alone they are not enough, since
  each works once. SSH is not affected.
- **SSH by key alone.** Ansible's key must work already, which the first line checks before the second shuts the
  password out. The third prints `permitrootlogin without-password`; `ssh -o PubkeyAuthentication=no <host>` may still
  ask for the password, and refuses the right one too:

  ```bash
  ssh -o PasswordAuthentication=no <host> true && echo the key works
  ssh <host> 'echo "PermitRootLogin prohibit-password" > /etc/ssh/sshd_config.d/10-root-by-key.conf && sshd -t && systemctl reload ssh'
  ssh <host> 'sshd -T | grep -i permitrootlogin'
  ```

  A file in `sshd_config.d` wins over `sshd_config`, where the installer writes `PermitRootLogin yes`.

## 4. The auth key

In the admin console, open Settings → Keys and generate an auth key:

- one-off (not reusable);
- pre-approved;
- tagged `tag:homeserver`;
- not ephemeral;
- with the shortest expiry that covers the run.

Copy it once into the vault: `just vault`, as `vault_tailscale_auth_key`. The first run spends it; a spent key
left there does nothing.

## 5. The run, from home

1. In `group_vars/all/local.yml`, set `tailscale_enabled: true`, and for the subnet router
   `tailscale_advertise_routes: [<the LAN's prefix>]`, with `tailscale_login` (section 1). Update the password-manager
   copy of `local.yml`. The host advertises the prefix one bit wider (`tailscale_routes_wider` in
   `group_vars/all/tailscale.yml`): a
   /23 for a /24 LAN, whose third number is the LAN's when even and the one below when odd (`192.0.2.0/24` gives
   `192.0.2.0/23`, `x.y.7.0/24` gives `x.y.6.0/23`). A Mac at home then keeps its own route to the LAN, the more
   specific, and stays off the tunnel (section 8); the LAN's own prefix would tie with it, and which one it takes is
   not documented. The guard still lets tailnet clients reach the LAN's prefix alone. The policy's auto-approver
   (section 1) names the wider prefix.
2. Run `just check proxmox`. Expect:
   - the keyring, `tailscale.sources`, the packages, the guard's three files and, with routes, the sysctl file;
   - "Would enable the guard at boot and load the guard";
   - with routes, "IPv4 forwarding is off" (without, forwarding is left alone);
   - "Would log the node in with the auth key".
3. Run `just deploy proxmox`, **from home**. `just deploy proxmox` upgrades Tailscale with the rest of the
   host whenever a new release is out, which restarts it. Run from away, that drops the connection the run itself uses.
   An OpenSSH session usually rides it out, but if dpkg is interrupted, `dpkg --configure -a` over a new session
   repairs it, and if Tailscale does not come back, remote access waits until you are home.
4. Run `just deploy proxmox` again. The Tailscale tasks report no change, and the last one says "Nothing for the
   admin console to fix." It may also print Tailscale's own warning that UDP GRO forwarding is suboptimal on `vmbr0`;
   that concerns throughput only.
5. On the host, check the guard:
   - `nft list table inet tailnet_guard` shows the LAN's own prefix in `routes`, and every address `local.yml` gives
     the NAS in `guarded`;
   - `systemctl show -p Requires,After tailscaled` names `tailnet-guard.service`.

`just status tailscale admin` says the same from this machine at any time: the node, its routes as served or
not, the guard as loaded, forwarding, what only the admin console can fix, and the tailnet address of each admin page.
With a cluster, `just status apps tailscale` adds how the apps answer from the tailnet and whether the tailnet's
split DNS (step 2) sends their domain to the router, read from this machine's own Tailscale.

### A host that advertised the LAN's own prefix

A host set up before the route was advertised wider advertises the LAN's own prefix, which the policy approves. The
first `just deploy proxmox` of the newer role advertises the wider one and withdraws the old: an approver for the LAN's
own prefix does not cover it, and Tailscale applies approvers only as it receives an advertisement, so the LAN drops
off the tailnet, the run's own connection with it when run from away.

1. First, put the policy in the tailnet (section 1), whose approver names the wider prefix: `just deploy tailnet` with
   the policy client, else paste the file `just check tailnet` writes and save.
2. Then `just check proxmox`, which shows the routes changing, and `just deploy proxmox`, from home if you can.
3. Should the route still wait for approval, approve it in the admin console (Machines, the host, Edit route
   settings). From away, the host itself still answers at its tailnet name meanwhile: `ssh root@<name>`.

## 6. The machine in the console

In the admin console, the host must show three things:

- tagged `tag:homeserver`;
- key expiry disabled (tagged machines have it so by default);
- with routes, the route approved.

If Tailnet Lock is on, sign the node from a signing device: `tailscale lock sign`.

## 7. Optional: direct connections

OPNsense's outbound NAT randomises source ports, so peers may connect through Tailscale's DERP relays. That works,
only slower. For direct connections:

1. Open Firewall → NAT → Outbound, in hybrid mode.
2. Add a rule for the Proxmox host's address, UDP, source port 41641, with "static port".

`tailscale ping <the host's tailnet name>` says whether a connection is direct or relayed.

## 8. Your devices

Without routes, a device needs nothing more than Tailscale. With them:

- **Phones and laptops:** macOS, iOS, Windows and Android use subnet routes by default. Linux needs
  `tailscale set --accept-routes`.
- **At home:** LAN traffic through the tunnel still works, but stops while the host is down, the NAS sees the host's
  address, and a Mac's Time Machine backup fails or takes the long way (`scripts/runbooks/timemachine.md`).
  - **macOS** picks the most specific route: its own route to the LAN beats the host's, one bit wider (section 5), so
    LAN traffic goes straight to the target. `route -n get <the NAS's address>` names `en…` for the LAN and `utun…`
    for the tunnel.
  - **Linux** does not: tailscaled's routing rule reads the tailnet's routes before the system's own table, whatever
    their length, so a Linux device that accepts routes sends LAN traffic through the host at home
    (`ip route get <the NAS's address>` names `tailscale0`). Turn the routes off there:
    `tailscale set --accept-routes=false`.
  - **Any other device**, or a Mac that still names `utun…` at home: check the same way, and on iOS and macOS turn on
    VPN On Demand, so that Tailscale disconnects on your home Wi-Fi.

## 9. Check it from outside

The policy's tests check the policy alone on every save (step 1). These check both controls together, then the guard
alone. From a phone on mobile data:

- **The host**, at its tailnet name (MagicDNS) or address: `https://<name>:8006` loads the Proxmox UI, and
  `ssh root@<name>` connects. Without routes, that is all there is to check, with the reboot at the end; the
  rest needs routes.
- **The LAN:**
  - `ssh` into a VM at its LAN address;
  - `https://<proxmox_address>:8006` loads the Proxmox UI;
  - Home Assistant answers by its name;
  - with a cluster: `http://<app>.<domain>` loads through Traefik, and `kubectl get nodes` works.
- **Names:** `nslookup <app>.<domain>` answers with Traefik's address.
- **The NAS:** its UI on 443 loads, and these all **time out**:
  - `nc -vz <nas> 2049`
  - `nc -vzu <nas> 2049`
  - `nc -vz <nas> 111`
  - `showmount -e <nas>`
  - `nc -vz <nas> 445`: SMB, which only a Mac that backs up over the tailnet reaches
- **The guard alone**, with a NAS. Widen the policy for one test device to every port on the NAS for a few minutes:
  1. The commands above must still time out.
  2. On the host, `nft list counters table inet tailnet_guard` shows `guarded_dropped` rising, and
     `journalctl -k -g tailnet-guard` shows the drops.
  3. Put the policy back.
- **After a reboot.** Reboot the host once, at a quiet time:
  - remote access comes back by itself;
  - `systemd-analyze critical-chain tailscaled.service` shows the guard first.

Test the guard's fail-closed behaviour only at the console, never from away:

1. Add a line nft rejects to `/etc/nftables.d/tailnet-guard.nft`, then run `systemctl restart tailnet-guard`. The
   restart stops `tailscaled` along with the guard, the guard fails to start again, and `tailscaled` stays down:
   `systemctl status tailscaled` names the failed dependency. The old table stays loaded, since the unit has no stop
   command.
2. `just deploy proxmox` puts the file back, loads the guard and starts `tailscaled` again.

`systemctl stop tailnet-guard` stops Tailscale the same way, and the next `just deploy proxmox` starts both again.

## After a reinstall of the host

The node's identity lived on the old boot drive.

1. In the admin console, delete the old machine first, or the new one is named `<hostname>-1`.
2. Make a new key (step 4) and run `just deploy proxmox`.

With routes, the auto-approver approves the route again.

## Removing it

1. Remove `tailscale_enabled` and `tailscale_advertise_routes` from `local.yml`. The role then does nothing, and
   removes nothing. (Removing only the routes keeps the host on the tailnet: the next run withdraws them.)
2. On the host:

   ```bash
   tailscale logout
   apt purge tailscale tailscale-archive-keyring
   systemctl disable --now tailnet-guard
   rm /etc/systemd/system/tailnet-guard.service /etc/systemd/system/tailscaled.service.d/10-tailnet-guard.conf
   systemctl daemon-reload
   nft destroy table inet tailnet_guard
   rm /etc/nftables.d/tailnet-guard.nft /etc/apt/sources.list.d/tailscale.sources /etc/sysctl.d/99-tailscale.conf
   sysctl -w net.ipv4.ip_forward=0
   ```

3. Delete the machine in the admin console.
