# tailscale_policy

Renders the tailnet's whole policy file, the entries the Proxmox host's remote access needs and then the user's own, and
with an OAuth client of the tailnet's writes it there through Tailscale's API. Runs on the controller and reaches no
machine of this setup. It always writes `policy.hujson` to the setup's own `tailscale_policy_dir`; without the client
that file is what the owner pastes into Tailscale's admin console (Access controls), and with it the role reads the live
policy, refuses one saved anywhere else since it last wrote it, has Tailscale check the new one, backs the old one up,
writes, reads it back and turns on the console's lock. With only its defaults it refuses to run, since it needs the
host's tag, its address and the owner's login.

A new tailnet lets every device reach every other on every port, subnet routes included, so the policy has to be in
the tailnet before the host's first run. Until this role, it was assembled by hand from four variants in
`scripts/runbooks/tailscale.md`; now each setup's policy is rendered from the settings `local.yml` already has.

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
  Names are compared case folded, not lowered, since Go folds a long s (U+017F) to an s: `tagOwners` spelt with one is
  refused too.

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

`<tailscale_policy_dir>/policy.hujson`, HuJSON: a header saying who writes it and how to change it, then the marker,
each comment on a line of its own, each entry on one line, trailing commas. The directory is made 0700 and the file
0600, outside any repository: the role refuses a directory inside it, since the file holds the LAN's addresses and the
owner's login. It is never printed: the task that writes it has no diff and `no_log`, in check mode too, where it is
written all the same, since it changes no machine. Without the client, every run says where it is and whether it
changed, in its report and in NEXT STEPS (subject `tailscale`, matter `policy`): the role cannot tell whether the
console holds it already.

**Each setup's own directory.** `tailscale_policy_dir` is by default `~/.tailscale/homeserver/<hash>`, `<hash>` the
first 12 hex digits of the SHA-256 of `tailscale_policy_proxmox_address`, so two setups on one machine never overwrite
each other's policy, and a restore never finds another setup's backup. The hash keeps the address out of every path the
role and `just status` print; it is no secret, since an address on a LAN is found from it in moments. The directory's
`setup` file, 0600, names its setup by that address, as the marker does: written by the first run there, never
rewritten, never printed. A run whose `tailscale_policy_proxmox_address` is another is refused by the role's first task,
before it renders, backs up or restores anything, in a message that names no address: that is what two setups given the
same `tailscale_policy_dir` in `local.yml` meet. The `setup` files say which directory is which. The hash is how the
role names a setup wherever it names one: a refusal of a policy another setup wrote (step 4 of the write) and
`just status` give both setups' hashes, never their addresses, though a `tailscale_policy_dir` set in `local.yml` is
elsewhere and carries no such name.

**The marker** is the header's last line, `// homeserver marker: setup=<address> sha256=<hash>`: the setup that wrote
the policy, named by its Proxmox host's LAN address (`tailscale_policy_proxmox_address`, which every setup has, where a
named setup's name is empty in a checkout with its own files), and the SHA-256 of what it wrote, as parsed JSON with
sorted keys and no spaces. Tailscale keeps a policy's comments as they were saved, and the console reformats nothing
it was not asked to, so the marker survives a save that changes nothing, and a save that changes anything no longer
matches it.

## The write

With `tailscale_policy_client_id` and `tailscale_policy_client_secret` (an OAuth client with the scope `policy_file`,
which the console gives its two companions), `tasks/api.yml` runs after the file is written:

1. **A token**: one form-encoded `POST /api/v2/oauth/token`, asking for `policy_file`, or `policy_file:read` in check
   mode.
2. **The live policy, read** as HuJSON (its text and `ETag`) and as JSON, with `check_mode: false`; a policy served
   without an `ETag` is refused, since the write is conditional on it.
