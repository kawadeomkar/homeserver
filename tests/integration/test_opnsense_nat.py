"""Runs router.yml's play against fake_opnsense.py for the NAT stage: the rule for direct tailnet connections.

With Tailscale on the Proxmox host and opnsense_tailscale_direct on, the router keeps one source NAT rule of the
role's own, UDP from the host's address and tailscale_port, Endpoint Independent, found by its description: a router
whose enabled manual rule Hybrid would start loading is refused before anything is written, in a dry run too, unless
asked; a dry run says it would add it and writes nothing; a run backs the router up first, adds it, sets Hybrid from
Automatic, applies it and reads it back; the next changes nothing; one changed by hand is set back once. Turned off,
the role's rule is turned off and never deleted, the mode left as it is. A key without the source NAT privilege stops
a run that needs it; an untested series is refused while on and left unread while off. A run cut off between saving
and applying leaves its record, and the next applies what it saved, naming the cut-off run's backup as its undo, when
the router stops answering after the reload too; a run that cannot read source NAT leaves the record and never says
it applied it. A change that does not read back as written names the restore of the backup taken first, whose run
leaves the NAT as the backup has it and deletes the record, reading no state.

pf translates a connection only when it makes its state, and tailscaled's traffic keeps its states from expiring: the
states of the host's port out the WAN that the router held before the rule (the home router's, 2026-12-31: six, each
with its own outside port) are dropped by a run with nothing else to change, its dry run saying so and dropping none,
and no other state is touched, nor a backup taken; tailscaled's next states share one port, and the next run changes
nothing. A run that adds, sets back or turns off the rule drops every state of the source after applying. Turned off,
a key that may not read the states leaves them and says so; while on, it stops the run like the source NAT privilege.

What the stage decides alone, the refusals of two rules with the description and of Manual or Disabled, the rules
Hybrid would load and the plan, is tests/unit/test_opnsense_source_nat.py's; a release before 26.7.2 is refused by the
role's own floor first. The fake's source NAT answers as the lab router, OPNsense 26.7.11, answered. Run: just test
idempotence
"""

import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_opnsense  # noqa: E402
import test_opnsense  # noqa: E402
from test_idempotence import expect, next_steps, read, run, write  # noqa: E402
from test_opnsense import PLAYBOOK, no_secret, opened, requests, router_vars, stored  # noqa: E402

# The fake router, test_opnsense.py's fixture: pytest finds it here by this name.
router = test_opnsense.router

HOST = "192.0.2.10"
INSIDE = f"{HOST}:41641"
# tailscaled's peers from the host's port: five nodes and a STUN server, each a state of its own.
PEERS = [*(f"198.51.100.{i}:41641" for i in range(1, 6)), "198.51.100.100:3478"]
NAT = ["--tags", "opnsense_nat"]
MARKER = "homeserver: tailnet direct connections (roles/opnsense)"
RULE = f"UDP from {HOST} port 41641 out wan, Endpoint Independent"
# What the rule holds, of the fields the role keeps.
WANTED = {
    "enabled": "1",
    "interface": "wan",
    "ipprotocol": "inet",
    "protocol": "UDP",
    "source_net": HOST,
    "source_port": "41641",
    "destination_net": "any",
    "target": "",
    "staticnatport": "0",
    "endpoint-independent": "1",
    "description": MARKER,
}


def direct(router, **more):
    """The play's variables with Tailscale on the Proxmox host, so the stage keeps the rule."""
    return router_vars(router, **({"proxmox_address": HOST, "tailscale_enabled": True} | more))


def snat(router):
    return read(router["state"])["snat"]


def ours(router):
    return [r for r in snat(router)["rules"] if r["description"] == MARKER]


def nat_writes(router):
    """The source NAT writes that reached the router, by path without the uuid."""
    out = []
    for _, method, path in requests(router):
        if method == "POST" and path.startswith(fake_opnsense.SNAT):
            name = path[len(fake_opnsense.SNAT) :].split("/")
            out.append("/".join([name[0], *name[2:]]))
    return out


