"""Read new lines from Pi-hole's dnsmasq log (pihole.log) into the database.

Pi-hole rotates pihole.log daily to pihole.log.1 (and older files gzipped).
The read position is stored as inode and byte offset, so a run that starts
after a rotation finishes the old file (now pihole.log.1) and then reads the
new one from the start. Lines carry no year; see year_for().
"""
import gzip
import os
import re
from datetime import datetime

LINE = re.compile(r"^(\w{3})\s+(\d+) (\d\d):(\d\d):(\d\d) \S+ (query\[(\w+)\] (\S+) from (\S+)|reply (\S+) is (\S+))$")
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
IPV4 = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")


def year_for(month, now):
    """Log lines have no year: this year, or last year for December lines read in January."""
    return now.year - 1 if month > now.month else now.year


class Parser:
    """Turns log lines into query rows (ts, client, name) and answer rows (ts, ip, name).

    dnsmasq logs a CNAME chain as consecutive reply lines in the same second:
    'reply www.example.com is <CNAME>', then the target's replies. Every address in
    the chain is credited to the first name, the one the client asked for."""

    def __init__(self, tz, now):
        self.tz, self.now = tz, now
        self.prev = None          # (ts, name, was_cname)
        self.head = None
        self._cache = {}
        self.queries, self.answers = [], []

    def ts(self, mon, day, h, m, s):
        key = (mon, day, h, m, s)
        if key not in self._cache:
            month = MONTHS[mon]
            dt = datetime(year_for(month, self.now), month, int(day), int(h), int(m), int(s), tzinfo=self.tz)
            self._cache[key] = int(dt.timestamp())
        return self._cache[key]

    def feed(self, line):
        m = LINE.match(line.rstrip("\n"))
        if not m or m.group(1) not in MONTHS:
            return
        ts = self.ts(*m.group(1, 2, 3, 4, 5))
        if m.group(7):
            self.queries.append((ts, m.group(9), m.group(8).lower().rstrip(".")))
            self.prev = None
            return
        name, value = m.group(10).lower().rstrip("."), m.group(11)
        same_chain = self.prev is not None and self.prev[0] == ts and (self.prev[2] or self.prev[1] == name)
        if not same_chain:
            self.head = name
        self.prev = (ts, name, value == "<CNAME>")
        if IPV4.match(value) and value != "0.0.0.0":
            self.answers.append((ts, value, self.head))


def _open(path):
    return gzip.open(path, "rt", errors="replace") if path.endswith(".gz") else open(path, "r", errors="replace")


def _read_from(path, offset, parser):
    """Feed lines from byte offset; returns the offset after the last complete line."""
    with open(path, "rb") as f:
        f.seek(offset)
        pos = offset
        for raw in f:
            if not raw.endswith(b"\n"):
                break                      # a line still being written: read it next run
            parser.feed(raw.decode("utf-8", "replace"))
            pos += len(raw)
    return pos


def read_new(log_dir, inode, offset, parser):
    """Read everything after (inode, offset). Returns the new (inode, offset).

    inode 0 means no position yet: start at the beginning of pihole.log."""
    cur = os.path.join(log_dir, "pihole.log")
    old = os.path.join(log_dir, "pihole.log.1")
    st = os.stat(cur)
    if inode == st.st_ino and offset <= st.st_size:
        return st.st_ino, _read_from(cur, offset, parser)
    if inode:
        # Rotated since the last run: finish the old file first.
        if os.path.exists(old):
            ost = os.stat(old)
            if ost.st_ino == inode or (inode == st.st_ino and offset > st.st_size):
                _read_from(old, offset if offset <= ost.st_size else 0, parser)
    return st.st_ino, _read_from(cur, 0, parser)
