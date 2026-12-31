"""just status's stdout callback: the report, with one line on what was read above its exit line, and none of
Ansible's task output; on a terminal, each section as soon as the hosts it needs are read, in the report's order, the
sections still to come kept up to date in place below."""

DOCUMENTATION = r"""
name: homeserver_status
type: stdout
short_description: just status's report, without Ansible's task output
description:
  - Prints the text of the task that shows the report (status.yml, roles/status's report entry point), with one line
    above its last, the exit line, saying for each host the reading play ran on whether it answered and was read and
    how long it took.
  - With STATUS_LIVE set to 1, as just status sets it on a terminal, it prints the report itself instead, block by
    block, from the same filter as the report play (roles/status/filter_plugins/status.py, beside the playbook) and
    the settings status.yml's first play says. It prints the head at once, then each section in the report's order as
    soon as every source it is worked out from is read and every section before it is printed, then once every host
    is read the reads that failed, what needs attention and the exit line. Below what is printed, the sections still
    to come and the line on what is read are kept up to date in place ten times a second, a spinner beside each
    section still waiting with the hosts it waits for, a section already read with how many problems and things to do
    it has, until the report replaces them. Anything printed meanwhile, by Ansible or by this callback, goes above
    them. On a terminal too short for them, only the line on what is read is kept.
  - Prints nothing on standard output when STATUS_QUIET is set, for just status --json, which prints the report's
    file instead.
  - With STATUS_MASK set, as just status --mask sets it, every IPv4 and IPv6 address in the report it prints, live or
    not, reads <addr>, as in the report play's own text; the report's file, which --json prints, keeps them.
  - Prints every failure and every unreachable host on standard error, and nothing else of Ansible's.
requirements:
  - Chosen with ANSIBLE_STDOUT_CALLBACK=homeserver_status, as just status does; Ansible finds it beside status.yml.
"""

import importlib.util
import os
import sys
import threading
import time
from pathlib import Path

from ansible.plugins.callback import CallbackBase


def _sibling(stem):
    """filter_plugins/<stem>.py, loaded by path once as homeserver_<stem>: a callback cannot ask for a filter
    module by name."""
    name = f"homeserver_{stem}"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[1] / "filter_plugins" / f"{stem}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


screen = _sibling("screen")
live_region = _sibling("live_region")

# What the report calls each inventory group's host.
LABELS = {"proxmox": "proxmox", "nas": "nas", "kubernetes": "cluster", "router": "router"}
# The task whose message is the report, the one that says what the report is of, and the play that reads the hosts.
REPORT_TASK = "Show the report"
SETTINGS_TASK = "Say what the report is of"
READING_PLAY = "Read the machines"
# The filter that writes the report, beside the playbook.
FILTERS = Path("roles") / "status" / "filter_plugins" / "status.py"
# How the live lines name the hosts a section waits for.
HOSTS = {"proxmox": "the Proxmox host", "cluster": "the cluster", "nas": "the NAS", "router": "the router"}


