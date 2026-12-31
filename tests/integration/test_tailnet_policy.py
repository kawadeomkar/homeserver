"""Runs tailnet.yml's play (tests/integration/tailnet.yml) on this machine: the tailnet's policy rendered to a file,
and with the policy client written through a fake of Tailscale's API (fake_tailscale_api.py).

Nothing here reaches Tailscale. Without the client the role writes only the file, in a scratch tailscale_policy_dir or
under a HOME of the test's own: a dry run writes it too, mode 0600 in a 0700 directory, and a second run leaves it as
it is; every run says where it is in NEXT STEPS; the policy, which holds the LAN's addresses and the owner's login,
never reaches Ansible's output; each setup renders into a directory of its own, whose path names no address. Without
Tailscale the play ends before the role, and a directory inside the repository, one another setup claims, a missing
login and an extra that would replace the project's entry are refused.

With the client: a tailnet whose policy carries no marker is refused, then taken over with tailscale_policy_overwrite,
the old policy backed up and the console's lock turned on; the second run writes nothing; a dry run reads with a
read-only token, has Tailscale check the policy and writes nothing; a save "in the console" (the fake's state changed
between runs) is refused, and so is another setup's, naming each setup by its directory's hash, never its address; a
policy whose tests fail, a write that finds the policy changed since its read (412) and a wrong client each stop the run
with Tailscale's message and write nothing; a backup is written back on request, and never another setup's; a lock
Tailscale refuses is reported, not a failure. The secret and the tokens never reach Ansible's output.

Run: just test idempotence
"""

import importlib.util
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import certs  # noqa: E402
from test_idempotence import expect, free_port, next_steps, run  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "tailscale_policy_filters",
    HERE.parent.parent / "roles" / "tailscale_policy" / "filter_plugins" / "tailscale_policy.py",
)
tp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tp)


PLAYBOOK = "tailnet.yml"
HOST = "localhost"
# The name each test address gives its setup: its directory's under ~/.tailscale/homeserver, and the setup a refusal
# names.
NAMES = {"192.0.2.20": "2d459f9e8eb3", "192.0.2.30": "a0c2b533f88e"}
# Markers the policy holds that must never be printed: the login, and the ipset no message names.
LOGIN = "owner-login-sentinel@example.com"
IPSET = "ipset:lan-but-nas"
SETTINGS = {
    "tailscale_advertise_routes": ["192.0.2.0/24"],
    "tailscale_login": LOGIN,
    # As local.yml gives them: the static address with its prefix, the fresh install's the same address.
    "truenas_static_address": "192.0.2.10/24",
    "truenas_bootstrap_address": "192.0.2.10",
    "proxmox_address": "192.0.2.20",
}
# The role's inputs as tailnet.yml works them out from SETTINGS, for what a filter says of a run's results.
INPUTS = {
    "tag": "tag:homeserver",
    "routes": ["192.0.2.0/24"],
    "wider": 1,
    "nas": ["192.0.2.10"],
    "proxmox_address": "192.0.2.20",
    "macs": [],
    "login": LOGIN,
    "extra": {},
}


