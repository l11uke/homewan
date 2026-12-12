"""Flow files written by nfpcapd, decoded with nfdump."""
import os
import re
import subprocess
from dataclasses import dataclass

FILE = re.compile(r"^nfcapd\.\d{12}$")
FMT = "fmt:%ts,%te,%pr,%sa,%sp,%da,%dp,%pkt,%byt"


@dataclass
class Flow:
    ts: float
    te: float
    proto: int
    sa: str
    sp: int
    da: str
    dp: int
    packets: int
    bytes: int


def finished_files(flow_dir):
    """Finished flow files, oldest first by modification time. nfcapd.current.* is still open.

    Names are not trusted for time: nfpcapd names the file it writes at shutdown 1970...."""
    out = []
    for root, _dirs, files in os.walk(flow_dir):
        for f in files:
            if FILE.match(f):
                p = os.path.join(root, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out.append((st.st_mtime, p, st.st_size))
    out.sort()
    return [(p, size) for _m, p, size in out]


def _port(s):
    # nfdump shows ICMP type.code in the port column, e.g. "3.3"
    try:
        return int(s)
    except ValueError:
        return 0


def _epoch(s):
    # nfdump runs with TZ=UTC, so "2026-12-09 10:55:00.331" is UTC.
    from datetime import datetime, timezone
    return datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()


def parse(text):
    flows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 9:
            continue
        try:
            flows.append(Flow(_epoch(parts[0]), _epoch(parts[1]), int(parts[2]), parts[3], _port(parts[4]),
                              parts[5], _port(parts[6]), int(parts[7]), int(parts[8])))
        except ValueError:
            continue
    return flows


def read(path, runner=subprocess.run):
    r = runner(["nfdump", "-r", path, "-q", "-N", "-o", FMT], capture_output=True, text=True,
               env={**os.environ, "TZ": "UTC"}, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"nfdump could not read {path}: {r.stderr.strip()[:200]}")
    return parse(r.stdout)
