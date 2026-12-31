# tailscale_policy

Renders the tailnet's whole policy file: the entries the Proxmox host's remote access needs, then the user's own. Runs
on the controller, reads nothing from any machine and changes none: it writes `policy.hujson` to
`tailscale_policy_dir`, for the owner to paste into Tailscale's admin console (Access controls). With only its defaults
it refuses to run, since it needs the host's tag and the owner's login.

A new tailnet lets every device reach every other on every port, subnet routes included, so the policy has to be in
the tailnet before the host's first run. Until this role, it was assembled by hand from four variants in
`scripts/runbooks/tailscale.md`; now each setup's policy is rendered from the settings `local.yml` already has, and
the runbook's section 1 says to paste it.

## The policy

The policy is the whole file, never a part of it: Tailscale's API reads and writes it whole, and the console has no
section of its own for a project's entries. It is the project's entries (the base), then the user's own
(`tailscale_policy_extra`), merged by the rules below.

**The base**, each entry under a comment saying what it is for:

| Section | Entry | When |
|---|---|---|
| `tagOwners` | the host's tag, owned by `autogroup:admin` | always |
| `autoApprovers.routes` | each route as the host advertises it, `tailscale_policy_routes_wider` bits wider than the LAN's, approved for the tag | routes |
| `hosts` | `mac-<name>`: each Mac's tailnet address | Macs that back up over the tailnet |
| `ipsets` | `ipset:lan-but-nas`: each route added, each NAS address removed | routes and a NAS |
| `grants` | members to the LAN but the NAS, every port (the routes themselves without a NAS) | routes |
| `grants` | members to the NAS, `tcp:443` | routes and a NAS |
| `grants` | each Mac's tailnet address to the NAS, `tcp:445` | Macs that back up over the tailnet |
| `grants` | members to the tag, every port | always |
| `grants` | members to `autogroup:self`, every port | always |
| `ssh` | Tailscale's own rule for a new tailnet: members `check` to `autogroup:self`, users `autogroup:nonroot` and `root` | always |
| `tests` | the owner's login accepts the NAS's 443 and the Proxmox UI at the host's LAN address (with routes), and the host's 22 and 8006 at its tag; denies the NAS's 2049, 111, 22 and 445 (with a NAS) | always |
| `tests` | each Mac accepts the NAS's 445 and is denied its 2049 | Macs that back up over the tailnet |

Without routes the host is a tailnet device of its own: the NAS and the LAN are not the tailnet's, so the base names
neither. No grant has the tag as its source, so the host cannot start a connection to any of the owner's devices.
Tailscale runs the `tests` on every save and refuses a policy that fails them, whoever saves it:

- **The owner keeps remote access.** The tests accept the owner's login to the host's SSH and UI at its tag, so no
  save, the console's included, can cut the host off. The console is never behind the tailnet, so a bad policy can
  always be put right there.
- **The NAS stays closed.** The NAS's NFS shares trust the Proxmox host's address, which the subnet router gives every
  tailnet client, so the grants keep tailnet clients to its web UI, and the tests deny the owner its NFS, port mapper,
  SSH and SMB: a save whose own entries open them is refused. The host's guard (`roles/proxmox_tailscale`) drops the
  same, whatever the policy says.
- **The SSH rule is Tailscale's own.** A new tailnet has it, and the first paste would otherwise remove it. The host
  itself runs no Tailscale SSH.