def hujson(text):
    """The role's HuJSON as JSON: each comment on a line of its own, a trailing comma before a closing bracket."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("//")]
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "\n".join(lines)))


def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir(exist_ok=True)
    return {"HOME": str(path)}


def test_a_dry_run_writes_the_policy_and_a_second_run_changes_nothing(tmp_path):
    directory = tmp_path / "policy"
    extra = {**SETTINGS, "tailscale_policy_dir": str(directory)}
    first = run(PLAYBOOK, extra, check=True, env=home(tmp_path))
    expect(first, HOST, 3, "dry run: the directory, its setup file and the policy")
    path = directory / "policy.hujson"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    policy = hujson(path.read_text())
    assert policy["tests"][0]["src"] == LOGIN
    assert policy["ipsets"][IPSET] == ["add 192.0.2.0/24", "remove 192.0.2.10"], "the NAS once, without its prefix"
    assert policy["autoApprovers"]["routes"] == {"192.0.2.0/23": ["tag:homeserver"]}
    said = next_steps(first[2])["tailscale"]["policy"]["text"]
    assert said.startswith(f"The tailnet's policy changed: paste {path} into the admin console's Access controls")

    second = run(PLAYBOOK, extra, env=home(tmp_path))
    expect(second, HOST, 0, "second run")
    said = next_steps(second[2])["tailscale"]["policy"]["text"]
    assert said.startswith("The tailnet's policy is unchanged: if Tailscale's admin console does not hold it yet")
    for out in (first[2], second[2]):
        assert LOGIN not in out and IPSET not in out, "the policy is never printed"


def test_each_setup_has_a_directory_of_its_own_whose_path_names_no_address(tmp_path):
    """Two setups on one machine, each with the default directory: each renders into its own under the home
    directory, named by a short hash of its Proxmox host's address, whose setup file names the setup; neither touches
    the other's policy, and neither run prints the address, the path NEXT STEPS gives included."""
    parent = tmp_path / "home" / ".tailscale" / "homeserver"
    first = run(PLAYBOOK, SETTINGS, env=home(tmp_path))
    assert first[0] == 0, first[2][-3000:]
    (policy,) = parent.rglob("policy.hujson")
    ours = policy.read_bytes()
    second = run(PLAYBOOK, {**SETTINGS, "proxmox_address": "192.0.2.30"}, env=home(tmp_path))
    assert second[0] == 0, second[2][-3000:]
    assert policy.read_bytes() == ours, "the first setup's policy is left as it was"
    found = sorted(parent.iterdir())
    assert len(found) == 2 and all(re.fullmatch(r"[0-9a-f]{12}", d.name) for d in found), found
    mine = policy.parent
    (theirs,) = [d for d in found if d != mine]
    for directory, address in ((mine, "192.0.2.20"), (theirs, "192.0.2.30")):
        assert directory.name == NAMES[address], directory
        assert (directory / "setup").read_text() == f"{address}\n"
        assert stat.S_IMODE((directory / "setup").stat().st_mode) == 0o600
        assert f"// homeserver marker: setup={address} sha256=" in (directory / "policy.hujson").read_text()
    said = next_steps(second[2])["tailscale"]["policy"]["text"]
    assert f"paste {theirs / 'policy.hujson'} into" in said, said
    for out in (first[2], second[2]):
        assert "192.0.2.20" not in out and "192.0.2.30" not in out, "no path or message names the address"


def test_a_directory_another_setup_claims_is_refused_before_anything_is_written(tmp_path):
    """Two setups given one tailscale_policy_dir in local.yml: the second is refused by the directory's setup file,
    in a message that names no address, and the first's policy is left as it was."""
    directory = tmp_path / "policy"
    given = {**SETTINGS, "tailscale_policy_dir": str(directory)}
    first = run(PLAYBOOK, given, env=home(tmp_path))
    assert first[0] == 0, first[2][-3000:]
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    rc, _, out = run(PLAYBOOK, {**given, "proxmox_address": "192.0.2.30"}, env=home(tmp_path))
    refused = "is another setup's: its setup file names another Proxmox host than proxmox_address"
    assert rc != 0 and refused in out, out[-3000:]
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before, "nothing is written"
    assert "192.0.2.20" not in out and "192.0.2.30" not in out, "the refusal names no address"


def test_the_extras_are_merged_and_one_that_replaces_the_base_is_refused(tmp_path):
    directory = tmp_path / "policy"
    grant = {"src": ["autogroup:member"], "dst": ["tag:vms"], "ip": ["tcp:22"]}
    extra = {
        **SETTINGS,
        "tailscale_policy_dir": str(directory),
        "tailscale_policy_extra": {"tagOwners": {"tag:vms": ["autogroup:admin"]}, "grants": [grant]},
    }
    expect(run(PLAYBOOK, extra, env=home(tmp_path)), HOST, 3, "with extras")
    policy = hujson((directory / "policy.hujson").read_text())
    assert policy["grants"][-1] == grant and "tag:vms" in policy["tagOwners"]

    extra["tailscale_policy_extra"] = {"tagOwners": {"tag:homeserver": ["you@example.com"]}}
    rc, _, out = run(PLAYBOOK, extra, env=home(tmp_path))
    assert rc != 0 and "tailscale_policy_extra sets tagOwners tag:homeserver, which the project's entries" in out


