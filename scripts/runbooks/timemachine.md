# Time Machine backups of the Macs on the NAS

Each Mac listed in `local.yml`'s `timemachine_backups` backs up with Time Machine to a share of its own on the NAS, over
SMB on the LAN. `just deploy truenas` makes, per Mac, a dataset on the redundant pool (`persistent/timemachine/<name>`,
with the quota given and a refquota of three quarters of it), a weekly snapshot task kept eight weeks, an SMB-only login
`tm-<name>` with the uid given, its directory owned by that login alone (0700), and a Time Machine share `tm-<name>`
whose own option snapshots the dataset after completed backups (below), and which refuses SMB from the Proxmox host's
address. It turns SMB on with the Apple extensions and transport encryption required, announces the NAS over mDNS alone,
and takes the API key's own user out of SMB first: `roles/truenas/README.md` says why each. The role refuses to start
SMB while an SMB login it does not list exists (below).

The Mac encrypts its backup itself, with a password that never leaves it and your password manager, so whoever can
read the NAS cannot read the backup. The SMB login protects the backup's existence, not its contents.

Not from the tailnet or a tunnel: SMB answers on the LAN alone. Away from home a Mac keeps its hourly local snapshots
and backs up when it is home again.

## Before the first run

1. **The Mac in `local.yml`**, with its name (lower-case letters, digits and hyphens, up to 16), its dataset's quota
   in GiB and its login's uid (3000 or more, a number of its own, which a rebuilt NAS gives it again):

   ```yaml
   timemachine_backups:
     - {name: laptop, quota_gib: 2048, uid: 3101}
   ```

   `just init` asks for it with a NAS. The quota counts the disk image and its snapshots, and reserves nothing. The
   Mac sees a disk of three quarters of it, the refquota, which counts the image alone; give the Mac itself a limit of
   about half the quota (below), and the rest of the quota is the snapshots' room.