def by_hand(router, **rule):
    """A source NAT rule made on the router, as a saved revision."""
    state = read(router["state"])
    state["snat"]["rules"].append(fake_opnsense.snat_rule(**rule))
    write(router["state"], fake_opnsense.save_revision(state, "/ui/firewall/source_nat made changes"))


def states(router):
    return read(router["state"])["pf"]["states"]


def traffic(router, peers=PEERS):
    """tailscaled's traffic from the host's port: the states pf makes of it for each peer without one, translated as
    pf runs the source NAT now."""
    write(router["state"], fake_opnsense.tailscaled(read(router["state"]), INSIDE, peers))


def ports(router):
    """The outside ports of the host's outbound states, one per state."""
    return fake_opnsense.mapped(read(router["state"]), INSIDE)


def drops(router):
    """The states a run asked the router to drop, by id."""
    path = fake_opnsense.STATES + "del_state/"
    return [p[len(path) :] for _, method, p in requests(router) if p.startswith(path)]


def change(router, **fields):
    """The role's rule changed on the router by hand, as a saved revision."""
    state = read(router["state"])
    next(r for r in state["snat"]["rules"] if r["description"] == MARKER).update(fields)
    write(router["state"], fake_opnsense.save_revision(state, "/ui/firewall/source_nat made changes"))


