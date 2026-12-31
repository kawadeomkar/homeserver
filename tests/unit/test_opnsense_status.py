"""Unit tests for roles/opnsense's status read (library/opnsense_status.py), which just status makes: how it reads the
router's answers, what a refused privilege or a failed read leaves, and that it returns no MAC. The answers come from
fake_opnsense.py's own builders, written from 26.7's controllers; the integration tests (tests/integration/
test_status.py) run the read against the fake router itself.
"""

import importlib.util
import json
import sys
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles" / "opnsense"
sys.path.insert(0, str(ROOT / "tests" / "integration"))
import fake_opnsense  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


api = load("ansible.module_utils.opnsense_api", ROLE / "module_utils" / "opnsense_api.py")
status = load("opnsense_status", ROLE / "library" / "opnsense_status.py")
privileges = load("opnsense_privileges", ROLE / "library" / "opnsense_privileges.py")
load("ansible.module_utils.opnsense_crypt", ROLE / "module_utils" / "opnsense_crypt.py")
load("ansible.module_utils.opnsense_record", ROLE / "module_utils" / "opnsense_record.py")
backup_module = load("opnsense_backup_for_status", ROLE / "library" / "opnsense_backup.py")
backup_filters = load("opnsense_backup_filters", ROLE / "filter_plugins" / "opnsense.py")

NOW = 1767006000  # 2026-12-29 11:00:00 UTC


def mac(number):
    """A locally administered MAC, built here because gitleaks flags a MAC written out in any tracked file."""
    return ":".join(["02", "00", "00", "00", "00", f"{number:02x}"])


def http_date(seconds):
    return format_datetime(datetime.fromtimestamp(seconds, UTC), usegmt=True)


class ScriptedApi:
    """Answers each path from `answers`: a dict for a 200, an int for that status, an exception to raise. Keeps
    `answered` as opnsense_status's Reader does, and every path asked."""

    def __init__(self, answers, date=NOW):
        self.answers = answers
        self.date = date
        self.asked = []
        self.answered = None

    def get(self, path):
        self.asked.append(path)
        answer = self.answers.get(path, 404)
        if isinstance(answer, Exception):
            raise answer
        code = answer if isinstance(answer, int) else 200
        self.answered = {"status": code, "date": http_date(self.date), "read_at": self.date + 0.25}
        if code in (401, 403):
            raise api.OPNsenseAuthError(f"GET {path}: the router answered {code}")
        if code >= 400:
            raise api.OPNsenseError(f"GET {path}: the router answered {code}")
        return answer


def router(**status):
    """A fake router's state, with `status` (fake_opnsense.STATUS's keys) over its defaults."""
    state = fake_opnsense.initial_state()
    state["status"] = status
    return state


def answers(state, now=NOW):
    """Every GET the status read makes, answered as the fake router answers it at `now`."""
    found = {path: fake_opnsense.system_answer(state, path) for path in SYSTEM}
    found["/api/diagnostics/system/system_time"] |= {"datetime": fake_opnsense.router_time(state, now)}
    return found | {
        "/api/core/firmware/info": fake_opnsense.firmware_info(state),
        "/api/unbound/service/status": {"status": "running", "widget": {}},
        "/api/dnsmasq/service/status": {"status": "running", "widget": {}},
        "/api/dnsmasq/leases/search": {"rows": [], "rowCount": 0, "total": 0, "current": 1},
        "/api/core/backup/backups/this": fake_opnsense.backups(state),
    }


SYSTEM = [f"/api/diagnostics/system/system_{name}" for name in ("time", "resources", "disk")]


# ------------------------------------------------------------------------------------- the router's words ---
@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("12 days, 01:02:03", 12 * 86400 + 3723),
        ("1 day, 00:00:01", 86401),
        ("05:06:07", 5 * 3600 + 367),
        # The word comes through gettext: a router in another language still reads.
        ("12 Tage, 01:02:03", 12 * 86400 + 3723),
        ("N/A", None),
        ("", None),
        (None, None),
    ],
)
def test_the_uptime_is_read_in_any_language(text, seconds):
    assert status.uptime(text) == seconds


