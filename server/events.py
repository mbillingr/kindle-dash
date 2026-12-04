#!/usr/bin/env python3
"""Calendar events for kindle-dash.

Events live in a plain text file, one per line, so they can be edited with
any editor (location: --events-file / $DASH_EVENTS_FILE):

    # comment or blank line
    2026-02-05 14:30 Zahnarzt
    2026-02-06 Gartenmarkt        <- no time: all-day

The file is re-read whenever its mtime or size changes, so edits show up on
the next slide render without restarting the server. Events dated before
today are ignored at render time.

A low Kindle battery adds an all-day "Akku laden" reminder to the slide (not
to the file): for tomorrow below 30 %, for today below 21 %, flagged urgent
below 10 %, none while charging (see battery_events).
"""

import os
import re
import threading
from datetime import date, timedelta

LINE_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?\s+(.+?)\s*$"
)

MAX_TEXT = 80  # characters kept from text added via the web form

TEMPLATE = """\
# kindle-dash events — one per line: JJJJ-MM-TT [HH:MM] text
# Lines starting with '#' and blank lines are ignored. Omit the time for
# all-day events. Events before today are not shown. Examples:
#2026-02-05 14:30 Zahnarzt
#2026-02-06 Gartenmarkt
"""


class Event:
    """One calendar entry: a local date, optional minute-of-day, and text."""

    __slots__ = ("date", "minute", "text", "urgent")

    def __init__(self, d, minute, text, urgent=False):
        self.date = d
        self.minute = minute  # minutes after midnight, or None for all-day
        self.text = text
        self.urgent = urgent  # drawn as loud as possible on the slide

    @property
    def sort_key(self):
        # all-day events first within a day, then chronological
        return (self.date, 0 if self.minute is None else 1, self.minute or 0)

    def is_past(self, now):
        """True when the event is over (or from an earlier day)."""
        if self.date < now.date():
            return True
        if self.date > now.date() or self.minute is None:
            return False
        return now.hour * 60 + now.minute >= self.minute

    def time_label(self):
        """'HH:MM', or None for all-day events."""
        if self.minute is None:
            return None
        return f"{self.minute // 60:02d}:{self.minute % 60:02d}"

    def __repr__(self):
        return f"Event({self.date} {self.time_label() or 'all-day'} {self.text!r})"


def parse_line(line):
    """Parse one event line; returns (Event, None) or (None, error string)."""
    stripped = line.strip()
    m = LINE_RE.match(line)
    if not m:
        return None, f"cannot parse {stripped!r}"
    y, mo, d, hh, mm, text = m.groups()
    try:
        d = date(int(y), int(mo), int(d))
    except ValueError:
        return None, f"bad date in {stripped!r}"
    minute = None
    if hh is not None:
        hh, mm = int(hh), int(mm)
        if hh > 23 or mm > 59:
            return None, f"bad time in {stripped!r}"
        minute = hh * 60 + mm
    return Event(d, minute, text), None


def load_events(path):
    """Read and parse the events file.

    Returns (events sorted chronologically, list of warning strings). A
    missing file is created from a template once (best effort); unreadable
    files yield no events so the slide keeps working.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(TEMPLATE)
        except OSError:
            pass
        return [], []
    except OSError as exc:
        return [], [f"cannot read {path}: {exc}"]

    events, warnings = [], []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        ev, err = parse_line(line)
        if ev is None:
            warnings.append(f"line {n}: {err}")
        else:
            events.append(ev)
    events.sort(key=lambda e: e.sort_key)
    return events, warnings


def bucket(events, now):
    """Split events relative to `now` into (today, tomorrow, later).

    Events dated before today are dropped; today's list still contains those
    already over (the slide de-emphasizes them).
    """
    today = now.date()
    tomorrow = today + timedelta(days=1)
    return (
        [e for e in events if e.date == today],
        [e for e in events if e.date == tomorrow],
        [e for e in events if e.date > tomorrow],
    )


CHARGE_TEXT = "Akku laden"
CHARGE_TOMORROW_BELOW = 30  # battery % below which to charge tomorrow
CHARGE_TODAY_BELOW = 21  # battery % below which to charge today
CHARGE_URGENT_BELOW = 10  # battery % below which the reminder is urgent


def battery_events(battery, today):
    """Synthetic 'Akku laden' reminder for a low battery: [] or [Event].

    battery is the Kindle's (level, charging) or None when unreported; no
    reminder while it is charging.
    """
    if battery is None or battery[1]:
        return []
    level = battery[0]
    if level < CHARGE_TODAY_BELOW:
        return [Event(today, None, CHARGE_TEXT,
                      urgent=level < CHARGE_URGENT_BELOW)]
    if level < CHARGE_TOMORROW_BELOW:
        return [Event(today + timedelta(days=1), None, CHARGE_TEXT)]
    return []


class Calendar:
    """Watches the events file and re-reads it only when it changes."""

    def __init__(self, path):
        self.path = path
        self._stamp = None  # (mtime_ns, size) at the last load
        self.events = []
        self.warnings = []
        self._write_lock = threading.Lock()

    def signature(self):
        """Cheap identity of the file contents, or None if unreachable."""
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def refresh(self):
        """Re-read the file if it changed; returns the current events."""
        sig = self.signature()
        if sig == self._stamp:
            return self.events
        self.events, self.warnings = load_events(self.path)
        self._stamp = sig
        return self.events

    def add(self, d, minute, text):
        """Append one event line to the file and return the Event.

        text is collapsed to a single line and capped at MAX_TEXT characters;
        raises ValueError when nothing is left. The next refresh() picks the
        new line up through the usual change detection.
        """
        text = " ".join(text.split())[:MAX_TEXT].strip()
        if not text:
            raise ValueError("text is empty")
        ev = Event(d, minute, text)
        line = format_line(ev)
        parsed, err = parse_line(line)
        if parsed is None:
            raise ValueError(err)
        with self._write_lock, open(self.path, "a+", encoding="utf-8") as fh:
            fh.seek(0)
            content = fh.read()
            if content and not content.endswith("\n"):
                fh.write("\n")
            fh.write(line + "\n")
        return parsed

    def remove(self, d, minute, text):
        """Delete the first event line matching (d, minute, text); return it.

        Lines are compared as parsed events, so spacing differences in the
        file do not matter; all other lines are kept verbatim. Rewrites the
        file in place (the service user may not own its directory). Raises
        ValueError when no line matches.
        """
        with self._write_lock:
            try:
                return self._remove_locked(d, minute, text)
            except FileNotFoundError:
                raise ValueError("event not found") from None

    def _remove_locked(self, d, minute, text):
        with open(self.path, "r+", encoding="utf-8") as fh:
            lines = fh.read().splitlines(keepends=True)
            for i, line in enumerate(lines):
                ev, _ = parse_line(line)
                if ev is not None and (ev.date, ev.minute, ev.text) == (
                        d, minute, text):
                    break
            else:
                raise ValueError("event not found")
            del lines[i]
            fh.seek(0)
            fh.write("".join(lines))
            fh.truncate()
        return ev


def format_line(ev):
    """The events-file line for ev: 'JJJJ-MM-TT [HH:MM] text'."""
    when = ev.date.isoformat()
    if ev.minute is not None:
        when += " " + ev.time_label()
    return f"{when} {ev.text}"