def test_the_rule_is_added_kept_and_set_back(router):
    other = {"interface": "wan", "source_net": "192.0.2.50", "description": "made by hand"}
    by_hand(router, **other)
    by_hand(router, interface="wan", source_net="192.0.2.51", enabled="0", description="turned off by hand")
    # tailscaled runs on the host before the rule: a port per state, as Automatic mode maps them.
    traffic(router)
    assert len(set(ports(router))) == len(PEERS)
    before = read(router["state"])
    named = '"made by hand" (on wan, from 192.0.2.50, to the interface\'s address)'

    # Automatic mode loads no manual rule and Hybrid every enabled one, so the rule made by hand would start
    # translating beside the role's: a dry run and a run name it and refuse, before anything is written.
    for check in (True, False):
        rc, _, out = run(PLAYBOOK, direct(router), check=check)
        assert rc != 0 and f"1 rule the router holds would start translating too: {named}." in out, out[-3000:]
        assert "run again with -e opnsense_nat_load_manual_rules=true" in out, out[-3000:]
        # Every way out is a run of the role's: the role changes no rule it did not make, and nobody changes the router
        # by hand.
        assert "the role changes no rule it did not make" in out and "(Firewall: NAT" not in out, out[-3000:]
        assert "turned off by hand" not in out, "a rule turned off stays off in Hybrid mode"
    assert read(router["state"])["snat"] == before["snat"] and nat_writes(router) == [] and stored(router) == []

    # Asked for, for one run: the dry run and the run name it.
    load = ["-e", "opnsense_nat_load_manual_rules=true"]
    said = "would set the outbound NAT mode to Hybrid, from Automatic, which keeps every automatic rule"
    # The report is a list of lines, which the callback prints as JSON, its quotes escaped.
    shown = named.replace('"', '\\"')
    also = f" and loads the router's own enabled manual rules too (opnsense_nat_load_manual_rules): {shown}"
    dry = run(PLAYBOOK, direct(router), check=True, args=load)
    expect(dry, "opnsense", note="dry run")
    assert f"Would add the rule for direct tailnet connections: {RULE}." in dry[2], dry[2][-3000:]
    assert said + also in dry[2], dry[2][-3000:]
    assert "+outbound NAT mode: hybrid" in dry[2] and "+rule endpoint-independent: 1" in dry[2], dry[2][-3000:]
    dropping = f"would drop the 6 states from {INSIDE}, which hold the mapping from before the change"
    assert dropping in dry[2], dry[2][-3000:]
    assert read(router["state"])["snat"] == before["snat"] and nat_writes(router) == []
    assert states(router) == before["pf"]["states"] and drops(router) == []

    first = run(PLAYBOOK, direct(router), args=load)
    expect(first, "opnsense", changed=True, note="the rule added")
    assert f"Added the rule for direct tailnet connections: {RULE}." in first[2], first[2][-3000:]
    assert said[len("would ") :] + also in first[2], first[2][-3000:]
    # --diff shows the difference once, the plan's, and not again from the write.
    assert first[2].count("+rule endpoint-independent: 1") == 1, first[2][-3000:]
    assert nat_writes(router) == ["add_rule", "set", "apply"], nat_writes(router)
    (rule,) = ours(router)
    assert {k: rule[k] for k in WANTED} == WANTED
    state = snat(router)
    assert state["mode"] == "hybrid" and state["loaded"]["mode"] == "hybrid" and state["applies"] == 1
    assert [r["description"] for r in state["loaded"]["rules"]] == ["made by hand", MARKER]
    # The backup the stage took first is the undo: it holds the router as it was, without the rule, in Automatic mode.
    undo = next(name for name in stored(router) if f"opnsense_restore={name}" in first[2])
    kept = opened(router["backups"] / undo)
    assert MARKER not in kept and "<mode>automatic</mode>" in kept
    # The backup that follows holds it.
    assert MARKER in opened(router["backups"] / stored(router)[-1])
    assert not (router["backups"] / "nat.json").exists() and next_steps(first[2]) == {}
    # Every state of the host's port made before the reload held Automatic's mapping: all dropped, and only those.
    dropped = f"dropped the 6 states from {INSIDE}, which held the mapping from before the change; tailscaled makes"
    assert dropped in first[2] and ports(router) == [], first[2][-3000:]
    held = [s for s in before["pf"]["states"] if s["direction"] == "out"]
    assert sorted(drops(router)) == sorted(s["id"] for s in held)
    assert states(router) == [s for s in before["pf"]["states"] if s["direction"] == "in"]
    # tailscaled's next states get the rule's mapping: one outside port, whatever the peer.
    traffic(router)
    assert len(ports(router)) == len(PEERS) and len(set(ports(router))) == 1

    calls = len(requests(router))
    again = run(PLAYBOOK, direct(router))
    expect(again, "opnsense", changed=0, note="nothing to change")
    assert f"The router keeps the rule for direct tailnet connections: {RULE}." in again[2], again[2][-3000:]
    # The state table is searched, a POST; nothing is written or dropped.
    posted = [c for c in requests(router)[calls:] if c[1] == "POST" and not c[2].endswith("/query_states")]
    assert posted == [] and snat(router)["applies"] == 1 and "dropped" not in again[2]
    expect(run(PLAYBOOK, direct(router), check=True), "opnsense", changed=0, note="dry run after")

    change(router, source_port="41642", **{"endpoint-independent": "0"})
    drifted = run(PLAYBOOK, direct(router))
    expect(drifted, "opnsense", changed=True, note="drift set back")
    assert f"Set the rule for direct tailnet connections back: {RULE}." in drifted[2], drifted[2][-3000:]
    assert "set back source_port: 41642 → 41641, endpoint-independent: 0 → 1" in drifted[2], drifted[2][-3000:]
    assert "-rule source_port: 41642" in drifted[2] and "+rule source_port: 41641" in drifted[2]
    (rule,) = ours(router)
    assert {k: rule[k] for k in WANTED} == WANTED and snat(router)["loaded"]["rules"][-1] == rule
    # The states made while the rule held were dropped too: each held the mapping from before the change.
    assert dropped in drifted[2] and ports(router) == [], drifted[2][-3000:]
    expect(run(PLAYBOOK, direct(router)), "opnsense", changed=0, note="set back once")

    change(router, enabled="0")
    enabled = run(PLAYBOOK, direct(router), args=["--tags", "opnsense_nat"])
    expect(enabled, "opnsense", changed=True, note="turned on again")
    assert "set back enabled: 0 → 1" in enabled[2] and ours(router)[0]["enabled"] == "1"
    # The rule made by hand was never touched, and nothing was ever deleted.
    assert next(r for r in snat(router)["rules"] if r["description"] == "made by hand") == next(
        r for r in before["snat"]["rules"] if r["description"] == "made by hand"
    )
    assert not any(p.startswith("del_rule") for p in nat_writes(router))
    for result in (dry, first, again, drifted, enabled):
        no_secret(result[2])