def test_a_route_the_host_s_play_refuses_is_refused_before_the_policy_is_written(tmp_path):
    """A bare address is no route roles/proxmox_tailscale advertises: the policy's play, which runs before it, refuses
    it too, rather than writing a policy that approves a /32."""
    directory = tmp_path / "policy"
    given = {**SETTINGS, "tailscale_advertise_routes": ["192.0.2.20"], "tailscale_policy_dir": str(directory)}
    rc, _, out = run(PLAYBOOK, given, env=home(tmp_path))
    assert rc != 0 and "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form" in out, out[-3000:]
    assert not directory.exists(), "nothing is written"


def test_a_directory_inside_the_repository_is_refused(tmp_path):
    inside = HERE / "policy-written-here"
    rc, _, out = run(PLAYBOOK, {**SETTINGS, "tailscale_policy_dir": str(inside)}, env=home(tmp_path))
    assert rc != 0 and "tailscale_policy_dir must be outside the repository" in out, out[-3000:]
    assert not inside.exists()


def test_without_tailscale_the_play_ends_before_the_role(tmp_path):
    settings = {k: v for k, v in SETTINGS.items() if not k.startswith("tailscale_")}
    result = run(PLAYBOOK, settings, env=home(tmp_path))
    expect(result, HOST, 0, "no Tailscale")
    assert "no tailnet policy to render" in result[2] and "tailscale_policy :" not in result[2]
    assert not (tmp_path / "home" / ".tailscale").exists()


def test_tailscale_without_the_owner_s_login_is_refused(tmp_path):
    settings = {k: v for k, v in SETTINGS.items() if k != "tailscale_login"}
    rc, _, out = run(PLAYBOOK, settings, env=home(tmp_path))
    assert rc != 0 and "Tailscale is on, but group_vars/all/local.yml gives no tailscale_login" in out, out[-3000:]


# --------------------------------------------------------------------------------------- With the policy client ---

CLIENT_ID = "policy-client-sentinel"
# The policy a tailnet holds before the role's first write, written by hand: no marker.
HAND_WRITTEN = '// Written by hand in the console.\n{\n  "grants": [{"src": ["*"], "dst": ["*"], "ip": ["*"]}],\n}\n'
LINK = "https://github.com/example/homeserver/blob/main/scripts/runbooks/tailscale.md"


@pytest.fixture(scope="module")
def api_certificates(tmp_path_factory):
    """The fake API's CA, and the certificate for 127.0.0.1 it signs, which the fake serves."""
    return certs.ca_and_server(tmp_path_factory.mktemp("tailscale-api"), "tailscale-api")


class FakeApi:
    """fake_tailscale_api.py for one test, on a port of its own, its state in tmp_path / "tailscale-api.json", seeded
    with a client of its own and a hand-written policy, and every call logged."""

    def __init__(self, tmp_path, certificates):
        self.ca, cert, key = certificates
        self.path = tmp_path / "tailscale-api.json"
        self.log = tmp_path / "tailscale-api-calls.jsonl"
        self.log.touch()
        self.secret = "secret-sentinel-" + os.urandom(8).hex()
        self.port = free_port()
        self.save({"client_id": CLIENT_ID, "client_secret": self.secret, "policy": HAND_WRITTEN})
        command = [sys.executable, HERE / "fake_tailscale_api.py", "--port", str(self.port), "--cert", cert]
        command += ["--key", key, "--state", self.path, "--log", self.log]
        self.proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                time.sleep(0.1)
        self.proc.kill()
        pytest.fail("the fake Tailscale API did not start")

    def state(self):
        return json.loads(self.path.read_text())

    def save(self, state):
        self.path.write_text(json.dumps(state))

    def change(self, **given):
        self.save(self.state() | given)

    def calls(self):
        """The calls since the last look, each {method, path, scope, fields, if_match}; the log starts anew."""
        lines = self.log.read_text().splitlines()
        self.log.write_text("")
        return [json.loads(line) for line in lines]

    def vars(self):
        return {
            "vault_tailscale_policy_client_id": CLIENT_ID,
            "vault_tailscale_policy_client_secret": self.secret,
            "tailscale_policy_api": f"https://127.0.0.1:{self.port}/api/v2",
            "tailscale_policy_api_ca": str(self.ca),
            "flux_sync_url": "https://github.com/example/homeserver.git",
        }

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)


