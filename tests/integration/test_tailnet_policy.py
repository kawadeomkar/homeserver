"""Runs tailnet.yml's play (tests/integration/tailnet.yml) on this machine: the tailnet's policy rendered to a file.

Nothing here reaches Tailscale: the role reads no machine and writes only the file, in a scratch tailscale_policy_dir
or under a HOME of the test's own. A dry run writes the file too, mode 0600 in a 0700 directory, and a second run
leaves it as it is; every run says where it is in NEXT STEPS; the policy, which holds the LAN's addresses and the
owner's login, never reaches Ansible's output. Without Tailscale the play ends before the role, and a directory inside
the repository, a missing login and an extra that would replace the project's entry are refused.

Run: just test idempotence
"""

import json
import re
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_idempotence import expect, next_steps, run  # noqa: E402

PLAYBOOK = "tailnet.yml"
HOST = "localhost"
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
    expect(first, HOST, 2, "dry run: the directory and the file")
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


def test_the_default_directory_is_in_the_home_directory(tmp_path):
    expect(run(PLAYBOOK, SETTINGS, env=home(tmp_path)), HOST, 2, "first run")
    path = tmp_path / "home" / ".tailscale" / "homeserver" / "policy.hujson"
    assert hujson(path.read_text())["tagOwners"] == {"tag:homeserver": ["autogroup:admin"]}


def test_the_extras_are_merged_and_one_that_replaces_the_base_is_refused(tmp_path):
    directory = tmp_path / "policy"
    grant = {"src": ["autogroup:member"], "dst": ["tag:vms"], "ip": ["tcp:22"]}
    extra = {
        **SETTINGS,
        "tailscale_policy_dir": str(directory),
        "tailscale_policy_extra": {"tagOwners": {"tag:vms": ["autogroup:admin"]}, "grants": [grant]},
    }
    expect(run(PLAYBOOK, extra, env=home(tmp_path)), HOST, 2, "with extras")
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