def test_the_fakes_uptime_reads_back():
    for seconds in (59, 3600, 86399, 86400, 2 * 86400 + 1):
        assert status.uptime(fake_opnsense.uptime_text(seconds)) == seconds


@pytest.mark.parametrize(
    ("text", "load"),
    [("0.21, 0.18, 0.12", [0.21, 0.18, 0.12]), ("N/A", None), ("1, 2", None), ("", None), (None, None)],
)
def test_the_load_averages_are_read(text, load):
    assert status.load(text) == load


@pytest.mark.parametrize(
    "text",
    [
        "Tue Dec 29 11:00:00 CET 2026",  # PHP's date("D M j G:i:s T Y")
        "Tue Dec 29 11:00:00 +01 2026",  # a zone without an abbreviation
    ],
)
def test_a_routers_stamp_is_read_without_its_zone(text):
    assert status.stamp(text) == datetime(2026, 12, 29, 11, 0, 0)


def test_date_1s_padded_day_and_hour_are_read():
    assert status.stamp("Wed Dec  9 08:05:01 CET 2026") == datetime(2026, 12, 9, 8, 5, 1)
    assert status.stamp("Wed Dec 9 8:05:01 CET 2026") == datetime(2026, 12, 9, 8, 5, 1)


@pytest.mark.parametrize("text", ["", "unknown", "Tue Foo 29 11:00:00 CET 2026", "2026-12-29T11:00:00", None])
def test_anything_else_is_no_stamp(text):
    assert status.stamp(text) is None


@pytest.mark.parametrize(("zone", "offset"), [(3600, 3600), (-5 * 3600, -5 * 3600), (0, 0), (20700, 20700)])
def test_the_routers_offset_comes_from_its_local_time_and_date_header(zone, offset):
    state = router(offset=zone)
    local = fake_opnsense.router_time(state, NOW)
    # The Date header of the same answer may be a few seconds on.
    assert status.offset(local, http_date(NOW + 4)) == offset


def test_no_offset_without_both_clocks():
    assert status.offset("", http_date(NOW)) is None
    assert status.offset("Tue Dec 29 11:00:00 CET 2026", "") is None
    assert status.offset("Tue Dec 29 11:00:00 CET 2026", "not a date") is None


# -------------------------------------------------------------------------------------------- the updates ---
def test_a_router_that_never_checked_says_so():
    state = router(latest="26.7.9")
    assert status.updates(fake_opnsense.firmware_info(state)["product"], 3600) == {"checked": False, "latest": "26.7.9"}


def test_the_last_check_is_counted_as_the_routers_page_counts_it():
    state = router()
    check = fake_opnsense.update_check(state, NOW - 86400, packages=["php83", "unbound"])
    # A name in two lists counts once, as statusAction's sorted list keeps one entry per name.
    check["reinstall_packages"] = [{"name": "unbound", "version": "1.24.1", "repository": "OPNsense"}]
    check["new_packages"] = [{"name": "py311-dnspython", "version": "2.7", "repository": "OPNsense"}]
    found = status.updates({"product_check": check, "product_latest": "26.7.9"}, 3600)
    assert found == {
        "checked": True,
        "connection": "ok",
        "packages": 3,
        "sets": 0,
        "needs_reboot": False,
        "major": "",
        "latest": "26.7.9",
        "last_check": datetime.fromtimestamp(NOW - 86400, UTC).isoformat(),
    }


def test_a_set_upgrade_needs_a_reboot_and_a_major_release_is_named():
    state = router()
    check = fake_opnsense.update_check(state, NOW, sets=["base", "kernel"], major="27.1")
    found = status.updates({"product_check": check}, 3600)
    assert (found["packages"], found["sets"], found["needs_reboot"], found["major"]) == (0, 2, True, "27.1")


def test_a_failed_check_keeps_the_mirrors_answer():
    check = fake_opnsense.update_check(router(), NOW, connection="unresolved")
    assert status.updates({"product_check": check}, 0)["connection"] == "unresolved"


def test_the_last_check_has_no_time_without_the_routers_offset():
    check = fake_opnsense.update_check(router(), NOW)
    assert status.updates({"product_check": check}, None)["last_check"] == ""