def test_turned_off_the_rule_is_turned_off_and_kept(router):
    """Turned off by the setting, the role's rule is turned off and applied, kept and never deleted, the mode left
    Hybrid. Tailscale off on the Proxmox host takes the same path, from no node named (opnsense_tailscale_address, a
    policy test)."""
    expect(run(PLAYBOOK, direct(router)), "opnsense", changed=True, note="the rule added")
    (rule,) = ours(router)
    traffic(router)
    assert len(set(ports(router))) == 1
    turned_off = {"opnsense_tailscale_direct": False}

    dry = run(PLAYBOOK, direct(router, **turned_off), check=True)
    expect(dry, "opnsense", note="dry run")
    assert "Direct tailnet connections are off" in dry[2] and "would turn the role's rule off" in dry[2], dry[2][-3000:]
    assert ours(router) == [rule]

    off = run(PLAYBOOK, direct(router, **turned_off))
    expect(off, "opnsense", changed=True, note="turned off")
    said = "turned the role's rule off; the tailnet relays when peers cannot connect directly."
    assert said in off[2], off[2][-3000:]
    assert nat_writes(router)[-2:] == ["toggle_rule/0", "apply"], nat_writes(router)
    (kept,) = ours(router)
    assert kept == rule | {"enabled": "0"} and snat(router)["loaded"]["rules"] == []
    # The mode stays Hybrid, which with no rule of its own generates what Automatic does.
    assert snat(router)["mode"] == "hybrid"
    # The states held the rule's mapping: dropped, and the next ones get a port each again.
    assert f"dropped the 6 states from {INSIDE}, which held the mapping from before the change" in off[2], off[2]
    assert ports(router) == [] and len(drops(router)) == len(PEERS)
    traffic(router)
    assert len(set(ports(router))) == len(PEERS)

    calls = len(requests(router))
    again = run(PLAYBOOK, direct(router, **turned_off))
    expect(again, "opnsense", changed=0, note="off already")
    assert "the role's rule is off." in again[2], again[2][-3000:]
    assert not any(p.startswith("del_rule") for p in nat_writes(router))
    # Off and unchanged, no state is read.
    assert not any(p.startswith(fake_opnsense.STATES) for _, _, p in requests(router)[calls:])


def test_turned_off_by_a_key_that_may_not_read_the_states_leaves_them(router):
    """Turned off, the stage needs no privilege of its own: a key without "Diagnostics: Show States" turns the rule
    off and leaves the states, saying so, never a failure."""
    expect(run(PLAYBOOK, direct(router), args=NAT), "opnsense", changed=True, note="the rule added")
    traffic(router)
    held = states(router)
    state = read(router["state"])
    state["privileges"]["page-diagnostics-showstates"]["users"] = []
    write(router["state"], state)
    off = run(PLAYBOOK, direct(router, opnsense_tailscale_direct=False), args=NAT)
    expect(off, "opnsense", changed=True, note="turned off")
    assert "turned the role's rule off" in off[2] and [r["enabled"] for r in ours(router)] == ["0"], off[2][-3000:]
    said = f"left the states from {INSIDE} as they are, since the API user may not read the firewall's states"
    assert said in off[2] and states(router) == held and drops(router) == [], off[2][-3000:]