@pytest.fixture
def api(tmp_path, api_certificates):
    fake = FakeApi(tmp_path, api_certificates)
    yield fake
    fake.stop()


def written(api, tmp_path, check=False, **given):
    """A run against the fake API, with the policy client, in a directory of the test's own."""
    extra = {**SETTINGS, **api.vars(), "tailscale_policy_dir": str(tmp_path / "policy"), **given}
    result = run(PLAYBOOK, extra, check=check, env=home(tmp_path))
    assert api.secret not in result[2], "the client secret is never printed"
    return result


def shown(line, out):
    """Whether a run showed this line of a report: the default callback prints a list of lines as JSON, its quotes
    escaped."""
    return line in out or json.dumps(line)[1:-1] in out


def calls(api):
    return [(call["method"], call["path"].removeprefix("/api/v2"), call["scope"]) for call in api.calls()]


def test_the_first_write_is_refused_then_taken_over_and_the_second_run_writes_nothing(api, tmp_path):
    rc, _, out = written(api, tmp_path)
    assert rc != 0 and "The tailnet's policy carries no marker of this project's" in out, out[-3000:]
    assert "just deploy tailnet -e tailscale_policy_overwrite=true" in out
    assert shown('grants: - {"src": ["*"], "dst": ["*"], "ip": ["*"]}', out), "what the write would remove, by entry"
    assert ("POST", "/tailnet/-/acl", "policy_file") not in calls(api)
    assert api.state()["policy"] == HAND_WRITTEN

    first = written(api, tmp_path, tailscale_policy_overwrite=True)
    expect(first, HOST, True, "the overwrite")
    logged = api.calls()
    # The fake records the names of the token call's fields, never a value, nor a field named for the secret.
    assert all(set(call) == {"method", "path", "scope", "fields", "if_match"} for call in logged), logged[0]
    asked = [call["fields"] for call in logged if call["path"].endswith("/oauth/token")]
    assert asked == [["client_id", "client_secret", "grant_type", "scope"]], "one token, the client's secret sent"
    assert all(call["fields"] == [] for call in logged if not call["path"].endswith("/oauth/token"))
    made = [(call["method"], call["path"].removeprefix("/api/v2"), call["scope"]) for call in logged]
    assert [c for c in made if c[0] != "GET"] == [
        ("POST", "/oauth/token", None),
        ("POST", "/tailnet/-/acl/validate", "policy_file"),
        ("POST", "/tailnet/-/acl", "policy_file"),
        ("PATCH", "/tailnet/-/settings", "policy_file"),
    ], made
    policy = api.state()["policy"]
    assert policy == (tmp_path / "policy" / "policy.hujson").read_text(), "the rendered file, as it was written"
    assert re.search(r"(?m)^// homeserver marker: setup=192\.0\.2\.20 sha256=[0-9a-f]{64}$", policy)
    backups = sorted((tmp_path / "policy" / "backups").glob("*.hujson"))
    assert [b.read_text() for b in backups] == [HAND_WRITTEN]
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(backups[0].parent.stat().st_mode) == 0o700
    assert api.state()["settings"] == {"aclsExternallyManagedOn": True, "aclsExternalLink": LINK}
    assert f"Wrote the tailnet's policy; the one it replaced is backed up as {backups[0]}." in first[2]
    assert next_steps(first[2])["tailscale"].get("policy", {}) == {}

    second = written(api, tmp_path)
    expect(second, HOST, 0, "the second run")
    assert [c for c in calls(api) if c[0] != "GET"] == [("POST", "/oauth/token", None)], "nothing but reads"
    assert "The tailnet's policy holds this setup's already." in second[2]
    assert "The admin console's lock on the policy is on." in second[2]
    for out in (first[2], second[2]):
        assert "homeserver marker:" not in out and "written by roles/tailscale_policy" not in out, "never whole"
    assert LOGIN not in second[2], "with nothing to change, no entry is shown"


