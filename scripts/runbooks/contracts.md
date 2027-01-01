# Checking the tests' fakes against the machines

The tests run every role against fakes of the machines. `just contracts` asks each real machine the same fixed questions
as its fake and says where the shape of an answer differs: a field gone, or of another type. It changes nothing, and
prints no value and no name of your machines' own (`roles/contracts/README.md`).

Run it from `main`, with the vault and `local.yml` that `just status` uses; it needs no setting of its own:

- **after every upgrade of a machine**: TrueNAS, Proxmox, OPNsense, Talos;
- **before a change that leans on a fake's answers**, such as a role reading something new;
- each quarter, for Tailscale's API, which has no version to watch.

```bash
just contracts                 # every machine this setup has
just contracts nas proxmox     # some: nas proxmox router tailnet cluster
```

It ends with 0 when every answer has its fake's shape, and with another code when one differs, was not read, or when
no machine was read at all (the ones named are not in this setup, or `local.yml` lacks their addresses). A read with
**nothing to compare** passes but proved nothing: the machine answered an empty list (no container on the host, no VM
running for the guest agents), so run it again once there is something for it to answer.

## What to do with a difference

Each line names the read, the roles that make it, the path, and what each side answers:

- **missing on the machine**: the field was renamed or removed. Look for it in the roles named: code that reads it is
  broken on the real machine now, whatever its tests say. Correct the fake first, so that a test fails, then the role.
- **another type**, `null` among them: the same, the fake first. A role that never expected null is the usual find.
- **a new value of an enumeration**: decide what the role does with it, then add it to the read's `enums`.
- **the field is one the machine may leave out**, and the roles allow for it: add its path to the read's `optional`
  in `roles/contracts/module_utils/contract_reads.py`.

## When a read has no answer

`just status` says more about a machine that does not answer. A read alone that is refused usually lacks a privilege:
the router's key needs the pages `scripts/runbooks/opnsense.md` lists. `no VM's guest agent answered` means every agent
was down, as while the VMs start: run it again.