@pytest.mark.parametrize(
    ("privilege", "name"),
    [
        ("page-filter-snat-api", "Firewall: NAT: Source NAT"),
        ("page-diagnostics-showstates", "Diagnostics: Show States"),
    ],
)
def test_a_missing_privilege_stops_a_run_that_needs_it(router, privilege, name):
    """The privileges' stage counts the NAT stage while it is on: a key without "Firewall: NAT: Source NAT" or
    "Diagnostics: Show States" stops the run before anything is written. (Its grant is the DHCP privileges' test's
    path.)"""
    traffic(router)
    state = read(router["state"])
    state["privileges"][privilege]["users"] = []
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, direct(router))
    assert rc != 0 and f"The role's API user lacks {name}, which this run needs." in out, out
    assert snat(router)["rules"] == [] and nat_writes(router) == [] and drops(router) == []


def test_an_untested_series_is_refused_while_on_and_left_unread_while_off(router):
    write(router["state"], fake_opnsense.initial_state(version="26.10.1"))
    rc, _, out = run(PLAYBOOK, direct(router), args=["--tags", "opnsense_nat"])
    assert rc != 0 and "the role changes the router's NAT only on a series it was tested on" in out, out[-3000:]
    off = run(PLAYBOOK, router_vars(router), args=["--tags", "opnsense_nat"])
    expect(off, "opnsense", changed=0, note="off on an untested series")
    assert "the router runs a series the role was not tested on (26.10), so its NAT is not read." in off[2]
    # The one source NAT request is the privileges' check, in the run that was on: no rule was read or written.
    assert [p for _, _, p in requests(router) if p.startswith(fake_opnsense.SNAT)] == [fake_opnsense.SNAT + "get"]


def test_a_run_cut_off_before_applying_is_applied_by_the_next(router):
    """A run cut off between saving and applying leaves its record, which names the backup it took before the change.
    The next run applies what it saved and, when the router then stops answering, names that backup as the undo,
    never one of its own, which would hold the change; the run after that, its dry run said, applies it again, takes no
    backup, names the same undo and deletes the record."""
    state = read(router["state"])
    state["drop_after"] = fake_opnsense.SNAT + "set"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, direct(router), args=NAT)
    assert rc != 0, out[-3000:]
    assert snat(router)["mode"] == "hybrid" and len(ours(router)) == 1 and snat(router)["loaded"]["rules"] == []
    assert (router["backups"] / "nat.json").exists()
    (taken,) = stored(router)
    assert MARKER not in opened(router["backups"] / taken)

    state = read(router["state"])
    state["drop_after"], state["dropping"] = fake_opnsense.SNAT + "apply", False
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, direct(router), args=NAT)
    assert rc != 0 and "The router applied the change, but no longer answers through its API" in out, out[-3000:]
    said = "restore the backup the run that was cut off took first (just deploy router -e opnsense_restore="
    assert said + taken + ")" in out and stored(router) == [taken], out[-3000:]
    state = read(router["state"])
    state["drop_after"], state["dropping"] = "", False
    write(router["state"], state)

    dry = run(PLAYBOOK, direct(router), check=True, args=NAT)
    expect(dry, "opnsense", changed=True, note="dry run")
    assert "would apply what an earlier run saved and was cut off before applying" in dry[2], dry[2][-3000:]
    resumed = run(PLAYBOOK, direct(router), args=NAT)
    expect(resumed, "opnsense", changed=True, note="applied")
    assert "applied what an earlier run saved and was cut off before applying" in resumed[2], resumed[2][-3000:]
    # Its undo is the backup the cut-off run took before it wrote anything, and it takes none of its own.
    undo = f"the undo, the backup the run that was cut off took first: just deploy router -e opnsense_restore={taken}"
    assert undo in resumed[2] and stored(router) == [taken], resumed[2][-3000:]
    assert [r["description"] for r in snat(router)["loaded"]["rules"]] == [MARKER]
    assert not (router["backups"] / "nat.json").exists()
    expect(run(PLAYBOOK, direct(router), args=NAT), "opnsense", changed=0, note="after")


