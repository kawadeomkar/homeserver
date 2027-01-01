"""The records roles/opnsense keeps beside the backups: what a run that writes to the router has left to do, read by
the next run.

The router's API cannot tell what a service runs from what is saved, so a run that saves a change and is cut off before
it restarts the service leaves the router serving the old configuration while every later read says the new one is in
place. A run therefore writes a record before its first write, naming what it owes, and removes it once that is done;
the next run reads it and finishes the work. Each record is a JSON object, written whole through a temporary file
beside it, synced to disk and only then renamed over the old one, readable by its owner alone, so that a run killed or
a machine that loses power at any point leaves the old record or the new, never a part of one.

Nothing here talks to the router, so tests/unit/test_opnsense_record.py covers it in process.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time


class RecordError(Exception):
    pass


def load(path, what):
    """A record, or None when there is none, or no path to keep one at."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise RecordError(f"{what} {path} cannot be read: {exc}") from exc


def write(path, record, phase):
    """The record whole with its new phase and when it began, through a temporary file beside it (mode 0600, as
    mkstemp makes it), synced before the rename, then the directory synced so that the rename lasts too."""
    record["phase"] = phase
    record.setdefault("phases", []).append([phase, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())])
    folder = os.path.dirname(path) or "."
    try:
        # A first run may come before the first backup, which makes the directory as this does.
        os.makedirs(folder, mode=0o700, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=".record-", suffix=".json", dir=folder)
    except OSError as exc:
        raise RecordError(f"writing the record {path} failed: {exc}") from exc
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(record, out, indent=1, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise RecordError(f"writing the record {path} failed: {exc}") from exc
    sync_directory(folder)


def sync_directory(folder):
    """Make a rename in the folder last, where the platform lets a directory be opened and synced."""
    try:
        handle = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def forget(path):
    """Remove a record once what it owes is done: "" when it is gone, else why it is not."""
    if not path:
        return ""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return str(exc)
    return ""