def test_a_dry_run_reads_and_checks_with_a_read_token_and_writes_nothing(api, tmp_path):
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    api.calls()
    extra = {"tailscale_policy_extra": {"tagOwners": {"tag:vms": ["autogroup:admin"]}}}
    before = api.state()
    result = written(api, tmp_path, check=True, **extra)
    expect(result, HOST, None, "dry run")
    made = calls(api)
    assert {scope for _, path, scope in made if path != "/oauth/token"} == {"policy_file:read"}, made
    assert ("POST", "/tailnet/-/acl/validate", "policy_file:read") in made
    assert not [c for c in made if c[0] == "PATCH" or (c[1] == "/tailnet/-/acl" and c[0] == "POST")], made
    assert api.state() == before
    assert shown('tagOwners: + tag:vms ["autogroup:admin"]', result[2])
    said = next_steps(result[2])["tailscale"]["policy"]
    assert said["text"].startswith("The tailnet's policy differs from this setup's, and Tailscale accepts the new one")
    assert said["command"] == "just deploy tailnet"


def test_a_save_in_the_console_is_refused_and_the_overwrite_takes_it_over(api, tmp_path):
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    edited = api.state()["policy"].replace('"tests": [', '"randomizeClientPort": true,\n  "tests": [', 1)
    api.change(policy=edited)
    api.calls()
    rc, _, out = written(api, tmp_path)
    assert rc != 0 and "was saved elsewhere since this project wrote it" in out, out[-3000:]
    assert "randomizeClientPort: removed, true" in out
    assert api.state()["policy"] == edited and ("POST", "/tailnet/-/acl", "policy_file") not in calls(api)
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "taken over again")
    assert "randomizeClientPort" not in api.state()["policy"]


def test_another_setup_s_policy_is_refused_naming_each_setup_as_its_directory(api, tmp_path):
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    api.calls()
    rc, _, out = written(api, tmp_path, proxmox_address="192.0.2.30", tailscale_policy_dir=str(tmp_path / "other"))
    first, second = NAMES["192.0.2.20"], NAMES["192.0.2.30"]
    named = f"was written by another setup, {first}, not this one, {second} (each named by"
    assert rc != 0 and named in out, out[-3000:]
    # Refused before what the write would change is listed: its tests entry names each setup's Proxmox host, and the
    # owner's login with it.
    carrying = [line.strip() for line in out.splitlines() if "192.0.2.20" in line or "192.0.2.30" in line]
    assert not carrying, "\n".join(carrying)
    assert LOGIN not in out and "writing it changes this" not in out, "no entry of the policy is shown"
    assert "admin console's Access controls" in out, "the refusal says where to see what a write would replace"
    assert ("POST", "/tailnet/-/acl", "policy_file") not in calls(api), "nothing was written"


def test_a_policy_tailscale_refuses_is_never_written(api, tmp_path):
    failing = [{"user": "owner@example.com", "errors": ['address "192.0.2.10:2049": want: Drop, got: Accept']}]
    api.change(failing_tests=failing)
    rc, _, out = written(api, tmp_path, tailscale_policy_overwrite=True)
    assert rc != 0 and "Tailscale refused the policy: test(s) failed (owner@example.com: address" in out, out[-3000:]
    assert api.state()["policy"] == HAND_WRITTEN
    assert not (tmp_path / "policy" / "backups").exists(), "no backup without a write"


def test_a_policy_changed_between_the_read_and_the_write_is_never_written(api, tmp_path):
    answer = [412, {"message": "precondition failed, invalid old hash"}]
    api.change(answers={"POST /api/v2/tailnet/-/acl": answer})
    rc, _, out = written(api, tmp_path, tailscale_policy_overwrite=True)
    assert rc != 0 and "changed between this run's read and its write (412): run again" in out, out[-3000:]
    assert api.state()["policy"] == HAND_WRITTEN


