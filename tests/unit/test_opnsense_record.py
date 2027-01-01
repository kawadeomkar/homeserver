"""roles/opnsense's records beside the backups (module_utils/opnsense_record.py), in process: written whole and synced
before the rename, owner-only, read back, and forgotten; and the backups they name, synced the same way."""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

ROLE = Path(__file__).resolve().parents[2] / "roles" / "opnsense"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


record = load("opnsense_record", ROLE / "module_utils" / "opnsense_record.py")


def test_a_record_is_synced_before_it_replaces_the_old_one(tmp_path, monkeypatch):
    """A machine that loses power after the rename must find the new record whole: the temporary file is synced
    first, then renamed, then the directory synced."""
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(handle):
        events.append(("fsync", "dir" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file"))
        real_fsync(handle)

    def replace(source, target):
        events.append(("replace", Path(source).name.startswith(".record-")))
        real_replace(source, target)

    monkeypatch.setattr(record.os, "fsync", fsync)
    monkeypatch.setattr(record.os, "replace", replace)
    path = tmp_path / "backups" / "dns-restart.json"
    record.write(str(path), {"restart": ["Unbound"]}, "writing")
    assert events == [("fsync", "file"), ("replace", True), ("fsync", "dir")]
    written = json.loads(path.read_text())
    assert written["restart"] == ["Unbound"] and written["phase"] == "writing" and written["phases"][0][0] == "writing"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["dns-restart.json"]


def test_a_failed_write_leaves_the_old_record_and_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "takeover.json"
    record.write(str(path), {"backup": "config-1.xml"}, "writing")
    before = path.read_text()

    def replace(source, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(record.os, "replace", replace)
    with pytest.raises(record.RecordError, match=r"writing the record .* failed"):
        record.write(str(path), {"backup": "config-1.xml"}, "serving")
    assert path.read_text() == before and [p.name for p in tmp_path.iterdir()] == ["takeover.json"]


def test_load_and_forget(tmp_path):
    path = tmp_path / "restart.json"
    assert record.load(str(path), "the record") is None and record.load("", "the record") is None
    path.write_text("{")
    with pytest.raises(record.RecordError, match=r"the record .* cannot be read"):
        record.load(str(path), "the record")
    assert record.forget(str(path)) == "" and not path.exists()
    assert record.forget(str(path)) == "" and record.forget("") == ""


def test_the_dhcp_records_are_synced_before_their_rename(tmp_path, monkeypatch):
    """The fourth review's #6: opnsense_dhcp wrote takeover.json and restart.json through a temporary file it never
    synced, so a controller that lost power could leave an empty record. It writes them through this module now."""
    for name in ("opnsense_api", "opnsense_dnsmasq", "opnsense_record"):
        load(f"ansible.module_utils.{name}", ROLE / "module_utils" / f"{name}.py")
    dhcp = load("opnsense_dhcp", ROLE / "library" / "opnsense_dhcp.py")
    events = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda handle: events.append("fsync") or real_fsync(handle))
    monkeypatch.setattr(os, "replace", lambda source, target: events.append("replace") or real_replace(source, target))
    for name in ("takeover.json", "restart.json"):
        events.clear()
        dhcp.write_record(str(tmp_path / name), {"restart": ["Dnsmasq"]}, "writing")
        assert events[:2] == ["fsync", "replace"], (name, events)


def test_the_backup_a_takeover_record_names_is_synced_before_its_rename(tmp_path, monkeypatch):
    """A takeover's record, synced, names the backup taken before it: opnsense_backup wrote the backup through a
    temporary file it never synced, so a controller that lost power could keep the record and an empty backup."""
    for name in ("opnsense_api", "opnsense_crypt", "opnsense_record"):
        load(f"ansible.module_utils.{name}", ROLE / "module_utils" / f"{name}.py")
    backup = load("opnsense_backup", ROLE / "library" / "opnsense_backup.py")
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(handle):
        events.append(("fsync", "dir" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file"))
        real_fsync(handle)

    def replace(source, target):
        events.append(("replace", Path(source).name.startswith(".tmp-")))
        real_replace(source, target)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    backup.write_private(str(tmp_path), "config-1.xml", "<opnsense/>")
    assert events == [("fsync", "file"), ("replace", True), ("fsync", "dir")]
    path = tmp_path / "config-1.xml"
    assert path.read_text() == "<opnsense/>" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["config-1.xml"]
