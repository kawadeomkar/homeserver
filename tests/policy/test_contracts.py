"""What just contracts may ask the machines, and what may leave them (roles/contracts/README.md).

- Every read on the list has a form that only reads, names roles that exist, and is one the roles' code really makes.
- A key that is data never becomes part of a path: an answer full of interface names, serials, datasets, VM ids,
  addresses, MACs and tailnet names, crafted here, gives shapes and differences with none of them. This repository is
  public, and what just contracts prints is what an issue or a pull request would quote.
- What just contracts prints names no key the fake does not have, whatever the machine answers.
"""

import importlib
import json
import re
from pathlib import Path

import ansible.module_utils

ROOT = Path(__file__).resolve().parents[2]
for _utils in sorted(ROOT.glob("roles/*/module_utils")):
    if str(_utils) not in ansible.module_utils.__path__:
        ansible.module_utils.__path__.append(str(_utils))

reads = importlib.import_module("ansible.module_utils.contract_reads")
shapes = importlib.import_module("ansible.module_utils.contract_shape")

# A method of TrueNAS's that only reads: its queries, configurations and states, never a verb.
NAS_READS = re.compile(
    r"[a-z_.]+\.(query|config|details|temperatures|list|info|version|ready|me|get_nfs[34]_clients"
    r"|websocket_interface|has_pending_changes|checkin_waiting)"
)
# OPNsense's actions that only read, whatever the controller.
ROUTER_READS = re.compile(r"/api/[a-z_]+/[a-z_]+/(info|running|status|get|search\w*|backups/this|system_\w+)")


def built(*parts, sep=""):
    """An identifier put together here: gitleaks flags a MAC, an address or a tailnet name written out."""
    return sep.join(parts)


MAC = built("02", "ab", "cd", "00", "11", "22", sep=":")
SERIAL = built("S5GX", "NX0T", "123456")
TAILNET = built("nas", "tail1a2b3c", "ts", "net", sep=".")
ADDRESS = "192.0.2.77"
# Keys that are data by their form alone, each in a mapping whose other key looks like any field's.
BY_FORM = [
    *["eno1", "enp5s0f0", "ens18", "eth0", "wlp3s0", "vmbr0", "tap300i0", "igb0", "vtnet1", "tailscale0"],
    *["nvme0n1", "sda", "sdb1", "ada0", SERIAL, "WD-WX11A1234567"],
    *["300", "0000:00:02.0", "persistent/nextcloud", "/mnt/persistent", "laptop.example.com", TAILNET, MAC, ADDRESS],
    *["2001:db8::7", "someone@example.com", "tag:homeserver", "8a1c5d2e-0000-4000-8000-00000000c0de", "a name"],
]
# Names that look like a field's, which only a declared mapping makes data.
BY_DECLARATION = ["persistent", "owners-laptop", "living_room"]


def test_every_read_only_reads():
    assert set(reads.READS) == set(reads.SYSTEMS) == {"nas", "proxmox", "router", "tailnet", "cluster"}
    for one in reads.READS["nas"]:
        assert NAS_READS.fullmatch(one["ask"][0]), one
    for one in reads.READS["proxmox"]:
        if "agent" in one:
            assert one["agent"] in ("get-osinfo", "get-fsinfo", "network-get-interfaces"), one
        else:
            # The verb is contract_reads' own, pvesh get; the path is a listing's, with no parameter hidden in it.
            assert re.fullmatch(r"(/[a-z]+|/\{(node|vmid|storage)\})+", one["ask"]), one
            assert one.get("options", [])[::2] == [o for o in one.get("options", []) if o.startswith("--")], one
    for one in reads.READS["router"]:
        assert ROUTER_READS.fullmatch(one["ask"]), one
    assert [one["ask"] for one in reads.READS["tailnet"]] == ["/tailnet/-/acl", "/tailnet/-/settings"]
    # Never the machine configuration, nor any resource that holds a key of the cluster.
    asked = {one["ask"] for one in reads.READS["cluster"]}
    assert asked == {"extensions", "unattendedinstallstatuses", "volumestatus"}


