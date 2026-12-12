"""Summarise the dnsflow job's last run for homewan doctor.

dnsflow_state.py FILE -> "OK <summary>", "NONE" or "FAIL <reason>"
"""
import json
import sys
import time

MAX_AGE = 2 * 3600


def summary(path, now=None):
    now = now or time.time()
    try:
        with open(path) as f:
            s = json.load(f)
    except FileNotFoundError:
        return "NONE"
    except (OSError, ValueError) as e:
        return f"FAIL cannot read {path}: {e}"
    age = int((now - s.get("ts", 0)) / 60)
    if not s.get("ok"):
        return f"FAIL last run {age} min ago failed: {s.get('error', 'unknown error')}"
    if now - s.get("ts", 0) > MAX_AGE:
        return f"FAIL last run was {age} min ago; the hourly timer may have stopped"
    w = f"; warning: {s['warnings'][0]}" if s.get("warnings") else ""
    return (f"OK last run {age} min ago: {s.get('flow_files', 0)} flow files, "
            f"{s.get('new_connections', 0)} new connections, {s.get('seconds', 0)}s{w}")


if __name__ == "__main__":
    print(summary(sys.argv[1]))