The approver names exactly what `roles/proxmox_tailscale` advertises (its `proxmox_tailscale_wider`, from the same
`tailscale_routes_wider` in `group_vars/all/tailscale.yml`; a unit test compares the two), since an approver of
another prefix leaves the route pending. A NAS address given twice (a fresh install's address is often the static one)
is named once: twice, Tailscale refuses the ipset.

## Your own entries

`tailscale_policy_extra`, in `local.yml`, holds the user's own entries: a mapping with the policy's own section names,
in YAML. Merged into the base by these rules:

- **A mapping section** (`tagOwners`, `groups`, `hosts`, `ipsets`, `postures`, `autoApprovers.routes`): the extras'
  keys are added after the base's. A key the base sets too is refused, naming it, unless the two values are equal: an
  extra never quietly replaces the project's entry.
- **A list section** (`grants`, `ssh`, `tests`, `nodeAttrs`, `acls`, `autoApprovers.exitNode`): the extras' entries
  come after the base's.
- **Any other key** (a setting such as `randomizeClientPort`, or a section Tailscale adds later) passes through as
  given, unless the base sets it too, which is refused as above.
- **A section of the wrong kind** (a list where the policy has a mapping) is refused, naming it.
- **A section spelt in another case** (`TagOwners`, `Tests`, `autoApprovers.Routes`) is refused, and so are two
  spellings of one key (`nodeAttrs` and `NodeAttrs`): Tailscale may match the policy's keys without regard to case, as
  Go's `encoding/json` does, and would then read `TagOwners` as `tagOwners`, replacing the project's entries there.

A section the base lacks in this setup comes after the base's sections, in the order given, and each place the extras
begin carries a comment saying where they come from. Grants only add access, so an extra cannot narrow what the base
allows; it can widen it, which the base's tests and the host's guard still bound.

For example, a tag for another project's VMs, reached over SSH by the owner's devices:

```yaml
# group_vars/all/local.yml
tailscale_policy_extra:
  tagOwners:
    tag:vms: [autogroup:admin]
  grants:
    - {src: [autogroup:member], dst: [tag:vms], ip: ["tcp:22"]}
  tests:
    - {src: you@example.com, accept: ["tag:vms:22"]}
```

## The file

`<tailscale_policy_dir>/policy.hujson`, HuJSON: a header saying who writes it and how to change it, each comment on a
line of its own, each entry on one line, trailing commas. The directory is made 0700 and the file 0600, outside any
repository: the role refuses a directory inside it, since the file holds the LAN's addresses and the owner's login. It
is never printed: the task that writes it has no diff and `no_log`, in check mode too, where it is written all the
same, since it changes no machine. Every run says where it is and whether it changed, in its report and in NEXT STEPS
(subject `tailscale`, matter `policy`): the role cannot tell whether the console holds it already.

What it never does: write to the tailnet, read it, or ask for a credential; print the policy; write inside the
repository.

## Variables

| Variable | Default | Meaning |
|---|---|---|
| `tailscale_policy_tag` | `""` | The tag the host joins with, `tag:<name>` |
| `tailscale_policy_routes` | `[]` | The LAN's prefixes the host advertises, IPv4 in CIDR form, as `roles/proxmox_tailscale` takes them |
| `tailscale_policy_routes_wider` | `0` | How many bits wider than given the host advertises each |
| `tailscale_policy_nas` | `[]` | The NAS's IPv4 addresses |
| `tailscale_policy_proxmox_address` | `""` | The host's LAN address, where the tests reach its UI; needed with routes |
| `tailscale_policy_macs` | `[]` | Macs that back up over the tailnet, each `{name, address}`; need routes and a NAS |
| `tailscale_policy_login` | `""` | The owner's login, as the console's Users page shows it (`you@example.com`, `you@github`) |
| `tailscale_policy_extra` | `{}` | The user's own entries, above |
| `tailscale_policy_dir` | `~/.tailscale/homeserver` | Where `policy.hujson` is written, outside any repository |

Each input the role refuses gets a sentence naming the variable (`tasks/main.yml`'s first task, through
`filter_plugins/tailscale_policy.py`'s `tailscale_policy_errors`). The routes are refused exactly as
`roles/proxmox_tailscale` refuses its own: anything but an IPv4 network written as Python's `ipaddress` writes it
back, so a bare address, a netmask, a blank, a leading zero or host bits. This play runs first in `proxmox.yml`, and
a route it took that the host's play refused would have the policy written for it before the host's play stopped.

## This repository's tailnet

`tailnet.yml` runs the role on localhost: `just check tailnet` or `just deploy tailnet`, which do the same, and
`proxmox.yml` imports it as its first play, so `just deploy proxmox` and `just deploy` render the policy before the host
advertises a route: an auto-approver is not retroactive, and a route advertised before it stays pending.

- `group_vars/all/tailscale.yml` works out what this role and `roles/proxmox_tailscale` both read, since this play runs
  on localhost and sees no file of the host's groups: Tailscale on (`tailscale_on`, from `local.yml`'s
  `tailscale_enabled` or its routes), the routes, the wider bits, the host's tag and the NAS's addresses (the static
  and the fresh install's, prefix stripped, each once). It sets this role's inputs from them, from `proxmox_address`,
  `timemachine_tailnet` (`group_vars/all/timemachine.yml`) and `local.yml`'s `tailscale_login`.
- `tailscale_policy_extra` and `tailscale_policy_dir` are set in `local.yml` by these names, when at all: no tracked
  file sets them, so they are in neither `local.yml.example` nor `just init`'s questions.
- `tailnet.yml` asserts `switches_error` first; then `nas_section_error`, since a misspelt NAS address would read as
  no NAS and the policy would grant every port on the whole LAN, the NAS's NFS included; then
  `tailscale_settings_error`, which refuses `tailscale_enabled` as anything but true or false (a string counts as true,
  even "false"), Tailscale on without `tailscale_login`, a login that is no login, and `tailscale_login` or
  `tailscale_policy_extra` with neither `tailscale_enabled` nor routes, which is what a misspelt one looks like
  (`tailscale_enabled: false` keeps them, off on purpose); then `timemachine_settings_error`, since the policy grants
  a Mac its SMB. Without Tailscale it says so and ends before the role runs. A refusal here stops `proxmox.yml` before
  its host play.

## What was seen on the real tailnet

Read on 2026-12-30 from the home tailnet, reads and `/acl/validate` only, with the base rendered from the home
`local.yml`: Tailscale accepted it (`/acl/validate` answered `{}`), and the live policy, written by hand from the
runbook, passed the base's tests, its `tag:homeserver:22` and `:8006` included. Two things the render does because
of it: `truenas_static_address` is a CIDR in `local.yml`, which Tailscale refuses in an ipset ("has non-address bits
set"), so the prefix is stripped; and the home NAS's fresh-install address is its static one, so the NAS's addresses
are named once. A new tailnet's default policy holds the SSH `check` rule the base keeps (Tailscale's kb/1192 and
kb/1193), and the home tailnet's held exactly that rule.

## Tests

`tests/unit/test_tailscale_policy_filters.py` renders each of the runbook's variants (routes and a NAS, routes without
one, a Mac over the tailnet, the host alone) and compares it with the runbook's policy, the text parsed back to the
same data; checks the approver against `roles/proxmox_tailscale`'s `proxmox_tailscale_wider` and the routes refused
against its `proxmox_tailscale_malformed_routes`, the NAS named once, a comment above every entry, the extras merged by
each rule and marked where they begin, a section spelt in another case refused, and every refusal's message.
`tests/integration/test_tailnet_policy.py` runs `tailnet.yml`'s play (`tests/integration/tailnet.yml`, which
`tests/policy/test_roles.py` holds to the real play) with a scratch `HOME`: check mode writes the file, 0600 in a 0700
directory, a second run leaves it unchanged, the policy never reaches the output, NEXT STEPS says where it is, and a
directory inside the repository and a route the host's play refuses are refused before anything is written.
`tests/policy/test_roles.py` checks `tailscale_settings_error`'s refusals, the shared values both roles read, and that
`proxmox.yml` stops at this play's refusal of such a route, before the host's play starts.

## Reference

[REFERENCE.md](REFERENCE.md) is docsible's page for this role, written by `just fix docs` from the role itself:
its argument specs, defaults and vars, and each tasks file as a table and a flow graph. Never edit it by hand.