3. **What to do**, by parsed content, never text (`filter_plugins/tailscale_policy.py`'s `tailscale_policy_plan`): the
   same as the render, nothing (the second run's idempotence); else a write, shown by section and entry (`- ` out,
   `+ ` in), never the policy whole.
4. **A refusal** of a live policy with no marker (written by hand, the first run on a tailnet), another setup's marker
   (each setup named by the hash its default directory is named by), or a marker whose hash it no longer has (saved in
   the console, or by another tool, since). The run stops, having shown what the write would change, and says to move
   what is meant to stay into `tailscale_policy_extra` until `just check tailnet` shows only what is meant to change,
   then to run `just deploy tailnet -e tailscale_policy_overwrite=true` once. A policy another setup wrote is refused
   before any entry of it is shown, since its entries carry that setup's addresses and its owner's login: the refusal
   says to see them in the admin console instead.
5. **Tailscale's check**: `POST /acl/validate` with the new policy, which always answers 200: `{}` or nothing is good,
   anything else Tailscale's message (a failing test with its user and error), and the run stops.
6. **A backup** of the live policy's HuJSON text, before the write, to `<tailscale_policy_dir>/backups/<UTC
   time>.hujson.pending`, 0600 in a 0700 directory. Its `ETag` is the SHA-256 of that very text, so it is not kept
   apart. The role never deletes a backup.
7. **The write**, as HuJSON, with `If-Match` the `ETag` read: a 412 (changed since the read) stops the run, never
   retried; a refusal stops it with Tailscale's message, and the tailnet keeps the policy it had.
8. **The policy, read back**, and compared with what was written. A write Tailscale answered 200 happened, so its
   backup is then the write's, renamed `<UTC time>.hujson`, which `latest` and `just status` read, even when the
   policy fails to read back: the run then stops, saying the write was accepted, and names the backup. A write that
   failed leaves its backup `.pending`, kept as every backup is: a 412 or a refusal wrote nothing, but a write whose
   answer was lost may have happened, and one whose policy reads back different from what was written is not the
   policy rendered, and the backup is then the one copy of the policy it replaced, which a restore takes by its file
   name.

**`-e tailscale_policy_restore=<file>`** (a backup's file name, or `latest`, the newest backup of a write that happened)
writes a backup back, marker and all, through the same steps bar the refusal, the policy it replaces backed up first
too. Both look in this setup's own directory alone, so a restore never takes another setup's backup. A file name is
looked up among the backups by name, however `tailscale_policy_dir` is spelt, and a backup that does not parse (cut
short, say), or parses to anything but an object, as a policy is, is refused with what is wrong, and nothing written.
What the next run does follows from the backup's marker, and the report says which: a policy this setup wrote is its own
again, so the next run writes this setup's policy again, unless `local.yml` has changed to match the backup; any other
(the hand-written policy the first write replaced, say) is refused as a policy saved elsewhere, until
`-e tailscale_policy_overwrite=true`.

**Check mode** runs steps 1 to 5 (the check saves nothing) with a read-only token and says what the write would
change; nothing is backed up or written, and NEXT STEPS records the write to make: `just deploy tailnet`, with the dry
run's switch, `-e tailscale_policy_overwrite=true` or `-e tailscale_policy_restore=<file>`, the latter naming the very
backup the dry run found, which `latest` may no longer be when it runs.

**The console's lock** (`tailscale_policy_lock`), once the policy is written: `GET /settings`, and when what the
`PATCH` sets differs, `aclsExternallyManagedOn` off or, when there is a `tailscale_policy_lock_link`, the link another,
`PATCH` them on. Without a link (a `flux_sync_url` over SSH) the link the lock carries is left as it is, so a second run
changes nothing. An admin who opens Access controls then sees that the file is managed elsewhere, and where. It is
advisory: the refusal in step 4 is the guard. A lock Tailscale refuses is reported and recorded in NEXT STEPS (matter
`policy_lock`), never a failure.

Every task that holds the secret, a token or the policy is `no_log`, since `uri` does not mask headers, and fails
nothing by itself: the task after it checks the answer and prints only what Tailscale said
(`tailscale_policy_api_error`): a wrong client (401), a scope missing (403, or 404 as Tailscale answers a token without
`policy_file`), a rate limit (429) and no answer each get a sentence of their own.

What it never does: write any section alone; retry a 412; replace a policy saved elsewhere without the switch; delete a
backup; make, rotate or revoke a credential; mint an auth key; approve a route; delete a device; print the policy whole,
the secret or a token; write inside the repository.

## Read by just status

The `status` entry point (`tasks/status.yml`), which `status.yml` imports on the Proxmox host's play, delegated to this
machine, records in `tailscale_policy_status_state` what `just status` says on the Tailscale section's `Policy` line
(`roles/status/README.md`): with the client, a `policy_file:read` token, the live policy as HuJSON and the settings,
three calls, then `tailscale_policy_status`, which says whether the tailnet holds the render, how many changes the next
run writes, or why it refuses, when this setup last wrote it (the newest backup's name, a failed write's `.pending` left
out, and none from a directory whose `setup` file names another setup), and whether the lock is on; without the client,
that the policy is rendered only, and where, unless that directory's `setup` file names another setup: its policy is
that setup's, never this one's to paste, so the state is the role's refusal of the directory. It never fails and keeps
neither the policy, its logins nor the token.

## Variables

| Variable | Default | Meaning |
|---|---|---|
| `tailscale_policy_tag` | `""` | The tag the host joins with, `tag:<name>` |
| `tailscale_policy_routes` | `[]` | The LAN's prefixes the host advertises, IPv4 in CIDR form, as `roles/proxmox_tailscale` takes them |
| `tailscale_policy_routes_wider` | `0` | How many bits wider than given the host advertises each |
| `tailscale_policy_nas` | `[]` | The NAS's IPv4 addresses |
| `tailscale_policy_proxmox_address` | `""` | The host's LAN address, which the marker names the setup by; with routes, the tests reach its UI there |
| `tailscale_policy_macs` | `[]` | Macs that back up over the tailnet, each `{name, address}`; need routes and a NAS |
| `tailscale_policy_login` | `""` | The owner's login, as the console's Users page shows it (`you@example.com`, `you@github`) |
| `tailscale_policy_extra` | `{}` | The user's own entries, above |
| `tailscale_policy_dir` | `~/.tailscale/homeserver/<hash>` | This setup's directory, outside any repository: `policy.hujson`, the backups under `backups/` and the `setup` file naming the setup; `<hash>` from the host's address |
| `tailscale_policy_client_id` | `""` | The OAuth client's id, scope `policy_file`; empty, the role only renders |
| `tailscale_policy_client_secret` | `""` | Its secret (`no_log`); the two go together |
| `tailscale_policy_overwrite` | `false` | For one run, with `-e`: replace a live policy the role would refuse |
| `tailscale_policy_restore` | `""` | For one run, with `-e`: write a backup back, `latest` or its file name; needs the client |
| `tailscale_policy_api` | `https://api.tailscale.com/api/v2` | Tailscale's API, over HTTPS |
| `tailscale_policy_api_ca` | `""` | A CA file for the API's certificate (the tests' fake); empty, the system's |
| `tailscale_policy_lock` | `false` | Turn on the console's lock once the policy is written |
| `tailscale_policy_lock_link` | `""` | The page the lock's notice links to |
| `tailscale_policy_write_command` | `""` | The command NEXT STEPS names for a write a dry run found, with the dry run's switch; none when empty |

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
- The client is the vault's `vault_tailscale_policy_client_id` and `vault_tailscale_policy_client_secret`, `""` until
  the owner makes one (`scripts/runbooks/tailscale.md`, section 1); `tailscale_policy_present`, a switch worked out
  from Tailscale on and both keys, says whether the run writes. The lock is on (`tailscale_policy_lock: true`), its
  link the runbook in the repository Flux syncs (`flux_sync_url`, `.git` dropped, `blob/main`), none without one; the
  write's command is `status_commands.tailnet_policy`.