def test_a_backup_is_written_back_on_request(api, tmp_path):
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    result = written(api, tmp_path, tailscale_policy_restore="latest")
    expect(result, HOST, True, "the restore")
    assert api.state()["policy"] == HAND_WRITTEN
    # The newest backup is the hand-written policy the takeover replaced, which carries no marker of this setup's.
    assert (
        "Wrote the backup " in result[2]
        and "This setup did not write the backup, so the next run refuses it" in result[2]
    )
    assert len(list((tmp_path / "policy" / "backups").glob("*.hujson"))) == 2, "the restore backed up what it replaced"
    rc, _, out = written(api, tmp_path)
    assert rc != 0 and "The tailnet's policy carries no marker of this project's" in out, "as the restore said"
    # This setup's own policy, backed up by the restore, written back: the next run takes it as its own.
    second = sorted((tmp_path / "policy" / "backups").glob("*.hujson"))[-1].name
    result = written(api, tmp_path, tailscale_policy_restore=second)
    expect(result, HOST, True, "the second restore")
    assert "The next run writes this setup's policy again, unless local.yml changes to match the backup." in result[2]
    expect(written(api, tmp_path), HOST, 0, "the run after it")
    rc, _, out = written(api, tmp_path, tailscale_policy_restore="20200101T000000Z.hujson")
    assert rc != 0 and "There is no backup 20200101T000000Z.hujson in" in out


def test_a_restore_never_takes_another_setup_s_backup(api, tmp_path):
    """Two setups on one machine, each with the default directory: the second's latest is the newest of its own
    backups, of which it has none, never the first's; and given the first's directory, it is refused before it reaches
    Tailscale."""
    defaults = {**SETTINGS, **api.vars()}
    first = run(PLAYBOOK, {**defaults, "tailscale_policy_overwrite": True}, env=home(tmp_path))
    expect(first, HOST, True, "the first setup's takeover")
    ours = api.state()["policy"]
    (kept,) = (tmp_path / "home" / ".tailscale").rglob("backups/*.hujson")
    backup, mine = kept.name, kept.parent.parent
    other = {**defaults, "proxmox_address": "192.0.2.30"}
    rc, _, out = run(PLAYBOOK, {**other, "tailscale_policy_restore": "latest"}, env=home(tmp_path))
    assert rc != 0 and "There is no backup latest in " in out, out[-3000:]
    assert api.state()["policy"] == ours, "the first setup's backup is never the second's latest"
    api.calls()
    given = {**other, "tailscale_policy_restore": backup, "tailscale_policy_dir": str(mine)}
    rc, _, out = run(PLAYBOOK, given, env=home(tmp_path))
    assert rc != 0 and "is another setup's: its setup file names another Proxmox host" in out, out[-3000:]
    assert calls(api) == [], "refused before it reaches Tailscale"
    assert api.state()["policy"] == ours
    assert api.secret not in first[2] + out


def test_a_failed_write_keeps_its_backup_apart_from_the_writes(api, tmp_path):
    """The backup taken before a write is the write's only once Tailscale accepted the write: one Tailscale answered
    412 keeps the suffix .pending, never deleted, and latest goes past it, to the policy the last write that happened
    replaced."""
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    backups = tmp_path / "policy" / "backups"
    first = sorted(p.name for p in backups.glob("*.hujson"))
    assert len(first) == 1 and not list(backups.glob("*.pending")), first
    taken_over = api.state()["policy"]
    api.change(answers={"POST /api/v2/tailnet/-/acl": [412, {"message": "precondition failed, invalid old hash"}]})
    rc, _, out = written(api, tmp_path, tailscale_policy_extra={"tagOwners": {"tag:vms": ["autogroup:admin"]}})
    assert rc != 0 and "(412)" in out, out[-3000:]
    api.change(answers={})
    assert api.state()["policy"] == taken_over, "the 412 wrote nothing"
    assert sorted(p.name for p in backups.glob("*.hujson")) == first, "the failed write's backup is no write's"
    (pending,) = backups.glob("*.hujson.pending")
    assert pending.read_text() == taken_over, "but it is kept"
    expect(written(api, tmp_path, tailscale_policy_restore="latest"), HOST, True, "latest")
    assert api.state()["policy"] == HAND_WRITTEN, "latest is the policy the takeover replaced"


