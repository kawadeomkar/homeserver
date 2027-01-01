# A node that stays down

The cluster runs on one physical host, in both setups as a control plane (VM 300) and a worker (VM 301) that runs
every app. Nothing fails over: a node that stays down takes its apps with it until it is back. The two nodes fail
differently, so they have a section each; where the setups differ, the section says so. Run the
`qm` commands on the Proxmox host as root, and `talosctl` and `kubectl` on the workstation with
`TALOSCONFIG=~/.talos/homeserver/talosconfig` and `KUBECONFIG=~/.talos/homeserver/kubeconfig`.

## First, in both setups

1. Look at the VM: `qm status <vmid>`. A hung VM is normally reset by its watchdog within about two minutes, plus
   its boot.
2. If it is stopped, `qm start <vmid>`. If it hangs, `qm reset <vmid>`. Give it five minutes.

## The worker (VM 301) stays down

- **Leave its pods alone.** The `node.kubernetes.io/out-of-service` taint would delete them, but the only other node
  is the control plane, which takes no apps, and the apps on `local` volumes wait for their node anyway.
- **The node answers the Talos API but its system is broken**: wipe its system disk and reinstall it, keeping its
  data:

  ```bash
  talosctl reset -n <worker address> --graceful=false --wipe-mode system-disk --reboot
  just deploy kubernetes -e talos_reinstall=homeserver-worker-1
  ```

  The VM boots the Talos ISO, which stays attached for this, into maintenance mode, and `just deploy kubernetes`
  installs it again, since `talos_reinstall` names it: a bootstrapped cluster's keys go to no node in maintenance
  mode otherwise, so check first on the VM's console in Proxmox that it waits there at its address. The data
  volume, on its own disk, is untouched, and so is the media disk without a NAS. Without `--reboot` the reset powers the VM off, and `just deploy kubernetes`
  starts it. **Never `--wipe-mode all`**: that wipes the user volumes, the apps' data.
  The node keeps its name, which the local volumes are pinned to.
- **The node does not answer at all**: `talosctl reset` needs the Talos API, so wipe the system disk from Proxmox
  instead:
  1. `qm stop 301`
  2. Detach the old system disk: `qm set 301 --delete scsi0`. It becomes `unused0`, and Proxmox drops it from the
     boot order, which is now the ISO alone.
  3. Give it a fresh one with the same size and serial, on the storage it was on (with a NAS `homeserver-ephemeral`,
     in qcow2; without one the installer's storage, `local-lvm`, or `proxmox_local_vm_storage` from `local.yml` on a
     ZFS install; the size is `system_disk_gib` for the worker, 64 by default), and put the boot order back, system
     disk first, or the node would boot the ISO after every install:

     ```bash
     qm set 301 --scsi0 homeserver-ephemeral:64,discard=on,ssd=1,serial=talos-system,format=qcow2 --boot 'order=scsi0;ide2'
     # without a NAS:
     qm set 301 --scsi0 local-lvm:64,discard=on,ssd=1,serial=talos-system --boot 'order=scsi0;ide2'
     ```

     `just deploy kubernetes` corrects the boot order too, but on a running VM only from its next restart: Talos's
     own reboot after installing is not one.
  4. `qm start 301`. The new disk is blank, so it boots the ISO into maintenance mode; `just deploy kubernetes
     -e talos_reinstall=homeserver-worker-1` installs it. The data disk is untouched.
  5. Once the node is back: `qm disk unlink 301 --idlist unused0 --force 1`.

  This path is not yet tried on a real host; try it on a test host first.
- **The VM's disks are lost**: restore it from its backup, `scripts/runbooks/vm-restore.md`.

## The control plane (VM 300) stays down

It holds etcd, the cluster's only member, in both setups. The worker's pods keep running without it, but nothing is
scheduled, Flux stops, and `kubectl` does not answer: use the Proxmox console and `talosctl`.

- **Never `--wipe-mode system-disk` or `all`.** The system disk holds etcd. The next run would then refuse to
  bootstrap again, since a new bootstrap makes a new, empty cluster; forced, Flux would recreate every volume
  claim, and the apps would start on new, empty directories while their data sat orphaned on the worker's data
  volume.
- **To recover, restore VM 300 from last night's backup** (`scripts/runbooks/vm-restore.md`, "One VM, on a host
  that is still running"): it has the system disk alone, so nothing needs parking. Its etcd comes back as of 02:00,
  and so does every Kubernetes object: a claim made since is gone, and Flux re-creates it on a new, empty
  directory while the data written since sits orphaned on the worker's data volume. Compare `kubectl get pvc -A`
  with what the apps hold afterwards. Once the API answers, reboot the worker too (`talosctl reboot -n <worker
  address>`): etcd went back here as it does from a snapshot (below), though only the snapshot's case was tested. Not
  when etcd's database is what broke: every backup taken since holds it too (below).
