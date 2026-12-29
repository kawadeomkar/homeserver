# Windows PCs' backups on the NAS

Each PC listed in `local.yml`'s `windows_backups` backs up its whole disk with Veeam Agent for Microsoft Windows, free
edition, to a share of its own on the NAS, over SMB on the LAN. `just deploy truenas` makes, per PC, a dataset on the
redundant pool (`persistent/windowsbackup/<name>`, with the quota given, under a parent whose quota is every PC's
together), two snapshot tasks, a daily one kept 14 days and a weekly one kept four weeks, both at 06:00, an SMB-only
login `wb-<name>` with the uid given, its directory owned by that login alone (0700), and a plain share `wb-<name>`
that refuses SMB from the Proxmox host's address. It turns SMB on with transport encryption required, as it does for a
Mac (`timemachine.md`), and takes the API key's own user out of SMB first: `roles/truenas/README.md` says why each. The
role refuses to start SMB while an SMB login it does not list exists (below). The backup job itself is made on the PC,
by hand: the free edition imports no job.

Veeam encrypts the backup itself, with a password that never leaves the PC and your password manager, so whoever can
read the NAS cannot read the backup. The SMB login protects the backup's existence, not its contents. The PC holds that
login's password, so malware with administrator rights on the PC can delete the backup files on the share; it cannot
delete the NAS's snapshots, which are what bring the backup back then (Restoring, below).

Not from the tailnet or a tunnel: SMB answers on the LAN alone. Away from home a PC cannot reach its share, so its
runs fail until it is back on the LAN.

## Before the first run

1. **The PC in `local.yml`**, with its name (lower-case letters, digits and hyphens, up to 16), its dataset's quota
   in GiB and its login's uid (3000 or more, a number of its own and never a Mac's, which a rebuilt NAS gives it
   again):

   ```yaml
   windows_backups:
     - {name: desktop, quota_gib: 1024, uid: 3201}
   ```

   `just init` asks for it with a NAS. The quota counts the backup files and the snapshots, and reserves nothing. Each
   day Veeam writes an increment, folds its oldest one into the full backup and deletes it, and the snapshots keep the
   blocks that frees, about twice the day's change, for as long as they live: the backup takes about the full backup,
   plus eight days' change for Veeam's own seven days, plus twice a day's change for each of the 28 days the snapshots
   reach back. At 10 GiB of change a day that is the full backup and some 640 GiB. Start with 1024 GiB, and look again
   after the first month (Checking it, below).
2. **Its SMB password in the vault**, 20 characters or more, long and random (`openssl rand -base64 30 | pbcopy`, which
   prints nothing, or your password manager's generator), and in your password manager: `just vault`, then

   ```yaml
   vault_windowsbackup_passwords:
     desktop: <password>
   ```

   The run refuses a PC without one, and a password for a name `windows_backups` does not list.
3. **If TrueNAS requires two-factor authentication** for its logins, the API key's user needs it set up first, as
   `timemachine.md` says (Before the first run, step 3).

## The run

```bash
just check truenas      # what it would make, change and start
just deploy truenas
just deploy truenas     # changes nothing
```

The dry run shows the `persistent/windowsbackup` dataset and the PC's, its two snapshot tasks, the login, its
directory's owner and the share; with no Mac backing up already, also what the SMB stage turns on: the announcements
(mDNS on, NetBIOS and WS-Discovery off), the SMB settings, the API key's user out of SMB, and the SMB service enabled
and started.

## On the PC

1. **Windows up to date**, and Smart App Control's state checked (Windows Security, App & browser control): while it is
   on, Windows 11 blocks Veeam Agent's installer (Veeam's 13.2 release notes). Turning it off is your decision: it gives
   up Windows' own check of apps it does not know, and before Windows 11 25H2's April 2026 update it cannot be turned
   back on without resetting Windows. Whether Veeam Agent runs with it turned back on is untested.
2. **Veeam Agent**, in a terminal run as administrator:

   ```powershell
   winget install Veeam.VeeamAgent
   ```

   No Veeam account is needed; at its first start, choose the free edition. It must be 13.0.3.1220 or later
   (CVE-2026-32996, Veeam KB3108): the agent's own updater has not always offered the newest release, so compare its
   version with Veeam's list of releases (KB2683). Veeam supports Windows 11 22H2 to 26H2 and Windows 10 22H2.
3. **The job**, the free edition's one:
   - Backup mode **Entire computer**; destination **Shared folder**.
   - The folder `\\<the NAS's address or name>\wb-<name>`, typed: the NAS announces nothing to Windows. The user
     `<the NAS's host name>\wb-<name>`, with the vault's password.
   - Keep the default seven days of restore points (days on which a backup ran, plus one).
   - In the storage step's Advanced settings, **Enable backup file encryption**, with a password of its own and a hint.
     Put the password in your password manager **before the first backup**: without it nothing restores, and turning
     encryption on later makes the next run a new full backup. Veeam reads a BitLocker disk decrypted, so this is what
     protects the PC's data on the NAS.
   - Leave the backup files health check on (by default the last Friday of the month): a damaged block ends that run
     in Error and starts a repair.
   - **Daily at** a time when the PC is usually on and the backup is over **before 06:00**, when the NAS takes its
     snapshots: one taken while Veeam folds an increment into the full backup holds a half-written file. For a missed
     run, **Backup once powered on**. A failed run is retried every 10 minutes for up to 23 hours.
