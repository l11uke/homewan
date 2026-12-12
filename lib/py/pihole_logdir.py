"""Find and check Pi-hole's log folder, for traffic by device (SPEC 8.8).

pihole_logdir.py find        reads `docker inspect` JSON on stdin and prints one of:
                             "mounted DIR"     a Pi-hole container with /var/log/pihole on host folder DIR
                             "unmounted NAME"  a Pi-hole container whose log folder stays inside it
                             "native DIR"      no container; Pi-hole's own /var/log/pihole exists
                             "none"            nothing found
pihole_logdir.py check DIR   prints "OK <newest reply time>", "STALE <minutes>" or "FAIL <reason>"

In test mode (HOMEWAN_TEST=1), check reads HOMEWAN_FIXTURES/pihole.log and
treats it as current, and find never looks at this machine's folders.
"""
import json
import os
import re
import sys
import time

REPLY = re.compile(r"^(\w{3}\s+\d+ \d\d:\d\d:\d\d) \S+ reply \S+ is \d+\.\d+\.\d+\.\d+$")
TAIL_BYTES = 2_000_000
STALE_MINUTES = 60
TEST = os.environ.get("HOMEWAN_TEST") == "1"


def is_pihole(c):
    image = (c.get("Config") or {}).get("Image", "")
    return "pihole/pihole" in image


def find(text):
    try:
        containers = json.loads(text) if text.strip() else []
    except ValueError:
        containers = []
    for c in containers:
        if not is_pihole(c):
            continue
        for m in c.get("Mounts") or []:
            if m.get("Destination") == "/var/log/pihole" and m.get("Source"):
                return f"mounted {m['Source']}"
        return f"unmounted {c.get('Name', '').lstrip('/') or 'pihole'}"
    if not TEST and os.path.isdir("/var/log/pihole"):
        return "native /var/log/pihole"
    return "none"


def check(folder):
    path = os.path.join(os.environ.get("HOMEWAN_FIXTURES", ""), "pihole.log") if TEST else os.path.join(folder, "pihole.log")
    if not os.path.isfile(path):
        return f"FAIL there is no pihole.log in {folder}"
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError as e:
        return f"FAIL cannot read {path}: {e.strerror}"
    newest = next((m.group(1) for m in map(REPLY.match, reversed(lines)) if m), None)
    if newest is None:
        return ("FAIL pihole.log holds no DNS answers. Turn on Pi-hole's query logging "
                "(Settings > All settings > dns.queryLogging) and try again.")
    if not TEST:
        age = (time.time() - os.path.getmtime(path)) / 60
        if age > STALE_MINUTES:
            return f"STALE {int(age)}"
    return f"OK {' '.join(newest.split())}"


def main(argv):
    if len(argv) >= 2 and argv[1] == "find":
        print(find(sys.stdin.read()))
    elif len(argv) >= 3 and argv[1] == "check":
        print(check(argv[2]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
