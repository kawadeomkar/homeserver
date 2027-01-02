# contracts

Compares what the real machines answer with what the tests' fakes answer: what `just contracts` runs. With only its
defaults it does nothing.

Every idempotence test runs a role against a fake, so a fake that no longer answers as its machine does lets a broken
role pass. The role makes a **fixed list of reads** of each machine, each one a role's code makes too, makes the same
reads of the machine's fake, and compares the two answers' **shapes**: key paths, types, and a few named enumerations.
It is run by the owner (`scripts/runbooks/contracts.md` says when); no test and no CI job reaches a machine.

## What it reads

`module_utils/contract_reads.py` is the whole list, each read with the roles whose code depends on it:

| System | Reached | Reads | Its fake |
|---|---|---|---|
| `nas` | its JSON-RPC API, as `roles/truenas` reaches it | query, config and status methods | `fake_truenas.py` |
| `proxmox` | root SSH, then `pvesh get` and `qm guest cmd` | the storages, jobs, tasks, node and VMs, and the kinds of second factor each user has; three guest agent reads | `fake_pve.py` |
| `router` | its API, as `roles/opnsense` reaches it | GETs | `fake_opnsense.py` |
| `tailnet` | Tailscale's API, from this machine | the policy and the settings, with a `policy_file:read` token | `fake_tailscale_api.py` |
| `cluster` | `talosctl` on each node | `get` of three resources that hold no key | `fake_talos.py` |

- **Read-only by construction.** `contract_read` takes a system and how to reach it, never a read, so nothing can ask it
  to write; `tests/policy/test_contracts.py` holds each entry of the list to a form that only reads. Asking Tailscale
  for a token is the one POST: the token can read the policy and nothing else.
- The NAS's and the router's own clients are used, so a key goes only to the server whose certificate is pinned. A node
  is asked with this cluster's talosconfig, whose CA another cluster's node would not pass. `ansible.cfg`'s
  `module_utils` names the two roles' directories, since Ansible finds a role's module_utils only in a play that runs it.
- Proxmox is read with `pvesh get`, not over HTTPS with the API token: it is the same API, it is how the roles that
  build read it, and `just status`'s token stays `just status`'s.
- A read made for several VMs, storages or nodes is one answer, merged, so a field missing on only some of them (a
  control plane that leaves out what the worker answers) is no difference: what one answers covers the others.
  An answer the fakes cannot give is left out:
  the files on the backup shares (`filesystem.listdir`), the snapshots' names, ISC's DHCP, and `kubectl`'s objects,
  whose schemas `just lint manifests` checks.

## What is a difference

The fake's paths are the ones looked for: a role's tests fail on a field its fake leaves out, so what a fake lacks no
role reads. For each path of the fake's answer:

- the machine answered the mapping around it **without it**: `missing`;
- the machine answered **a type the fake never does** there: both sides' types, `null` among them;
- the machine answered **a value outside a named enumeration**: the value, when it is a plain word as states are.

Nothing is said where nothing can be told: below an empty list or mapping on the machine, a type the fake only ever
answers as null or empty, a path the read's entry calls `optional`, which the machine may leave out (a VM's pending
change), and null at a path it calls `nullable` (a network change's check-in when none waits), and only null: an
optional path answered null is still a difference, since a role may test for the key. A read whose two answers share
no path at all (an empty list on either side, or no answer to merge, as the guest agents' with no VM running) is
reported as having **nothing to compare**, which side, and is counted neither the same nor a difference; it does not
fail the run. So the fakes are seeded with one of everything (`tests/integration/contract_fakes.py`, from
`test_status.py`'s seeds), and the fakes against themselves must compare something in every read. A machine that
answers more than its fake is no difference, and its extra keys are not named.

## What leaves the machine

This repository is public, and private hardware has reached tracked files before. So:

- the shapes are made and compared inside the module, and only the differences come back: paths **the fake's answer has
  too**, and types. No value is returned (but an enumeration's word), and no key of the machine's own;
- a key that is data (an interface, a disk, a serial, a pool, a dataset, a VM's id, an address, a MAC, a tailnet name)
  becomes `<key>` (`module_utils/contract_shape.py`): by its form, or because the read declares its mapping, or because
  the mapping is one of OPNsense's choices. `tests/policy/test_contracts.py` proves it on an answer full of them;
- a machine's error text is never quoted, since it may hold anything: a read without an answer says why in this role's
  own words, and an unforeseen error by its type's name;
- the report goes through `just status --mask`'s masking of addresses all the same, and nothing is written in the
  repository but the run's log in the git-ignored `logs/`, which holds what the screen does.

## Where it runs

`contracts.yml`: a play on this machine starts the fakes and keeps their shapes, a play over the machines and one for
Tailscale's API compare, and the `report` entry point prints every difference, records them for NEXT STEPS and fails the
run when there is one, or when a read had no answer. `group_vars/<group>/contracts.yml` says how each machine is
reached, from the settings the other roles use; `local.yml` needs nothing new. A machine this setup lacks is left out,
but a run that reads no machine at all fails: the systems named are ones this setup lacks, or their addresses are
missing.

## Tests

`tests/unit/test_contract_shape.py` covers the shapes and the comparison, `tests/policy/test_contracts.py` the list and
the collapsing, and `tests/integration/test_contracts.py` runs the real playbook with a second set of fakes as the
machines: the same fakes show nothing and compare something in every read, one field renamed, one type changed and one
key removed show exactly those three paths, an empty answer is said as nothing to compare, and a run that reads no
machine fails.

## What the first run found

The owner's first run, on 2026-12-31, against TrueNAS 25.10.7, Proxmox VE 9 and the router, found 23 differences, none
a role's bug: each role either read none of those fields or already read what the machine answered. The fakes were
wrong, and were made to answer as the machines do: a dataset property's `parsed` typed (booleans, numbers, and a size
unset as null, its `value` too), a RAIDZ's or mirror's path null, an alert service whose attributes are not all text
beside the one the role makes, the Macs' shares refusing the Proxmox host, the host's day history without memory
fields, a VM's memory as text, an LVM-thin volume's ctime as text, and no boot id in the router's system time. A VM's
pending change became `optional`, and the check-in's seconds `nullable`. The cluster's reads wait for its VMs to run.