4. **The first backup**, on Ethernet: it copies the whole disk.
5. **The recovery media**, on a USB stick (Veeam Agent's Create Recovery Media), made on Windows updated on or after
   2026-09-08 (build 26100.9445 or 26200.9445): media made between the June and September 2026 updates fail every
   restore (Veeam KB4885). **Boot the PC from it once**, as far as seeing the backups on the share: media of 13.0.3 were
   reported unable to reach an SMB share. Make it again after a major upgrade of the agent or a new network card.

## Checking it

- On the PC: Event Viewer, Applications and Services Logs, **Veeam Agent**, event **190** is each finished run, with
  its result; Veeam Agent's own window shows the last run.
- `just status nas` shows each PC's backup on its `PCs` line: when its newest backup file was written, its use against
  its quota, and what its snapshots hold. That time proves a run wrote a file, never that the run succeeded, which
  event 190 says. A newest file ten days old or more is a thing to do, and so is a PC with no backup file yet or no
  share yet, and a backup at 80% of its quota; an active PC whose share is disabled or whose dataset is missing is a
  problem, and so is a backup at 90% of its quota.
- After the first backup, bring one file back (Restoring, below).
- **After the first month**: what the snapshots hold (`just status nas`, or the dataset's page) against the room
  between the backup files and the quota. If the dataset nears its quota, raise `quota_gib` and `just deploy truenas`,
  or keep the snapshots fewer weeks (`lifetime_value` in `group_vars/nas/windowsbackup.yml`, a change to the repo).
  Fewer restore points in the job frees nothing the snapshots hold until they expire. Veeam stops at a full dataset
  with a failed run, which it reports, and the backup files already there stay sound.
- Microsoft plans to turn NTLM off by default in a later Windows release, and TrueNAS's local SMB logins need it:
  should a Windows update stop the PC logging in to its share, look there first.

## Rotating the SMB password

The role sets a login's password when it makes the login, and after that only when told: it never reads the one
TrueNAS holds, whose hash is as good as the password for SMB.

1. Put the new password in the vault (`just vault`) and in your password manager.
2. `just deploy truenas -e '{"truenas_users_reset": ["wb-<name>"]}'`: that run sends it, and says so as
   `<secret, changed>`.
3. On the PC, give the job the new password: edit the job, and in its shared folder step change the credentials. The
   next run fails until it has it.

## A new, lost or stolen PC

A PC that replaces another under the same name gets its own job, as above, to the same share. The old PC's backup
files stay there, and count against the quota, until you delete them through the share. Its SMB password is the old
PC's, so rotate it first (above) whenever the old PC may still hold it.

A lost or stolen PC holds the SMB password, so that password must never take effect again. Retire it (below) and
replace its password in the vault at once, or, to go on backing up from a replacement under the same name, put a new
password in the vault and reset the login (rotating, above). Never lock the login in TrueNAS's web UI instead: an active
PC's login is wanted unlocked, so the next `just deploy truenas` would unlock it. Un-retiring a PC turns its password
back on and sends the vault's: put a new one there first, whenever the old one may be known.

## Restoring

- **A file or a folder**: Veeam Agent's own file-level restore, on the PC, from the backups on the share.
- **The whole PC**: boot the recovery media, choose a bare-metal recovery from a network storage, the share
  `\\<the NAS>\wb-<name>` as `<the NAS's host name>\wb-<name>` with the vault's password, then the backup's own
  encryption password.
- **From an older snapshot**, when the files on the share were deleted or encrypted. What the role never does, deleting,
  rolling back and a snapshot's check clone with its temporary share, is the owner's alone, made in TrueNAS's web UI
  only where a runbook says how; never an agent's. Pick a snapshot taken before the damage (Datasets, the PC's dataset,
  Snapshots), clone it (Clone to New Dataset) to `<persistent>/windowsbackup/<name>_check` (an underscore, which no PC's
  name can hold), add an SMB share of that path, `wb-<name>_check`, with the default purpose and the Proxmox host's
  address in its Hosts Deny, and restore from `\\<the NAS>\wb-<name>_check` as `wb-<name>`, the file-level restore or
  the recovery media as above. Delete the share, then the clone, afterwards. Windows' Previous Versions tab may show
  none of the snapshots on this release of TrueNAS: do not rely on it.

## Retiring a PC

1. Add `retired: true` to its entry in `local.yml` (`{name: desktop, quota_gib: 1024, uid: 3201, retired: true}`) and
   `just deploy truenas`. Its login is taken out of SMB, locked and its password disabled (TrueNAS keeps the hash,
   unused), its share and both snapshot tasks are disabled, and its dataset and snapshots stay as they are. With no Mac
   or PC left backing up, the SMB stage stops SMB. Its password can then leave the vault, and must when the PC was lost
   or stolen: un-retiring it turns its password back on and sends the vault's. Remove the job from Veeam Agent on the
   PC, if it is still yours.
2. **Keep the entry, retired, for as long as its dataset is on the NAS.** The run counts the PCs `local.yml` lists,
   and nothing else: their parent dataset's quota is the sum of theirs, and the check of the section refuses a uid two
   PCs share. With the entry gone and its backup kept, the parent's quota falls below what the datasets under it hold,
   which TrueNAS refuses, or leaves the other PCs less room than their quotas say; and `just init` may offer a new PC
   the uid the old login still holds, which the NAS refuses halfway through a run.
3. **Deleting the backup itself** is by hand, the owner's alone, as for a Mac (`timemachine.md`, Retiring a Mac).
   Remove the entry from `local.yml` first, or the next run makes them again; then, before the next
   `just deploy truenas`, remove in TrueNAS's web UI the share (Shares, SMB), both snapshot tasks (Data Protection), the
   login (Credentials, Users) and the dataset with its snapshots (Datasets), in that order.

## When the deploy refuses an SMB login

`timemachine.md`'s section of that name covers the Macs' and the PCs' logins alike: a `wb-<name>` login is a PC whose
entry left `local.yml` while it still backed up, which `retired: true` closes.