@pytest.mark.parametrize(
    "text",
    ['{\n  "grants": [\n', "[]\n", "null\n", '"a policy"\n', "7\n"],
    ids=["cut-short", "a-list", "null", "a-string", "a-number"],
)
def test_a_backup_that_is_no_policy_is_refused_with_the_role_s_own_sentence(api, tmp_path, text):
    """A backup cut short, as a full disk leaves one, or edited into JSON that is no policy, which is an object: the
    restore ends on the role's own refusal, never a filter's error the task's no_log hides."""
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover")
    ours = api.state()["policy"]
    # The newest backup by its name.
    (tmp_path / "policy" / "backups" / "29991231T235959Z.hujson").write_text(text)
    rc, _, out = written(api, tmp_path, tailscale_policy_restore="latest")
    assert rc != 0 and "The backup to restore is not a policy Tailscale reads: " in out, out[-3000:]
    assert "has no attribute" not in out and "not iterable" not in out, "the role's refusal, not a filter's error"
    assert "Nothing was written." in out
    assert api.state()["policy"] == ours, "nothing is written"


def test_a_write_tailscale_accepted_counts_though_its_read_back_failed(api, tmp_path):
    """Tailscale answered the write 200, so the write happened, though reading the policy back then failed: the run
    says the write was accepted and names the backup of the policy it replaced, which counts as the write's at once,
    so just status gives the write's time, the next run finds this setup's policy there already, and latest restores
    the policy that write replaced (README.md, "The write", step 8)."""
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover, the first write")
    taken_over = api.state()["policy"]
    backups = tmp_path / "policy" / "backups"
    (first,) = sorted(p.name for p in backups.iterdir())
    api.change(answers_after_write={"GET /api/v2/tailnet/-/acl": [500, {"message": "internal error"}]})
    extra = {"tailscale_policy_extra": {"tagOwners": {"tag:vms": ["autogroup:admin"]}}}
    rc, _, out = written(api, tmp_path, **extra)
    api.change(answers={})
    assert api.state()["policy"] != taken_over and "tag:vms" in api.state()["policy"], "Tailscale took the write"
    names = sorted(p.name for p in backups.iterdir())
    assert len(names) == 2 and names[0] == first and not names[1].endswith(".pending"), names
    second = backups / names[1]
    assert second.read_text() == taken_over, "the one copy of the policy the second write replaced"
    accepted = "Tailscale accepted the write, but reading the policy back failed: Tailscale's API answered 500"
    assert rc != 0 and accepted in out and f"is backed up as {second}." in out, out[-3000:]

    # What just status works out from the backups' names (tasks/status.yml's glob).
    said = tp.status(
        {"status": 200, "json": {"access_token": "t"}},
        {"status": 200, "content": api.state()["policy"]},
        {"status": 200, "json": api.state()["settings"]},
        INPUTS | {"extra": extra["tailscale_policy_extra"]},
        [str(p) for p in backups.glob("*.hujson")],
    )
    stamp = names[1]
    assert said["written"] == f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"
    again = written(api, tmp_path, **extra)
    expect(again, HOST, 0, "the next run")
    assert "The tailnet's policy holds this setup's already." in again[2]
    expect(written(api, tmp_path, tailscale_policy_restore="latest", **extra), HOST, True, "latest")
    assert api.state()["policy"] == taken_over, "latest is the policy the accepted write replaced"


@pytest.mark.parametrize("spelt", ["{tmp}//policy", "{tmp}/./policy", "{tmp}/a/../policy", "{tmp}/policy/"])
def test_a_backup_named_by_its_file_is_found_however_the_directory_is_spelt(api, tmp_path, spelt):
    (tmp_path / "a").mkdir()
    given = {"tailscale_policy_dir": spelt.format(tmp=tmp_path)}
    expect(written(api, tmp_path, tailscale_policy_overwrite=True, **given), HOST, True, "the takeover")
    (name,) = [p.name for p in (tmp_path / "policy" / "backups").glob("*.hujson")]
    expect(written(api, tmp_path, tailscale_policy_restore=name, **given), HOST, True, "the restore by name")
    assert api.state()["policy"] == HAND_WRITTEN