def test_the_code_that_asks_has_no_verb_but_the_reading_ones():
    """The list is asked with these alone: pvesh get, qm guest cmd, talosctl get, the clients' call and get, and one
    POST, urllib's for Tailscale's token, whose scope only reads the policy."""
    source = (ROOT / "roles" / "contracts" / "module_utils" / "contract_reads.py").read_text()
    assert set(re.findall(r"client\.(\w+)\(", source)) == {"call", "get"}
    assert set(re.findall(r'\[\s*"(pvesh|qm|talosctl|hostname)", "([\w-]+)"', source)) == {
        ("pvesh", "get"),
        ("qm", "guest"),
        ("talosctl", "--talosconfig"),
        ("hostname", "-s"),
    }
    assert '"-n", node, "get", one["ask"]' in source and '"scope": "policy_file:read"' in source
    assert source.count("data=") == 1 and "method=" not in source


def test_each_read_is_one_its_roles_make():
    """The roles a read names exist, and one of them holds what is asked: a read no role makes any more is dropped."""
    text = {}
    for role in ROOT.glob("roles/*"):
        files = [p for p in role.rglob("*") if p.suffix in (".py", ".yml") and p.is_file()]
        text[role.name] = "\n".join(p.read_text() for p in files)
    missing = []
    for system, listed in reads.READS.items():
        for one in listed:
            for role in one["by"]:
                assert role in text, f"{one['name']}: no role {role}"
            made = "".join(text[role] for role in {*one["by"], "truenas" if system == "nas" else one["by"][0]})
            made += text["opnsense"] if system == "router" else ""
            if system == "nas":
                # A module that takes a namespace asks <namespace>.query or .config.
                method = one["ask"][0]
                wanted = [method, f"namespace: {method.rpartition('.')[0]}\n"]
            elif system == "proxmox" and "agent" not in one:
                wanted = ["/" + re.findall(r"/([a-z]+)", one["ask"])[-1]]
            elif system == "router":
                wanted = [one["ask"], '"' + one["ask"].rpartition("/")[2] + '"']
            else:
                wanted = [one.get("agent", one["ask"]).removeprefix("get-")]
            if not any(part in made for part in wanted):
                missing.append(f"{system}: {one['name']}: not in {', '.join(one['by'])}")
    assert missing == []


def test_no_key_that_is_data_reaches_a_path():
    entry = {"status": "ONLINE", "mtu": 1500}
    crafted = {
        "by_form": [{key: entry} for key in BY_FORM],
        "beside_a_plain_name": [{key: entry, "lan": entry} for key in BY_FORM],
        "declared": {key: entry for key in BY_DECLARATION},
        "values": [*BY_FORM, *BY_DECLARATION],
    }
    found = shapes.shape(crafted, maps=["declared"], enums={"values[]": []})
    said = json.dumps(found)
    for name in [*BY_FORM, *BY_DECLARATION]:
        assert name not in {part for path in found for part in path.replace("[]", "").split(".")}, name
    # The values too, but for an enumeration's plain words, which is what naming one asks for.
    for name in [MAC, SERIAL, TAILNET, ADDRESS, "someone@example.com", "persistent/nextcloud"]:
        assert name not in said, name
    under = ["by_form[]", "beside_a_plain_name[]", "declared"]
    assert {path for path in found if path.endswith(".mtu")} == {f"{path}.<key>.mtu" for path in under}


def test_a_field_the_apis_have_is_not_taken_for_data():
    fields = [
        *["id", "name", "vdev", "vdev_type", "md5", "mdns", "sha256", "ipv4_dhcp", "ipv4gateway", "nameserver1"],
        *["v4_krb", "scsi0", "net0", "ide2", "efidisk0", "hostpci0", "virtio0", "boot-info", "enable_smb1"],
        *["lifetime_value", "maproot_user", "x_y-z", "nfs3", "tier", "used_bytes", "swap", "ksm", "da"],
    ]
    assert [field for field in fields if shapes.is_data_key(field)] == []


def test_a_difference_never_names_a_key_the_fake_lacks():
    """The machine's own keys, declared or not, are never said, only the fake's: the rule that holds when a release
    adds a mapping no one declared."""
    fake = shapes.shape({"pools": [{"name": "a", "state": {"ok": True}}]})
    own = {name: {"ok": 1} for name in BY_DECLARATION}
    machine = shapes.shape({"pools": [{"name": 1, "state": {**own, "new": own}, **own}], **own})
    found = json.dumps(shapes.differences(fake, machine))
    assert "pools[].name" in found and "pools[].state.ok" in found
    assert not [name for name in [*BY_DECLARATION, "new"] if name in found]