class Progress:
    """Which blocks of the report can be printed yet, from what the hosts found so far. A section's turn comes once
    every section before it in the report's order has had its own (sections_expected: those this setup can have),
    and it is printed then if every source it is worked out from is read (section_sources: a source is read once
    every host whose findings say it has said them, SOURCE_HOSTS, or for the Proxmox host's Tailscale once it said it
    early). Once every host is read, what is left follows. A section printed early is the one the report play's own
    text has, since it depends on nothing that is not read yet (tests/unit/test_status_filters.py checks it). It
    prints nothing more after a host failed, which leaves the run without a report. `filters` is the filter's module,
    `settings` what status.yml's first play says (setup, types, read_at, now, admin, commands, hosts by label)."""

    def __init__(self, filters, settings, color=False, mask=False):
        self.f, self.settings, self.color, self.mask = filters, settings, color, mask
        self.types = settings.get("types") or []
        self.expected = filters.sections_expected(settings.get("setup"), self.types)
        self.hosts = {label: list(names or []) for label, names in (settings.get("hosts") or {}).items()}
        self.found, self.early, self.failed = {}, {}, set()
        self.next, self.printed, self.finished = 0, set(), False
        self._blocks = None

    def update(self, host, found=None, early=None, failed=False):
        """What a host's task said: its findings, its early findings, or that it failed."""
        if found is not None:
            self.found[host] = found
        if early is not None:
            self.early[host] = early
        if failed:
            self.failed.add(host)
        self._blocks = None

    def _read(self, label):
        return all(h in self.found for h in self.hosts.get(label, []))

    def _source_read(self, source):
        early = any(source in e for e in self.early.values())
        return early or all(self._read(label) for label in self.f.SOURCE_HOSTS[source])

    def waiting(self, section):
        """The hosts a section still waits for, by label, in SOURCE_HOSTS' order."""
        labels = []
        for source in self.f.section_sources(section, self.types):
            if not self._source_read(source):
                labels += [label for label in self.f.SOURCE_HOSTS[source] if not self._read(label)]
        return list(dict.fromkeys(labels))

    def all_read(self):
        return all(h in self.found or h in self.failed for names in self.hosts.values() for h in names)

    def model(self):
        found = self.f.merge([*self.early.values(), *self.found.values()])
        settings = self.settings
        return self.f.report(
            found,
            settings.get("setup"),
            self.types,
            settings.get("read_at", ""),
            admin=settings.get("admin") or [],
            commands=settings.get("commands") or {},
            now=settings.get("now") or 0,
            hosts=settings.get("hosts"),
        )

    def blocks(self):
        if self._blocks is None:
            model = self.model()
            self._blocks = (model, self.f.blocks(model, self.color, self.mask))
        return self._blocks

    def head(self):
        return dict(self.blocks()[1])["head"]

    def advance(self):
        """What is to be printed now, as blocks (lists of lines), and once every host is read, the end: (what comes
        before the line on what was read, the exit line alone, as a list); None for the end before then, or after a
        host failed."""
        out = []
        if self.finished or self.failed:
            return out, None
        while self.next < len(self.expected) and not self.waiting(self.expected[self.next]):
            section = self.expected[self.next]
            block = dict(self.blocks()[1]).get(section)
            if block:
                out.append(block)
                self.printed.add(section)
            self.next += 1
        if not self.all_read():
            return out, None
        self.finished = True
        rest = [(name, lines) for name, lines in self.blocks()[1] if name not in self.printed and name != "head"]
        out += [lines for name, lines in rest if name in self.f.TYPES]
        before = [line for name, lines in rest if name in ("errors", "attention") for line in lines]
        # The exit line is the report's last; the line naming the sections, above it, comes before the line on what
        # was read, as where the report play's text is printed whole.
        exit_block = dict(rest)["exit"]
        return out, (before + exit_block[:-1], exit_block[-1:])

    def lines(self):
        """The sections still to come, each as (state, name, text): waiting (with the hosts it waits for), read (with
        what it found: its problems and things to do), or not read (with why); then what needs attention."""
        if self.finished:
            return []
        model = self.blocks()[0]
        unread = {a["subject"]: a["text"] for a in model["attention"] if a["level"] == "unread"}
        present = {name for name, _ in self.blocks()[1]}
        out = []
        for section in self.expected[self.next :]:
            labels = self.waiting(section)
            if labels:
                out.append(
                    ("waiting", section, "waiting for " + screen.and_list(HOSTS.get(label, label) for label in labels))
                )
                continue
            if section not in present:
                continue
            # A source not read is one of the report's sources not read: the Proxmox host, the cluster, the NAS.
            why = [unread[s] for s in self.f.section_sources(section, self.types) if s in unread]
            if why:
                out.append(("unread", section, why[0]))
                continue
            counts = model["counts"].get(section) or {}
            problems, todo = counts.get("problem", 0), counts.get("todo", 0)
            found = [
                f"{problems} problem{'s' if problems != 1 else ''}" if problems else "",
                f"{todo} to do" if todo else "",
            ]
            text = ", ".join(f for f in found if f) or "nothing to do"
            out.append(("problem" if problems else "todo" if todo else "read", section, f"read · {text}"))
        out.append(("waiting", "attention", "once every section is read"))
        return out


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "homeserver_status"

    def __init__(self):
        super().__init__()
        self._quiet = bool(os.environ.get("STATUS_QUIET"))
        self._live_wanted = os.environ.get("STATUS_LIVE") == "1" and not self._quiet and sys.stdout.isatty()
        self._color = os.environ.get("STATUS_COLOR") == "1"
        self._mask = bool(os.environ.get("STATUS_MASK"))
        # Display's own lock, which the live lines' thread holds while it draws them from what the hosts found.
        self._lock = getattr(self._display, "_lock", None) or threading.RLock()
        self._basedir = Path.cwd()
        self._live = None
        self._progress = None
        self._printed = False
        self._reading = False
        self._started = 0.0
        self._hosts = {}

    def _label(self, host):
        groups = [g.get_name() for g in host.get_groups()]
        return next((LABELS[g] for g in groups if g in LABELS), host.get_name())

    def _entry(self, host):
        new = {"label": self._label(host), "state": "ok", "done": False, "since": self._started, "seconds": 0.0}
        return self._hosts.setdefault(host.get_name(), new)

    def _seen(self, result, state, done=False):
        # Nothing more once the report is printed: a host's play can still end with tasks of Ansible's own.
        if not self._reading or self._printed:
            return
        # A host that answered but whose source could not be read, such as a NAS that refused the API key: its
        # findings say why, and the report too.
        facts = result._result.get("ansible_facts") or {}
        found = facts.get("status_found")
        if state == "ok" and any(isinstance(f, dict) and f.get("unread") for f in (found or {}).values()):
            state = "not read"
        entry = self._entry(result._host)
        if entry["done"]:
            return
        # A host with nothing to read in this setup, such as the NAS's without one, is left out of the line.
        if found == {}:
            entry["nothing"] = True
        entry["seconds"] = time.monotonic() - self._started
        entry["done"] = done or found is not None
        if entry["state"] == "ok":
            entry["state"] = state
        if self._progress is not None and (found is not None or "status_early" in facts or done):
            with self._lock:
                host = result._host.get_name()
                self._progress.update(host, found, facts.get("status_early"), failed=state == "failed")
                self._advance()

    def _reading_parts(self, glyph=None):
        """The line on what was read: each host's state and seconds, or, drawn live (with the spinner's glyph), while
        it is still being read, the glyph and its seconds so far."""
        now = time.monotonic()
        parts = [("reading  ", "")]
        # A copy: the main thread adds hosts while the live lines' thread draws them.
        shown = [h for h in list(self._hosts.values()) if not h.get("nothing")]
        for i, h in enumerate(shown):
            if i:
                parts.append((" · ", "d"))
            if glyph and not h["done"]:
                parts += [(f"{h['label']} ", ""), (glyph, "d"), (f" {now - h['since']:.1f} s", "d")]
            else:
                style = "g" if h["state"] == "ok" else "r"
                parts += [(f"{h['label']} ", ""), (h["state"], style), (f" {h['seconds']:.1f} s", "")]
        return parts if shown else []

    def _line(self):
        return screen.render(self._reading_parts(), False)

    def _live_lines(self, rows, glyph):
        """The live lines: the sections still to come, when the terminal has the rows for them, then the line on what
        is read."""
        reading = [p for p in [self._reading_parts(glyph)] if p]
        progress = self._progress
        sections = progress.lines() if progress is not None else []
        if len(sections) + len(reading) + 2 > rows:
            return reading
        marks = {"waiting": (glyph, "d"), "read": ("✓", "g"), "todo": ("●", "y"), "problem": ("●", "r")}
        out = []
        seconds = time.monotonic() - self._started
        for state, section, text in sections:
            mark = marks.get(state, ("✗", "r"))
            extra = [(f" · {seconds:.1f} s", "d")] if state == "waiting" and section != "attention" else []
            out.append([(" ", ""), mark, (" ", ""), (f"{section.upper():<11}", "h"), (text, "d"), *extra])
        return out + reading

    def _frame(self, cols, rows, glyph):
        """The live lines as the region draws them, each cut short of the terminal's width so that none wraps."""
        return [
            screen.render(screen.cut(parts, max(cols - 1, 20)), self._color) for parts in self._live_lines(rows, glyph)
        ]

    def _start_live(self):
        if self._live_wanted and self._live is None:
            self._live = live_region.LiveRegion(self._display, frame=self._frame)
            self._live.start()
            self._live.spin()

    def _stop_live(self):
        if self._live is not None:
            self._live.finish()
            self._live = None

    def _print(self, lines):
        # Ending in a newline of its own, so that Display keeps a block's closing blank line.
        self._display.display("\n".join(lines) + "\n")

    def _advance(self):
        """Prints whatever blocks of the report are ready, and once every host is read, the rest of it."""
        blocks, end = self._progress.advance()
        for lines in blocks:
            self._print(lines)
        if end is not None:
            before, last = end
            self._stop_live()
            self._print([*before, *([self._line()] if self._line() else []), *last])
            self._printed = True
            self._hosts = {}

    def _begin(self, settings):
        """Live, with the report's own filter: its head at once, then each section as the hosts are read."""
        try:
            spec = importlib.util.spec_from_file_location("homeserver_status_filters", self._basedir / FILTERS)
            filters = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(filters)
            self._progress = Progress(filters, settings, self._color, self._mask)
            self._print(self._progress.head())
        except Exception as exc:  # noqa: BLE001 - without the filter, the line on what is read alone is kept
            self._progress = None
            self._display.display(f"just status: the sections are shown at the end ({exc})", stderr=True)

    def _flush(self):
        """The line on what was read, once, at the end of a run that made no report."""
        self._stop_live()
        if self._line() and not self._quiet:
            self._display.display(self._line())
        self._hosts = {}

    def v2_playbook_on_start(self, playbook):
        self._basedir = Path(playbook._basedir)

    def v2_playbook_on_play_start(self, play):
        self._reading = play.get_name() == READING_PLAY
        self._started = time.monotonic()
        if self._reading:
            self._start_live()

    def v2_runner_on_start(self, host, task):
        if self._reading and not self._printed:
            self._entry(host)

    def v2_runner_on_ok(self, result):
        name = result._task.get_name()
        if name.endswith(SETTINGS_TASK) and self._live_wanted:
            self._begin((result._result.get("ansible_facts") or {}).get("status_settings") or {})
        self._seen(result, "ok")
        if name.endswith(REPORT_TASK) and not self._quiet and not self._printed:
            self._stop_live()
            text = result._result.get("msg", "")
            # The line on what was read goes above the report's last, its exit line.
            body, _, last = text.rstrip("\n").rpartition("\n")
            self._display.display(f"{body}\n{self._line()}\n{last}" if self._line() else text.rstrip("\n"))
            self._hosts = {}

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if ignore_errors:
            self._seen(result, "ok")
            return
        self._seen(result, "failed", done=True)
        message = result._result.get("msg") or result._result.get("stderr") or "failed"
        self._display.display(f"{result._host.get_name()}: {result._task.get_name()}: {message}", stderr=True)

    def v2_runner_on_unreachable(self, result):
        self._seen(result, "did not answer")
        message = result._result.get("msg", "unreachable")
        self._display.display(f"{result._host.get_name()} did not answer: {message}", stderr=True)

    def v2_playbook_on_stats(self, stats):
        self._flush()
