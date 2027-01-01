# tests/

How the suite is laid out and what it proves. Claude Code loads this file when it works on a file under `tests/`;
each role's README says which fakes and test playbooks cover it, and what the fakes were written from.

## The types

`just test` runs four types, each on its own (`just test unit policy`), and a fifth, `lab`, only when named (below):

- **unit** (`tests/unit/`): the modules, filters and scripts in process, with the modules' coverage (`.coveragerc`). A
  report, not a gate, since it sees only the in-process tests and not the modules the idempotence tests run inside
  ansible-playbook.
- **policy** (`tests/policy/`): the repo's own rules, below.
- **gitleaks**: `.gitleaks.toml` against generated fixtures (`tests/policy/test_gitleaks_rules.py`), gitleaks from
  `PATH`. Each rule is proved on what it must match and on what it must not (RFC 5737, loopback, image tags, version
  strings, QEMU's disk names, the certificate-pin placeholder). A leak the checks missed gets a fixture here.
- **idempotence** (`tests/integration/`): each role run repeatedly against local fakes, one pytest worker per CPU. More
  goes to its pytest with `--pytest-args` (`just test idempotence --pytest-args='-m cluster --shard 1/2'`); the
  cluster's roles are marked `cluster`.

## The idempotence harness

`tests/integration` checks every role against stateful fakes (`fake_truenas.py`, a TLS JSON-RPC server; `fake_pve.py`
behind `fake_pve_bin/`, with `apt-get` reading the scratch repository directory the test passes as
`proxmox_apt_sources_dir`; `fake_opnsense.py`, `fake_talos.py`, `fake_kubectl.py`, `fake_tailscale.py`;
`fake_tailscale_api.py`, an HTTPS server for Tailscale's API), running each role with this repo's configuration: a dry
run, an apply, a second apply, a dry run, then drift corrected once. A new API method or command needs a matching
fake, or the test fails on purpose. `just status`, which changes nothing, has its
own tests there, reading the fake host's API too (`fake_pve_api.py`, an HTTPS server on the same state). The fakes
always answer, so `tests/unit/test_truenas_client.py` covers in process, with a scripted socket and a clock that never
waits, what they never do: TrueNAS refusing a login or a call, rate-limiting logins, dropping the connection, failing or
never finishing a job, and refusing an interface commit, which must discard the saved change, or never seeing the
check-in, after which TrueNAS rolls the address back by itself. The fakes cannot prove the real machines behave the
same, so still run check mode against the real machine first.

`just contracts` is the owner's check of that: the same fixed reads made of each real machine and of its fake, as
`contract_fakes.py` seeds it, and their shapes compared (`roles/contracts/README.md`). A new read in a role, or a new
answer in a fake, belongs in its list, `roles/contracts/module_utils/contract_reads.py`, with a seed that shows it.

A test playbook under `tests/integration/` that stands in for a real one (`router.yml`, `homeassistant.yml`) runs the
real play's vars, pre-tasks and roles, and `tests/policy/test_roles.py` checks that they match. The idempotence tests
read NEXT STEPS' records from the default callback's custom stats (`next_steps` in `test_idempotence.py`), and the tests
that need a home directory or credentials run with `HOME` set to their own. gitleaks flags a MAC written out in any
tracked file, so the tests build theirs at run time. `openssl` comes from `PATH`, for the fake NAS's and Talos's
certificates and the router's encrypted backups; the fake Proxmox API's certificate is made in process with
`cryptography` (`tests/certs.py`).

`tests/conftest.py` sets the default stdout callback for every `ansible-playbook` a test starts, so a scratch tree
holding a copy of `ansible.cfg` alone runs (`tests/policy/helpers.py`'s `example_tree` builds one, `filter_plugins/`
included). It also writes each test's start and end as JSON lines to the file `HOMESERVER_LIVE_PYTEST` names, for
the live drawing of `just test` (`filter_plugins/CLAUDE.md`). `tests/vt.py` is a terminal that replays what a live run
wrote, for the tests that run one on a pseudo-terminal.

## The labs

A lab is a file `tests/integration/test_*_lab.py`, marked `lab`, that boots a real product from a pinned, checksummed
image in QEMU, on a bridge of its own inside the testing VM (the router's with no uplink; the Talos lab's masqueraded
out for the images its cluster pulls, with every private range dropped), runs this repo's playbook or role against it
and checks what the product then does. A fake and the role it tests can agree with each other and both be wrong; a lab
is the referee that shares neither's assumptions. `lab_vm.py` holds what labs share (the VMs, the bridge, the checked
downloads), and each lab a module of its own beside its tests:

- the router: `test_router_lab.py` with `router_lab.py`, `router.yml`'s role against OPNsense's nano image;
- the cluster: `test_talos_lab.py` with `talos_lab.py`, `roles/talos` and `roles/flux_bootstrap` through just's own
  recipes against two nodes booted from the pinned Talos ISO, and the platform and Homepage from `k8s/` on them.

`just test lab` runs every lab, one after another, on **the testing VM only**: it refuses a machine without
`/dev/kvm`. One lab alone is `pytest tests/integration/test_router_lab.py --lab -x -v -s`; an option for a lab goes
through just in the environment (`PYTEST_ADDOPTS='--talos-iso-sha256 <sum>' just test lab`). The apps have a run of
their own: `pytest tests/integration/test_talos_lab.py --lab --lab-apps media,nextcloud -x -v -s` builds one cluster,
then starts each group of `k8s/apps` it names from the commit under test, one after another. A change to
`k8s/apps/<group>/` runs it for the group before its pull request is offered, and an image bump before it merges,
since Flux deploys `main` at once. Never run two at once: the testing VM has 8 GiB, and one lab takes up to most of
it. A lab downloads its product, so it is never run in CI: neither `just test` alone nor any job names it
(`test_github.py` checks), and without `--lab` its tests are skipped. No address is written in a lab: it reads them,
or chooses them, as it runs. Its nodes, keys and passwords are made per run and stay on the testing VM. A lab's tests
run in file order, each from the state the one before left.

A change to a role or path a lab covers runs that lab before its pull request is offered, and the description quotes
what it printed.

## The owner's proof after a merge

No test reaches the real machines, so each merged change is closed there by the owner, read-only but for the deploy
itself. For each playbook the change reaches (`filter_plugins/live_recipes.py` declares each playbook's roles):

1. `just check <playbook>` before deploying shows exactly the change the pull request describes, and nothing else;
2. after `just deploy <playbook>`, `just check <playbook>` shows no change;
3. the `just status` section the change touches reads clean (`just status nas`, say).

A pull request that changes a role ends with these commands, filled in.

## What the policy tests hold

`tests/policy` checks the repo's own rules: the lock matches `pyproject.toml` and hashes every package
(`test_lock.py`), no vault is tracked, its path is ignored and its example lists every secret the group_vars read
(`test_vault.py`), the ruleset body requires the workflow's gate job and each lint and test type runs in some CI job
(`test_github.py`), `local.yml`'s settings, its example and `just init`'s questions agree, every setting the group_vars
read from `local.yml` among them (`test_make_init_settings.py`), every TLS context the Python makes sets TLS 1.2 as its
floor, as code scanning wants (`test_tls.py`), and the lists kept by hand beside the tree name what they list: each
stand-in's `vars_files` the group_vars its roles read, `REBUILD.md` every role `site.yml` runs (`test_synced_lists.py`).
Every playbook's first task refuses each switch, any `*_present` that `group_vars/all/` defines, given with `-e`
(`test_switches.py`, which reads the switches and the playbooks from the tree). The roles keep their conventions
(`test_roles.py`):

- each role default matches its argument-spec entry;
- each module's documentation matches its argument spec and documents its check-mode, diff-mode and platform support
  (`attributes`), and check mode as its AnsibleModule declares it;
- the tracked configuration passes every role's argument specs and input checks, in the four setups the two switches
  make, with `local.yml.example` and with the `local.yml` of a setup without a NAS, while both playbooks refuse NAS
  settings that come without an address, and each refusal's message is checked;
- tasks pass only options the custom modules accept, and a task that calls a TrueNAS or OPNsense module carries
  `# noqa: args`;
- every option whose name looks like a secret (ansible-test's `no-log-needed` pattern) is `no_log`, bar a short list of
  named exceptions.

`test_claude_md.py` keeps the `CLAUDE.md` files and `.claude/rules/` small, scoped and free of imports, gives each
role a rule, and puts each group_vars file, and each playbook of one role, in a rule's paths. `test_commands_in_text.py`
holds every `just` command written in tracked text, a message or a comment as much as a page, to a recipe the justfile
has, and finds no `make` command left; its docstring says what counts as a command, and its `PROSE` the words after
just that are English. The manifests keep theirs where kube-linter cannot check them (`test_k8s.py`, described in its
docstring and in `k8s/CLAUDE.md`).