- `tailscale_policy_extra` and `tailscale_policy_dir` are set in `local.yml` by these names, when at all: no tracked
  file sets them, so they are in neither `local.yml.example` nor `just init`'s questions.
- `tailnet.yml` asserts `switches_error` first; then `nas_section_error`, since a misspelt NAS address would read as
  no NAS and the policy would grant every port on the whole LAN, the NAS's NFS included; then
  `tailscale_settings_error`, which refuses `tailscale_enabled` as anything but true or false (a string counts as true,
  even "false"), Tailscale on without `tailscale_login`, a login that is no login, one half of the vault's client
  without the other, and `tailscale_login` or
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

What the write is built on, seen the same day with an OAuth client on the Personal plan:

- The token is a Bearer, valid an hour; a client made with `policy_file` alone mints `devices:core:read
  devices:posture_attributes policy_file`, the console adding the two companions. Asked for `policy_file:read`, its
  token's scope is that alone, and it reads the policy, validates and reads the lock's setting.
- `GET /acl` answers the HuJSON text as saved with `Accept: application/hujson`, and JSON otherwise, exactly the HuJSON
  parsed (no field added or normalised, the same order); both carry the same `ETag`, quoted, the SHA-256 of the HuJSON
  text. A token without `policy_file` (narrowed to `feature_settings:read`) gets 404 `{"message": "not found"}`.