# -------------------------------------------------------------------------------- memory and file systems ---
def test_memory_and_the_file_systems_that_can_fill():
    state = router()
    assert status.memory(fake_opnsense.system_answer(state, SYSTEM[1])) == {"total": 8 * 2**30, "used": 2 * 2**30}
    found = status.disks(fake_opnsense.system_answer(state, SYSTEM[2]))
    assert found == [
        {"mountpoint": "/", "type": "zfs", "used": 3 * 2**30, "available": 97 * 2**30},
        {"mountpoint": "/tmp", "type": "tmpfs", "used": 2**20, "available": 2**30},
    ]
    # The device names never come back.
    assert "device" not in json.dumps(found)


def test_memory_the_router_could_not_read_is_none():
    assert status.memory({"memory": {"used": "N/A"}}) is None
    assert status.memory({}) is None
    assert status.disks({}) == []


# --------------------------------------------------------------------------------------------- the leases ---
def test_each_reserved_machines_leases_by_its_mac_and_no_mac_returned():
    reserved = [
        {"name": "homeserver-cp-1", "mac": mac(1).upper(), "address": "192.0.2.30"},
        {"name": "homeserver-worker-1", "mac": mac(2), "address": "192.0.2.31"},
        {"name": "homeassistant", "mac": mac(3), "address": ""},
        {"name": "truenas", "mac": mac(4), "address": "192.0.2.10"},
    ]
    rows = [
        {"address": "192.0.2.30", "hwaddr": mac(1), "expire": NOW + 600},
        # The worker leased another address, and its own went to a machine the router does not know.
        {"address": "192.0.2.117", "hwaddr": mac(2), "expire": NOW + 900},
        {"address": "192.0.2.31", "hwaddr": mac(9), "expire": NOW + 900},
        {"address": "192.0.2.120", "hwaddr": mac(3), "expire": 0},
        # An IPv6 lease is no address the router reserves.
        {"address": "2001:db8::30", "hwaddr": mac(1), "expire": NOW + 600},
    ]
    found = status.leases(rows, reserved)
    assert found == [
        {
            "name": "homeserver-cp-1",
            "address": "192.0.2.30",
            "leased": [{"address": "192.0.2.30", "expire": NOW + 600}],
            "taken": False,
        },
        {
            "name": "homeserver-worker-1",
            "address": "192.0.2.31",
            "leased": [{"address": "192.0.2.117", "expire": NOW + 900}],
            "taken": True,
        },
        {"name": "homeassistant", "address": "", "leased": [{"address": "192.0.2.120", "expire": 0}], "taken": False},
        {"name": "truenas", "address": "192.0.2.10", "leased": [], "taken": False},
    ]
    assert all(mac(n) not in json.dumps(found) for n in range(10))


def test_the_fakes_leases_are_read():
    state = router()
    state["dnsmasq"]["ranges"] = [{"start_addr": "192.0.2.100", "end_addr": "192.0.2.199"}]
    state["dnsmasq"]["hosts"] = [{"host": "homeserver-cp-1", "ip": "192.0.2.30", "hwaddr": mac(1)}]
    state["dnsmasq"]["clients"] = [mac(1), mac(3)]
    reserved = [{"name": "homeserver-cp-1", "mac": mac(1), "address": "192.0.2.30"}]
    reserved += [{"name": "homeassistant", "mac": mac(3), "address": ""}]
    found = status.leases(fake_opnsense.dnsmasq_leases(state), reserved)
    assert [[lease["address"] for lease in m["leased"]] for m in found] == [["192.0.2.30"], ["192.0.2.100"]]


# -------------------------------------------------------------------------------------------- the backups ---
NAMES = [
    "config-1767000000.1234.xml",
    "config-1767000000.1234_5.xml",
    "config-1767000000.1234_10.xml",
    "config-1767000100.xml",
    "config-1766990000.99.xml",
]


def test_the_backups_are_ordered_as_the_backup_stage_and_the_restore_order_them():
    by_status = sorted(NAMES, key=status.order)
    assert by_status == sorted(NAMES, key=backup_module.order)
    assert by_status == backup_filters.backups(NAMES)
    assert status.order("config.xml") is None and status.order("config-1767000000.xml.tmp") is None