2. **Its SMB password in the vault**, 20 characters or more, long and random (`openssl rand -base64 30 | pbcopy`, which
   prints nothing, or your password manager's generator), and in your password manager: `just vault`, then

   ```yaml
   vault_timemachine_passwords:
     laptop: <password>
   ```

   The run refuses a Mac without one, and a password for a name `timemachine_backups` does not list.
3. **If TrueNAS requires two-factor authentication** for its logins, the API key's user needs it set up too: TrueNAS
   otherwise refuses the run's change to that user, taking it out of SMB, and a dry run cannot show that. In 25.10 the
   switch is not under Credentials but on System, Advanced Settings (Global Two Factor Authentication); the read-only
   API call `auth.twofactor.config` gives it as `enabled`.

## The run

```bash
just check truenas      # what it would make, change and start
just deploy truenas
just deploy truenas     # changes nothing
```

The dry run shows, and nothing else: the announcements (mDNS on, NetBIOS and WS-Discovery off), the
`persistent/timemachine` dataset and the Mac's, the weekly snapshot task, the SMB settings, the API key's user out of
SMB, the login, its directory's owner, the share, and the SMB service enabled and started by the SMB stage.

## On the Mac

1. On mains power and, for the first backup, on Ethernet: the first backup copies everything.
2. System Settings, General, Time Machine, Add Backup Disk: choose `tm-<name>` on the NAS (it is announced over
   Bonjour) and log in as `tm-<name>` with the vault's password; let the keychain keep it. Turn **Encrypt Backup** on
   with a password of its own, and put that password in your password manager: without it nothing restores. Use the
   settings window, not `tmutil setdestination`: only the window offers encryption, and a network backup made without
   it must be erased to gain it.
3. Set the Mac's own limit, about half the quota, in the same dialog's "maximum space used for backups", or with
   `sudo tmutil setquota <destination id> <GB>` (the id from `tmutil destinationinfo`; `tmutil` needs a Terminal with
   Full Disk Access, in System Settings, Privacy & Security): 1000 GB for a 2048 GiB quota.
   Time Machine thins its history there. Should the image pass 80% of the refquota (1229 GiB for that quota), TrueNAS
   raises an alert: the Mac's limit is then missing or too high.
4. Let the first backup finish, then let one hourly backup run by itself: a known failure of macOS 26.4 shows only in
   the backups Time Machine starts on its own (below).

## Checking it

- On the Mac, in a Terminal with Full Disk Access: `tmutil destinationinfo` names the destination, and `sudo tmutil
  listbackups` lists the backups; bring one file back through Time Machine's own window. `tmutil destinationinfo` does
  not say whether the backup is encrypted: while a backup runs, `diskutil apfs list` shows the disk image's volume,
  "Backups of <the Mac's name>", as FileVault: Yes (the Mac's own volumes say so too, so read that one's line).
- If the Mac runs Tailscale and accepts the tailnet's subnet routes, check at home that it reaches the NAS directly:
  `route -n get <the NAS's address>` names an `en…` interface, not `utun…`. Through the tunnel the share refuses it
  (it comes from the Proxmox host's address then) and the tailnet guard drops SMB besides, so backups fail at home
  while Tailscale is up; if so, turn Use Tailscale Subnets off on the Mac at home.
- `just status nas` shows each Mac's backup on its `Macs` line: when the newest completed, its use against its quota,
  and what its snapshots hold. A backup ten days old or more is a thing to do, and so is one never completed or a Mac
  with no share yet; an active Mac whose share is disabled or whose dataset is missing is a problem.
- On the NAS, read-only: the dataset's snapshots (Datasets, the Mac's dataset, Snapshots) show an `aapltm-<epoch>`
  about a minute after a completed backup, though none within 15 minutes of the one before, and a `weekly-` one each
  Sunday. Samba deletes its `aapltm-` snapshots older than a week when the Mac next opens the backup, as long as more
  than three newer remain, so a Mac that stays connected for days keeps more; TrueNAS alerts at 512 snapshots of a
  share.
- **Over the first months**, until the disk image has grown to the Mac's limit and for eight weeks after: the dataset's
  space used by snapshots (`usedbysnapshots`: `just status nas`, or the dataset's page) stays well inside the room
  between the Mac's limit and the quota. Once the image is full, Time Machine writes each backup into the space it
  thins, and the snapshots keep every block it overwrites for up to eight weeks. Should they take the rest of the
  quota, writes fail inside a disk image that still shows free space, which can damage it. If the dataset nears its
  quota, raise `quota_gib` and `just deploy truenas`, or keep the weekly snapshots fewer weeks (`lifetime_value` in
  `group_vars/nas/timemachine.yml`, a change to the repo). Lowering the Mac's limit frees nothing the snapshots hold.
  TrueNAS raises no quota alert for a Mac's own dataset, since its refquota is smaller, but does for their parent,
  whose quota is every Mac's together, at 80% and 95%: with one Mac that is the Mac's own figure. `just status` warns
  too, per Mac: a thing to do at 80% of its quota and a problem at 90%.

## Rotating the SMB password

The role sets a login's password when it makes the login, and after that only when told: it never reads the one
TrueNAS holds, whose hash is as good as the password for SMB.

1. Put the new password in the vault (`just vault`) and in your password manager.
2. `just deploy truenas -e '{"truenas_users_reset": ["tm-<name>"]}'`: that run sends it, and says so as
   `<secret, changed>`.
3. On the Mac, automatic backups now fail rather than ask: start one with Back Up Now, which asks for the new password,
   or update the NAS's entry in Keychain Access, which may be in the System keychain.

## A new or erased Mac taking over a backup

Restore it with Migration Assistant from the Time Machine backup, or, on a Mac set up by hand, add the same disk (step 2
above) and, when Time Machine offers, keep the existing backup; `sudo tmutil inheritbackup <the .sparsebundle's
path>` does the same from the command line, with the share mounted, and may need `tmutil setdestination` and
`tmutil associatedisk` too (`man tmutil`). A Mac that will not start restores from macOS Recovery: Restore from Time
Machine, the NAS's share, the `tm-<name>` login and its password, then the backup's own encryption password. The
share's volume id is derived from the Mac's name, so a NAS rebuilt from scratch announces the same volume.

## A lost or stolen Mac

Its keychain holds the SMB password, so that password must never take effect again. Retire it (below) and replace
its password in the vault at once, or, to go on backing up from a replacement under the same name, put a new password
in the vault and reset the login (rotating, above). Never lock the login in TrueNAS's web UI instead: an active Mac's
login is wanted unlocked, so the next `just deploy truenas` would unlock it. Un-retiring a Mac turns its password back
on and sends the vault's: put a new one there first, whenever the old one may be known.

## Rolling back after a damaged disk image

Time Machine verifies a network backup now and then, and when it finds the disk image damaged it says it "must create a
new backup", which would throw the history away. Answer **Back Up Later**: the snapshots hold earlier states of the
image. A rollback to anything but the newest snapshot destroys every snapshot after it, so prove a snapshot good before
rolling back to it. What the role never does, deleting, rolling back and a snapshot's check clone with its temporary
share, is the owner's alone, made in TrueNAS's web UI only where a runbook says how; never an agent's.

1. On the Mac, turn automatic backups off and wait for any backup to stop. In TrueNAS's web UI, turn the Mac's share
   off (Shares, SMB) until step 5, so that nothing writes to the image while it is checked and rolled back.
2. Pick a candidate (Datasets, the Mac's dataset, Snapshots): the newest `aapltm-` snapshot, taken with the image at
   rest; after that, older ones in turn, `aapltm-` or weekly. Damage is often older than its discovery.
3. Check it without touching the backup: clone it (the snapshot's Clone to New Dataset) to
   `<persistent>/timemachine/<name>_check` (an underscore, which no Mac's name can hold), add an SMB share of that path,
   `tm-<name>_check`, with the default purpose and the Proxmox host's address in its Hosts Deny, and on the Mac
   connect to it (Finder, Go, Connect to Server, `smb://<nas>/tm-<name>_check`) as `tm-<name>`. Open the
   `.sparsebundle` with the backup's encryption password, run First Aid on its volume in Disk Utility, and eject it.
   The image is sound when First Aid reports nothing it had to repair; it repairs the clone, never the backup.
4. Delete the check share, then the clone. If the image was sound, roll the Mac's dataset back to that snapshot: the
   newest needs nothing more; an older one needs the safety level Newer Clone, which lets the rollback destroy the
   newer snapshots (the clone is gone by then). If not, go back to step 2 with the next older one.
5. Turn the Mac's share back on (or `just deploy truenas`, which does), turn automatic backups on again, and back up.

## Restoring from a snapshot without a rollback

Files from a state Time Machine has since thinned come back the same way, with nothing rolled back: clone the snapshot
and share the clone as in step 3 above, `<name>_check` and its Hosts Deny included, open its `.sparsebundle`, and browse
the backups' folders in Finder, or point Migration Assistant at it for a whole Mac. Delete the share, then the clone,
afterwards. What the role never does, deleting, rolling back and a snapshot's check clone with its temporary share, is
the owner's alone, made in TrueNAS's web UI only where a runbook says how; never an agent's.

## When automatic backups fail with "error 80"

macOS 26.4 broke automatic backups to Samba servers: they fail with "incorrect username or password" while a backup
started by hand works. It was reported fixed in macOS 26.5, and reported back since. To see whether a Mac has it:

```bash
log show --last 2h --predicate 'process == "backupd" OR process == "NetAuthSysAgent"' | grep -i "error: 80"
```

The workaround the report describes, an entry for the server in root's `serverMarkers.plist`, is at
https://porotnikov.com/post/mac/2026-04-07-time-machine-backup-failure-linux-samba-known-server-marker/ ; use it only
when those log lines are there, and keep the local disk's backups going meanwhile.

A sporadic kernel panic in `smbfs` during backups was also reported, on macOS 26.6.2 against this TrueNAS release: if
one shows, report it to Apple, set Time Machine to back up daily, and lean on a local disk until an update.

## Retiring a Mac

1. Add `retired: true` to its entry in `local.yml` (`{name: laptop, quota_gib: 2048, uid: 3101, retired: true}`) and
   `just deploy truenas`. Its login is taken out of SMB, locked and its password disabled (TrueNAS keeps the hash,
   unused), its share and weekly task are disabled, and its dataset and snapshots stay as they are. With no Mac left
   backing up, the SMB stage stops SMB, and no login check stands in the way of that. Its password can then leave the
   vault, and must when the Mac was lost or stolen: un-retiring it turns its password back on and sends the vault's.
2. **Keep the entry, retired, for as long as its dataset is on the NAS.** The run counts the Macs `local.yml` lists,
   and nothing else: their parent dataset's quota is the sum of theirs, and the check of the section refuses a uid two
   Macs share. With the entry gone and its backup kept, the parent's quota falls below what the datasets under it
   hold, which TrueNAS refuses, or leaves the other Macs less room than their quotas say; and `just init` may offer a
   new Mac the uid the old login still holds, which the NAS refuses halfway through a run.
3. **Deleting the backup itself** is by hand, as `teardown.md` does for the cluster's datasets. What the role never
   does, deleting, rolling back and a snapshot's check clone with its temporary share, is the owner's alone, made in
   TrueNAS's web UI only where a runbook says how; never an agent's. Once you no longer want it, remove the entry from
   `local.yml` first, or the next run makes them again; then, before the next `just deploy truenas`, remove in
   TrueNAS's web UI the share (Shares, SMB), the snapshot task (Data Protection), the login (Credentials, Users) and the
   dataset with its snapshots (Datasets), in that order.

## When the deploy refuses an SMB login

While a Mac or a Windows PC backs up (`windowsbackup.md`), `just deploy truenas` refuses to start or keep SMB while a
local login it does not know has SMB on, since that login could log in over the network; the message names it and says
whether SMB runs already.

- **A `tm-<name>` or `wb-<name>` login**: a Mac or a PC whose entry left `local.yml` (`timemachine_backups` or
  `windows_backups`) while it still backed up. Put the entry back with `retired: true`, which closes its login.
- **Any other**, such as a user made in TrueNAS's web UI, which makes every new user an SMB login unless told: name it
  in `local.yml`'s `truenas_smb_closed_users: [<name>]` and deploy. It is taken out of SMB and otherwise left alone.
- **To stop SMB meanwhile**, retire every Mac and every PC: a run that stops SMB is never refused.