- `/acl/validate` always answers 200: `{}` for a good policy, HuJSON comments and trailing commas included; `{"message":
  "test(s) failed", "data": [{"user": …, "errors": […]}]}` for a failing test; `{"message": …}` alone for an invalid
  policy or one that does not parse.
- The lock's fields, `aclsExternallyManagedOn` and `aclsExternalLink`, belong to `policy_file`, not
  `feature_settings`: a `policy_file:read` token sees them and no other setting, and the link is absent while unset.

Unproven until the owner's first write: the `PATCH` of the lock, whether the console keeps the comments byte for byte,
and the `ETag` after a write.

## Tests

`tests/unit/test_tailscale_policy_filters.py` renders each of the runbook's variants (routes and a NAS, routes without
one, a Mac over the tailnet, the host alone) and compares it with the runbook's policy, the text parsed back to the same
data; checks the approver against `roles/proxmox_tailscale`'s `proxmox_tailscale_wider` and the routes refused against
its `proxmox_tailscale_malformed_routes`, the NAS named once, a comment above every entry, the extras merged by each
rule and marked where they begin, a section spelt in another case refused, a long s included, and every refusal's
message: a policy saved elsewhere, by hand, in the console or by another setup, and each backup that is no policy, cut
short or JSON that is no object (a list, null, a string, a number). For `just status`, it names another setup's policy
by its hash, never its address, and gives the time of the last write from the newest backup of a write that happened, a
failed write's `.pending` passed over. `tests/integration/test_tailnet_policy.py` runs `tailnet.yml`'s play
(`tests/integration/tailnet.yml`, which `tests/policy/test_roles.py` holds to the real play) with a scratch `HOME`:
check mode writes the file, 0600 in a 0700 directory, a second run leaves it unchanged, the policy never reaches the
output, NEXT STEPS says where it is, two setups on one machine render into directories of their own whose paths name no
address, and a directory inside the repository, one another setup's `setup` file names and a route the host's play
refuses are refused before anything is written. With the client, against `tests/integration/fake_tailscale_api.py` (an
HTTPS server on loopback with a CA of the test's own, written from the answers above): a hand-written policy refused,
then taken over with the switch, backed up and locked, a second run that only reads, and a run with no link to give that
leaves the lock alone; a dry run with a read-only token that writes nothing, its NEXT STEPS naming its switch, or the
backup it found; another setup's marker, refused before any entry of it is shown and named by its hash, so the run
prints neither setup's address; a policy whose tests fail, a 412, a wrong client and a rate limit, each with its message
and nothing written; a lock Tailscale refuses, reported and not a failure; a failed write's backup left `.pending` and
passed over by `latest`, while a write Tailscale accepted whose read-back failed counts as made; and a backup written
back, by its name however the directory is spelt, and one cut short refused with the role's own message. The secret, a
refused one too, and the tokens never reach the output. `tests/integration/test_status.py` reads the policy through
`just status`'s play against the same fake, refused, taken over and matching, with three reads each and nothing written,
never offers another setup's policy to paste, and says nothing of when this setup wrote from a directory another setup's
file names. `tests/policy/test_roles.py` checks `tailscale_settings_error`'s refusals, the shared values both roles
read, and that `proxmox.yml` stops at this play's refusal of such a route, before the host's play starts.

## Reference

[REFERENCE.md](REFERENCE.md) is docsible's page for this role, written by `just fix docs` from the role itself:
its argument specs, defaults and vars, and each tasks file as a table and a flow graph. Never edit it by hand.