def test_the_newest_revision_against_the_newest_backup(tmp_path):
    for name in [*NAMES[:3], "notes.txt"]:
        (tmp_path / name).write_text("")
    history = {"items": [{"id": "config-1767000100.xml"}, {"id": "config-1767000000.1234_10.xml"}]}
    assert status.backup(history, str(tmp_path)) == {
        "router": {"id": "config-1767000100.xml", "time": 1767000100.0},
        "stored": {"id": "config-1767000000.1234_10.xml", "time": 1767000000.1234, "in_history": True},
    }


def test_a_newest_backup_the_routers_history_lacks_is_what_the_backup_stage_calls_diverged(tmp_path):
    """Restored or reinstalled by hand, or more revisions made than the router keeps: the backup stage refuses such a
    router, and the read says so for the report to name what that stage names."""
    (tmp_path / "config-1767000000.1234.xml").write_text("")
    history = {"items": [{"id": "config-1767000500.xml"}, {"id": "config-1767000400.xml"}]}
    found = status.backup(history, str(tmp_path))
    assert found["stored"] == {"id": "config-1767000000.1234.xml", "time": 1767000000.1234, "in_history": False}
    ids = {item["id"] for item in history["items"]}
    assert backup_module.decide(ids, found["router"]["id"], found["stored"]["id"], False) == "diverged"


def test_no_backup_stored_yet(tmp_path):
    history = {"items": [{"id": "config-1767000100.xml"}]}
    assert status.backup(history, str(tmp_path / "missing"))["stored"] is None
    assert status.backup({"items": []}, str(tmp_path)) is None


# ---------------------------------------------------------------------------------------------- the reads ---
def test_everything_is_read_with_gets_and_nothing_else():
    state = router(product_check=None)
    state["status"]["product_check"] = fake_opnsense.update_check(state, NOW - 3600, packages=["unbound"])
    scripted = ScriptedApi(answers(state))
    found = status.gather(scripted, dhcp=True, reserved=[], backup_dir="")
    assert scripted.asked == [
        "/api/core/firmware/info",
        *SYSTEM,
        "/api/unbound/service/status",
        "/api/dnsmasq/service/status",
        "/api/dnsmasq/leases/search",
    ]
    assert found["version"] == fake_opnsense.RELEASE and found["release"] == "26.7.8" and found["series"] == "26.7"
    assert found["plugins"] == ["os-isc-dhcp"]
    assert found["updates"]["packages"] == 1
    assert found["updates"]["last_check"] == datetime.fromtimestamp(NOW - 3600, UTC).isoformat()
    assert found["system"] == {
        "uptime": 12 * 86400 + 3723,
        "load": [0.21, 0.18, 0.12],
        "memory": {"total": 8 * 2**30, "used": 2 * 2**30},
        "disks": status.disks(fake_opnsense.system_answer(state, SYSTEM[2])),
    }
    assert found["services"] == {"unbound": "running", "dnsmasq": "running"}
    assert found["leases"] == []
    assert (found["backup"], found["refused"], found["errors"]) == (None, [], {})
    assert found["date"] == datetime.fromtimestamp(NOW, UTC).isoformat()
    assert found["read_at"] == datetime.fromtimestamp(NOW + 0.25, UTC).isoformat()


def test_without_dhcp_dnsmasq_is_not_read(tmp_path):
    scripted = ScriptedApi(answers(router()))
    found = status.gather(scripted, dhcp=False, backup_dir=str(tmp_path))
    assert not [path for path in scripted.asked if "dnsmasq" in path]
    assert found["services"]["dnsmasq"] is None and found["leases"] is None
    assert found["backup"]["router"]["id"].startswith("config-") and found["backup"]["stored"] is None


def test_a_refused_privilege_leaves_its_parts_out_and_names_it():
    given = answers(router()) | {SYSTEM[0]: 403, "/api/dnsmasq/service/status": 403}
    scripted = ScriptedApi(given)
    found = status.gather(scripted, dhcp=True)
    # The dashboard's other reads are not tried once its first is refused, nor the leases once Dnsmasq's status is.
    assert SYSTEM[1] not in scripted.asked and "/api/dnsmasq/leases/search" not in scripted.asked
    assert found["system"] is None and found["services"]["dnsmasq"] is None and found["leases"] is None
    assert found["refused"] == [
        {"privilege": "Lobby: Dashboard", "parts": ["uptime", "memory", "disks"]},
        {"privilege": "Services: Dnsmasq DNS/DHCP: Settings", "parts": ["dnsmasq", "leases"]},
    ]
    assert found["version"] == fake_opnsense.RELEASE and found["errors"] == {}
    assert found["updates"] == {"checked": False, "latest": fake_opnsense.RELEASE}


