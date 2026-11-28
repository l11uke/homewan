"""Installer and doctor checks against a Pi-hole v6 server.

pihole_probe.py check URL   -> "OK <version>", "PASSWORD <reason>", "OLD <version>" or "FAIL <reason>"
pihole_probe.py lists URL   -> one line per block list: id<TAB>enabled(yes|no)<TAB>label

The password, if any, comes from PIHOLE_PASSWORD. In test mode (HOMEWAN_TEST=1)
replies come from HOMEWAN_FIXTURES: pihole-auth.json, pihole-version.json,
pihole-lists.json.
"""
import importlib.util
import io
import json
import os
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("pihole_api", os.path.join(ROOT, "images/tools/homewan_tools/pihole/api.py"))
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

FIXTURES = {"/api/auth": "pihole-auth.json", "/api/info/version": "pihole-version.json", "/api/lists": "pihole-lists.json"}


class _Reply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fixture_opener(req, timeout):
    url = urllib.parse.urlsplit(req.full_url)
    if url.hostname.endswith(".invalid"):          # tests: a Pi-hole that cannot be reached
        raise OSError("connection refused")
    name = FIXTURES.get(url.path)
    fx = os.environ.get("HOMEWAN_FIXTURES", "")
    if not name or not os.path.exists(os.path.join(fx, name)):
        raise OSError("connection refused")
    with open(os.path.join(fx, name), "rb") as f:
        return _Reply(f.read())


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("check", "lists"):
        print(__doc__, file=sys.stderr)
        return 2
    opener = fixture_opener if os.environ.get("HOMEWAN_TEST") == "1" else None
    ph = api.Pihole(sys.argv[2], os.environ.get("PIHOLE_PASSWORD", ""), timeout=15, opener=opener)
    try:
        with ph:
            if sys.argv[1] == "check":
                v = ph.version()
                print(f"{'OK' if api.major_version(v) >= 6 else 'OLD'} {v}")
            else:
                for lst in ph.lists():
                    lbl = (lst.get("comment") or lst.get("address") or "").replace("\t", " ").replace("\n", " ")
                    print(f"{lst.get('id')}\t{'yes' if lst.get('enabled', True) else 'no'}\t{lbl}")
    except api.NeedsPassword as e:
        print(f"PASSWORD {e}")
    except api.PiholeError as e:
        print(f"FAIL {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