def test_a_dry_run_records_the_command_it_stood_for(api, tmp_path):
    """NEXT STEPS names the command a dry run stood for, with its switches: the overwrite, or the restore of the very
    backup the dry run found; each, run as recorded, does what the dry run showed."""
    result = written(api, tmp_path, check=True, tailscale_policy_overwrite=True)
    said = next_steps(result[2])["tailscale"]["policy"]
    assert said["command"] == "just deploy tailnet -e tailscale_policy_overwrite=true", said
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the overwrite, as recorded")
    more = {"tailscale_policy_extra": {"tagOwners": {"tag:vms": ["autogroup:admin"]}}}
    result = written(api, tmp_path, check=True, **more)
    assert next_steps(result[2])["tailscale"]["policy"]["command"] == "just deploy tailnet", "no switch, none named"
    result = written(api, tmp_path, check=True, tailscale_policy_restore="latest")
    said = next_steps(result[2])["tailscale"]["policy"]
    (backup,) = [p.name for p in (tmp_path / "policy" / "backups").glob("*.hujson")]
    assert said["command"] == f"just deploy tailnet -e tailscale_policy_restore={backup}", said
    expect(written(api, tmp_path, tailscale_policy_restore=backup), HOST, True, "the restore, as recorded")
    assert api.state()["policy"] == HAND_WRITTEN


def test_a_dry_run_given_no_command_records_none(api, tmp_path):
    """tailscale_policy_write_command empty names no command, the switch or not."""
    result = written(api, tmp_path, check=True, tailscale_policy_overwrite=True, tailscale_policy_write_command="")
    assert next_steps(result[2])["tailscale"]["policy"]["command"] == "", result[2][-3000:]


def test_the_lock_is_left_alone_when_this_setup_has_no_link_to_give(api, tmp_path):
    """The lock is compared on what its PATCH sets: with no link to give (flux_sync_url over SSH), the link the lock
    carries stays, and a run neither PATCHes it nor reports a change."""
    expect(written(api, tmp_path, tailscale_policy_overwrite=True), HOST, True, "the takeover, with a link")
    assert api.state()["settings"] == {"aclsExternallyManagedOn": True, "aclsExternalLink": LINK}
    api.calls()
    for attempt in ("first", "second"):
        result = written(api, tmp_path, flux_sync_url="ssh://git@github.com/example/homeserver.git")
        expect(result, HOST, 0, f"the {attempt} run without a link")
        assert ("PATCH", "/tailnet/-/settings", "policy_file") not in calls(api), attempt
        assert shown("The admin console's lock on the policy is on.", result[2]), attempt
    assert api.state()["settings"]["aclsExternalLink"] == LINK


def test_a_wrong_client_and_a_rate_limit_stop_the_run_with_what_tailscale_said(api, tmp_path):
    rc, _, out = written(api, tmp_path, vault_tailscale_policy_client_secret="wrong-sentinel")
    assert rc != 0 and "Tailscale refused the policy client (401)" in out, out[-3000:]
    api.change(answers={"GET /api/v2/tailnet/-/acl": [429, {"message": "rate limit exceeded"}]})
    rc, _, out = written(api, tmp_path)
    assert rc != 0 and "Tailscale is limiting this client's calls (429)" in out, out[-3000:]


def test_a_lock_tailscale_refuses_is_reported_and_recorded(api, tmp_path):
    api.change(refuse_lock=True)
    result = written(api, tmp_path, tailscale_policy_overwrite=True)
    expect(result, HOST, True, "a write whose lock is refused")
    assert "The admin console's lock on the policy stays off: Tailscale refused the console's lock (403" in result[2]
    assert next_steps(result[2])["tailscale"]["policy_lock"]["text"].startswith("The admin console's lock")


def test_without_the_client_nothing_reaches_the_api(api, tmp_path):
    extra = {**SETTINGS, "tailscale_policy_dir": str(tmp_path / "policy")}
    expect(run(PLAYBOOK, extra, env=home(tmp_path)), HOST, 3, "render only")
    assert api.calls() == []