def test_without_the_dashboard_the_last_check_has_no_time():
    state = router()
    state["status"]["product_check"] = fake_opnsense.update_check(state, NOW - 3600)
    found = status.gather(ScriptedApi(answers(state) | {SYSTEM[0]: 403}))
    assert found["updates"]["checked"] and found["updates"]["last_check"] == ""


def test_a_refused_firmware_read_still_reads_the_rest():
    found = status.gather(ScriptedApi(answers(router()) | {"/api/core/firmware/info": 403}))
    assert found["version"] is None and found["plugins"] is None and found["updates"] is None
    assert found["refused"] == [{"privilege": "System: Firmware", "parts": ["version", "updates"]}]
    assert found["system"]["uptime"] and found["date"]


@pytest.mark.parametrize(
    "failure",
    [
        401,
        api.OPNsenseConnectionError("cannot connect to 192.0.2.1:443: timed out"),
        api.OPNsenseCertificateError("the server at 192.0.2.1 presented certificate SHA-256 AA, not the pinned one"),
    ],
    ids=["key-refused", "down", "another-certificate"],
)
def test_a_router_that_does_not_answer_with_the_key_is_not_read(failure):
    scripted = ScriptedApi(answers(router()) | {"/api/core/firmware/info": failure})
    with pytest.raises(api.OPNsenseError):
        status.gather(scripted)
    assert scripted.asked == ["/api/core/firmware/info"]


def test_a_read_that_fails_after_the_first_fails_alone():
    timeout = api.OPNsenseConnectionError("GET /api/diagnostics/system/system_disk: connection failed: timed out")
    found = status.gather(ScriptedApi(answers(router()) | {SYSTEM[2]: timeout, "/api/unbound/service/status": 500}))
    assert found["system"]["disks"] is None and found["system"]["memory"]
    assert found["services"]["unbound"] is None
    assert set(found["errors"]) == {"disks", "unbound"} and found["refused"] == []


def test_the_reader_keeps_each_answers_status_and_date(monkeypatch):
    sent = []

    def send(self, method, path, body, headers):
        sent.append(method)
        return 200, [("Content-Type", "application/json"), ("Date", http_date(NOW))], b'{"status": "running"}'

    monkeypatch.setattr(api.OPNsenseConnection, "_send", send)
    reader = status.Reader("192.0.2.1", "key", "secret", cert_sha256="AA" * 32)
    assert reader.get("/api/unbound/service/status") == {"status": "running"}
    assert reader.answered["status"] == 200 and reader.answered["date"] == http_date(NOW)
    assert sent == ["GET"]


# ----------------------------------------------------------------------------------------- the privileges ---
def test_each_privilege_the_read_names_is_one_the_role_grants():
    """The names the status read gives a refused read are the privilege map's, the dashboard is the status stage's
    alone, and each path it reads lies under that privilege in the fake router's ACL."""
    by_name = {name: acl for stage in privileges.STAGES.values() for acl, name, _ in stage}
    named = {status.FIRMWARE, status.DASHBOARD, status.UNBOUND, status.DNSMASQ, status.HISTORY}
    assert named <= set(by_name)
    assert [name for _, name, _ in privileges.STAGES["status"]] == [status.DASHBOARD]
    paths = {
        "/api/core/firmware/info": status.FIRMWARE,
        **dict.fromkeys(SYSTEM, status.DASHBOARD),
        "/api/unbound/service/status": status.UNBOUND,
        "/api/dnsmasq/service/status": status.DNSMASQ,
        "/api/dnsmasq/leases/search": status.DNSMASQ,
        "/api/core/backup/backups/this": status.HISTORY,
    }
    for path, name in paths.items():
        assert next(priv for start, priv in fake_opnsense.ACL if path.startswith(start)) == by_name[name], path
