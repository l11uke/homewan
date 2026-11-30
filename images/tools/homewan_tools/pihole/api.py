"""Minimal Pi-hole v6 API client. Standard library only, so the installer can
use it too (lib/py/pihole_probe.py loads this file directly)."""
import json
import urllib.error
import urllib.parse
import urllib.request

BLOCKED_STATUSES = {
    "GRAVITY", "GRAVITY_CNAME", "REGEX", "REGEX_CNAME", "DENYLIST", "DENYLIST_CNAME",
    "EXTERNAL_BLOCKED_IP", "EXTERNAL_BLOCKED_NULL", "EXTERNAL_BLOCKED_NXRA", "EXTERNAL_BLOCKED_EDE15",
    "SPECIAL_DOMAIN",
}
GRAVITY_STATUSES = {"GRAVITY", "GRAVITY_CNAME"}


class PiholeError(Exception):
    pass


class NeedsPassword(PiholeError):
    pass


def _default_opener(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


class Pihole:
    def __init__(self, url, password="", timeout=60, opener=None):
        self.base = url.rstrip("/") + "/api"
        self.password = password or ""
        self.timeout = timeout
        self.opener = opener or _default_opener
        self.sid = None

    def call(self, method, path, body=None, params=None, ok=(200,)):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.sid:
            req.add_header("X-FTL-SID", self.sid)
        try:
            with self.opener(req, self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, OSError) as e:
            raise PiholeError(f"cannot reach Pi-hole at {self.base}: {getattr(e, 'reason', e)}") from e
        if status == 401:
            raise NeedsPassword("Pi-hole needs a password (admin or app password)")
        if status not in ok:
            raise PiholeError(f"{method} {path}: HTTP {status}")
        if not raw:
            return {}
        # Pi-hole passes some names through unchecked, so a reply can hold bytes that are
        # not UTF-8 (seen in a week of queries on Pi-hole 6.6). Replace them rather than fail.
        text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text, strict=False)
        except ValueError as e:
            if text.lstrip()[:1] not in ("{", "["):
                raise PiholeError(f"{path}: reply is not JSON; is {self.base} the Pi-hole web address?") from e
            raise PiholeError(f"{path}: Pi-hole's reply could not be read ({e})") from e

    def __enter__(self):
        if self.password:
            r = self.call("POST", "/auth", {"password": self.password})
            s = r.get("session", {})
            if not s.get("valid"):
                raise NeedsPassword("Pi-hole rejected the password")
            self.sid = s.get("sid")
        elif not self.call("GET", "/auth").get("session", {}).get("valid"):
            raise NeedsPassword("Pi-hole needs a password (admin or app password)")
        return self

    def __exit__(self, *exc):
        if self.sid:
            try:
                self.call("DELETE", "/auth", ok=(200, 204, 401, 404))
            except PiholeError:
                pass
            self.sid = None
        return False

    # ---- reads ----
    def version(self):
        v = self.call("GET", "/info/version").get("version", {})
        return v.get("core", {}).get("local", {}).get("version") or v.get("ftl", {}).get("local", {}).get("version") or "unknown"

    def blocking(self):
        return self.call("GET", "/dns/blocking").get("blocking", "unknown")

    def summary(self):
        return self.call("GET", "/stats/summary")

    def db_summary(self, start, end):
        return self.call("GET", "/stats/database/summary", params={"from": int(start), "until": int(end)})

    def db_top_clients(self, start, end, blocked=False):
        r = self.call("GET", "/stats/database/top_clients",
                      params={"from": int(start), "until": int(end), "count": 1000, "blocked": str(blocked).lower()})
        return r.get("clients", [])

    def lists(self):
        return self.call("GET", "/lists", params={"type": "block"}).get("lists", [])

    def clients(self):
        return self.call("GET", "/clients").get("clients", [])

    def groups(self):
        return self.call("GET", "/groups").get("groups", [])

    def search(self, domain):
        """IDs of the block lists that hold domain (exact and ABP-style matches)."""
        r = self.call("GET", "/search/" + urllib.parse.quote(domain, safe=""), params={"N": 100})
        return {g.get("id") for g in r.get("search", {}).get("gravity", []) if g.get("type", "block") == "block"}

    def queries(self, start, end, page=10000):
        """Every query between start and end (unix times), oldest pages first, from the on-disk database."""
        offset, cursor = 0, None
        while True:
            r = self.call("GET", "/queries", params={"from": int(start), "until": int(end), "length": page,
                                                      "start": offset, "cursor": cursor, "disk": "true"})
            rows = r.get("queries", [])
            cursor = r.get("cursor", cursor)
            yield from rows
            if len(rows) < page:
                return
            offset += len(rows)


def major_version(v):
    try:
        return int(str(v).lstrip("v").split(".")[0])
    except ValueError:
        return 0