def test_a_restore_after_a_failed_change_leaves_nothing_to_apply(router):
    """A change that does not read back as written (a model leaving Endpoint Independent out of the write, as a release
    without the field would) fails with the fields that differ, naming as its undo the backup the stage took first,
    which holds the router without the rule, and leaves the stage's record. That backup's restore, the stage on, leaves
    the NAT as the backup has it, so that a restore stays the undo, and removes the record with the others: the next
    run, direct connections off, changes nothing."""
    state = read(router["state"])
    state["snat"]["ignores"] = ["endpoint-independent"]
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, direct(router))
    said = "The router applied the change, but reads back outbound NAT mode hybrid and 1 rule(s) of the role's; its "
    assert rc != 0 and said + "rule differs (endpoint-independent: 0 → 1), not what was written." in out, out[-3000:]
    assert (router["backups"] / "nat.json").exists()
    undo = next(name for name in stored(router) if f"just deploy router -e opnsense_restore={name})" in out)
    assert MARKER not in opened(router["backups"] / undo)
    traffic(router)
    calls = len(requests(router))
    restored = run(PLAYBOOK, direct(router, opnsense_restore=undo))
    expect(restored, "opnsense", changed=True, note="the undo")
    assert "This run restored the router, so it leaves its NAT as the backup has it." in restored[2]
    # Its reboot started pf with no state, and the stage reads none.
    assert states(router) == [] and not any(p.startswith(fake_opnsense.STATES) for _, _, p in requests(router)[calls:])
    assert ours(router) == [] and snat(router)["mode"] == "automatic" and snat(router)["loaded"]["rules"] == []
    assert not (router["backups"] / "nat.json").exists()

    off = {"opnsense_tailscale_direct": False}
    applies, calls = snat(router)["applies"], len(requests(router))
    after = run(PLAYBOOK, direct(router, **off))
    expect(after, "opnsense", changed=0, note="nothing left after the undo")
    assert [c for c in requests(router)[calls:] if c[1] == "POST"] == [] and snat(router)["applies"] == applies


def test_a_record_the_run_cannot_act_on_is_not_said_to_be_applied(router):
    """A cut-off run leaves its record; the next, with Tailscale off and a key that may not read source NAT, cannot
    apply it: it says it left it, never that it applied it, and the record stays for a run that can. Turned off, the
    stage needs no privilege of its own, so the key's is only reported, never a failure."""
    state = read(router["state"])
    state["drop_after"] = fake_opnsense.SNAT + "set"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, direct(router), args=NAT)
    assert rc != 0 and (router["backups"] / "nat.json").exists(), out[-3000:]
    state = read(router["state"])
    state["drop_after"], state["dropping"] = "", False
    state["privileges"]["page-filter-snat-api"]["users"] = []
    write(router["state"], state)
    applies = snat(router)["applies"]

    for check in (True, False):
        off = run(PLAYBOOK, router_vars(router), check=check, args=NAT)
        assert off[0] == 0, off[2][-3000:]
        said = re.search(r"\b(applied|would apply) what an earlier run saved", off[2])
        assert not said and snat(router)["applies"] == applies, off[2][-3000:]
        left = "left unapplied what an earlier run saved and was cut off before applying (its record, "
        assert left in off[2] and "), since the API user may not read source NAT" in off[2], off[2][-3000:]
        gist = "No Tailscale node is named (opnsense_tailscale_address: Tailscale is off on the Proxmox host): the "
        assert gist + "API user may not read source NAT, so the role keeps no rule there." in off[2], off[2][-3000:]
    assert (router["backups"] / "nat.json").exists()