- **If only etcd is lost**, restore it from a snapshot. The snapshot's age is the point every Kubernetes object
  goes back to: a claim made since is gone, and Flux re-creates it on a new, empty directory while the data
  written since sits orphaned on the worker's data volume. Snapshots come only from `just etcd-snapshot` and from
  the start of every `just talos-upgrade`, so take one before any risky change, or run `just etcd-snapshot` on a
  schedule from the workstation (cron or launchd). Talos recovers etcd only on a node whose etcd waits to be
  bootstrapped (`Preparing`), so wipe etcd's partition alone first:

  ```bash
  ls -t ~/.talos/homeserver/etcd/ | head -1                  # the newest snapshot, and its date
  talosctl reset -n <control plane address> --graceful=false --reboot --system-labels-to-wipe=EPHEMERAL
  talosctl service etcd -n <control plane address>           # wait for STATE Preparing
  talosctl bootstrap -n <control plane address> --recover-from="$HOME/.talos/homeserver/etcd/<that file>"
  kubectl get --raw /readyz                                  # wait for ok
  talosctl reboot -n <worker address>                        # never leave this out
  ```

  **The worker's reboot is part of the recovery.** What ran on it all along still holds the cluster as it was after the
  snapshot, and does not notice that the cluster went back: its nodes read `Ready` while its pods cannot reach the
  Kubernetes API, and Flux, cert-manager and the storage provisioner restart for good. Seen on the lab cluster, where
  `just deploy kubernetes` gave up after 30 minutes without the reboot, and every deployment was available about a
  minute after it. Pods left in `Error` by the reboot are the old ones, already replaced.

  Never any other `--system-labels-to-wipe` or `--wipe-mode`. `--recover-from` alone, on a node whose etcd is
  running or failing, is refused. The lab cluster is recovered this way from a real snapshot each time the Talos lab
  runs (T8); the home host was on 2026-11-30, from a repaired copy of etcd's database (below).

### A corrupt etcd database

etcd restarts every few seconds, the API refuses connections, and each try in
`talosctl -n <control plane address> logs etcd` ends in a bbolt panic, such as `panic: assertion failed: Page
expected to be: 7756, but self identifies as …`. etcd writes nothing from then on, so **every VM backup taken since
holds the same database**, and restoring last night's brings the same panic back. The database's last write is when
it broke; the backup to fall back on is the newest one older than that:

```bash
talosctl -n <control plane address> ls -l /var/lib/etcd/member/snap   # the LASTMOD of db
pvesm list <backup storage> --content backup --vmid 300   # on the Proxmox host; homeserver-backup with a NAS
```

One bad page costs less than that backup or a snapshot. Copy etcd's data off the node, drop the one reference to
the page with bbolt's own surgery tool, and recover etcd from the result. bbolt is built with Go (`brew install go`),
at the version the panic's stack trace names (`go.etcd.io/bbolt@v…`), and lands in `~/go/bin`:

```bash
go install go.etcd.io/bbolt/cmd/bbolt@<version>
mkdir -m 700 etcd-member && cd etcd-member
talosctl -n <control plane address> cp /var/lib/etcd/member .         # snap/db and wal/
bad=<the page the panic names>
bbolt page --all snap/db 2>/dev/null |
  awk -v bad="$bad" '/^Page ID:/ {id = $3; i = -1} /: <pgid=/ {i++} $0 ~ "<pgid=" bad ">" {print id, i}' |
  while read -r parent i; do
    bbolt surgery clear-page-elements snap/db --output "db-without-$parent" \
      --pageId "$parent" --from-index "$i" --to-index "$((i + 1))" >/dev/null 2>&1 &&
      bbolt check "db-without-$parent" 2>/dev/null | grep -qx OK && echo "repaired: db-without-$parent"
  done
```

`bbolt page --all` prints stale copies of old branch pages too, so several pages may name the bad one; only the
live parent's copy passes `bbolt check`. When nothing prints, the damage is wider than one page: fall back on the
backup or a snapshot. What goes is what the dropped page held. `bbolt page snap/db <parent>` lists the parent's
elements, and in etcd's `key` bucket each key starts with a revision in hex, so the gap between the dropped element's
key and the next one's is the number of revisions lost. A revision its object has since superseded costs nothing; an
object whose newest revision was there is gone, and Flux re-creates what Git holds. The repaired copy is no snapshot
and has no hash, so the recovery skips the check:

```bash
talosctl reset -n <control plane address> --graceful=false --reboot --system-labels-to-wipe=EPHEMERAL
talosctl service etcd -n <control plane address>                       # wait for STATE Preparing
talosctl bootstrap -n <control plane address> --recover-from=db-without-<parent> --recover-skip-hash-check
kubectl get --raw /readyz                                              # wait for ok
talosctl reboot -n <worker address>                                    # as after a snapshot, above
just etcd-snapshot
```

The copy holds every Secret: keep it where the snapshots are kept, or delete it. Tried on the home host on
2026-11-30: one leaf of the `key` bucket, two superseded revisions; every claim was still bound afterwards.