def test_states_made_before_the_rule_are_dropped_once(router):
    """The home router on 2026-12-31, after the stage as merged: the rule added, Hybrid set and pf reloaded, while
    the six states tailscaled had made before it kept a port each, refreshed every few seconds so they never expire.
    A run with nothing else to change drops those six by their ids, its dry run saying so and dropping none, and
    touches no other state: the LAN's side of each, the host's TCP (DERP and control, the owner's remote access),
    another node's port, a state out another interface, and one that names no interface, which it reports. No backup
    is taken, since no configuration changes. tailscaled's next states share one outside port, and the next run, and
    its dry run, change nothing."""
    traffic(router)
    state = read(router["state"])
    stale = [s["id"] for s in state["pf"]["states"] if s["direction"] == "out"]
    route = f"{fake_opnsense.WAN_GATEWAY}@{fake_opnsense.DEVICES['wan']}"
    wan = fake_opnsense.WAN_ADDRESS
    untouched = [
        fake_opnsense.pf_state("tcp", "out", f"{HOST}:51000", f"{wan}:40100", "198.51.100.200:443", route=route),
        fake_opnsense.pf_state("udp", "out", "192.0.2.11:41641", f"{wan}:40101", PEERS[0], route=route),
        fake_opnsense.pf_state(
            "udp", "out", INSIDE, "192.0.2.201:40102", "198.51.100.9:41641", route="192.0.2.200@wg0"
        ),
    ]
    unplaced = fake_opnsense.pf_state("udp", "out", INSIDE, f"{wan}:40103", "198.51.100.10:41641")
    state["pf"]["states"] += [*untouched, unplaced]
    state["snat"]["rules"].append(fake_opnsense.snat_rule(**WANTED))
    state["snat"]["mode"] = "hybrid"
    state["snat"]["loaded"] = fake_opnsense.snat_loaded(state)
    write(router["state"], fake_opnsense.save_revision(state, "/api/firewall/source_nat/add_rule made changes"))
    before, applies, backups = states(router), snat(router)["applies"], stored(router)
    assert len(stale) == len(PEERS) and len(set(ports(router))) == len(PEERS) + 2

    dry = run(PLAYBOOK, direct(router), check=True, args=NAT)
    expect(dry, "opnsense", changed=True, note="dry run")
    said = f"would drop 6 states from {INSIDE} made before the rule: they map to 6 outside ports, where Endpoint"
    assert said in dry[2] and f"The router keeps the rule for direct tailnet connections: {RULE}." in dry[2], dry[2]
    left = f"left 1 state from {INSIDE} that names no interface, neither bound to one nor routed out of one"
    assert left in dry[2], dry[2][-3000:]
    assert states(router) == before and drops(router) == []

    first = run(PLAYBOOK, direct(router), args=NAT)
    expect(first, "opnsense", changed=True, note="the states dropped")
    said = (
        f"dropped 6 states from {INSIDE} made before the rule: they map to 6 outside ports, where Endpoint Independent"
    )
    assert said in first[2] and left in first[2], first[2][-3000:]
    assert sorted(drops(router)) == sorted(stale)
    assert states(router) == [s for s in before if s["id"] not in stale]
    # Nothing written, applied or backed up: no configuration changed.
    assert nat_writes(router) == [] and snat(router)["applies"] == applies and stored(router) == backups

    traffic(router)
    mine = [p for p in ports(router) if p not in ("40102", "40103")]
    assert len(mine) == len(PEERS) and len(set(mine)) == 1
    again = run(PLAYBOOK, direct(router), args=NAT)
    expect(again, "opnsense", changed=0, note="nothing left to drop")
    assert len(drops(router)) == 6 and "dropped" not in again[2], again[2][-3000:]
    expect(run(PLAYBOOK, direct(router), check=True, args=NAT), "opnsense", changed=0, note="dry run after")
    for result in (dry, first, again):
        no_secret(result[2])
