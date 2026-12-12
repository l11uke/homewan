"""WAN address detection, connections and matching (SPEC 8.8.4, steps 3 to 6)."""
import ipaddress
from collections import Counter, defaultdict

GAP = 120                 # seconds between flow records of one connection
SLACK = 5                 # a DNS answer may be logged just after the connection starts
DNS_PORTS = {53, 853}
# Public resolvers' DNS-over-HTTPS addresses (port 443).
DOH = {"1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112", "94.140.14.14",
       "94.140.15.15", "208.67.222.222", "208.67.220.220", "45.90.28.0", "45.90.30.0"}
UNCOVERED = 0.05          # share of an hour's flows left without a WAN end before another WAN address is looked for
UNCOVERED_MIN = 50        # and at least this many


_LOCAL = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                                             "169.254.0.0/16", "0.0.0.0/8", "224.0.0.0/3")]


def _wan_candidate(ip):
    """A home LAN, loopback, link-local or multicast address is never the WAN address.
    Carrier-grade NAT (100.64.0.0/10) can be."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not any(a in n for n in _LOCAL)


def hour_of(ts):
    return int(ts) // 3600 * 3600


def wan_addresses(flows, known=None):
    """{hour: set of WAN addresses}. Every flow has the WAN address at one end, so it is the
    address with the most distinct peers; a remote address has only one, the WAN address.
    known: {hour: addresses already found}, starting points. When the PPPoE address changes,
    flows with no end in the set so far lead to the other address."""
    known = known or {}
    by_hour = defaultdict(list)
    for f in flows:
        by_hour[hour_of(f.ts)].append(f)
    out = {}
    for h, fl in by_hour.items():
        wan = set(known.get(h, ()))
        rest = [f for f in fl if f.sa not in wan and f.da not in wan]
        for _ in range(3):
            if wan and (len(rest) <= UNCOVERED * len(fl) or len(rest) < UNCOVERED_MIN):
                break
            peers, count = defaultdict(set), Counter()
            for f in rest:
                for ip, other in ((f.sa, f.da), (f.da, f.sa)):
                    if _wan_candidate(ip):
                        peers[ip].add(other)
                        count[ip] += 1
            if not count:
                break
            wan.add(max(count, key=lambda ip: (len(peers[ip]), count[ip])))
            rest = [f for f in rest if f.sa not in wan and f.da not in wan]
        out[h] = wan
    return out


def classify(db, ts, remote, match_s, sticky_s, base):
    """(device, tier, domain) for a connection to `remote` starting at ts."""
    lo, hi = int(ts) - match_s, int(ts) + SLACK
    names = [r[0] for r in db.execute("SELECT DISTINCT name FROM dns_answer WHERE ip = ? AND ts BETWEEN ? AND ?",
                                      (remote, lo, hi))]
    if names:
        return _who(db, names, lo, hi, base)
    row = db.execute("SELECT name FROM dns_answer WHERE ip = ? AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1",
                     (remote, int(ts) - sticky_s, hi)).fetchone()
    if row:
        return _who(db, [row[0]], int(ts) - sticky_s, hi, base)
    return "", "unattributed", ""


def _who(db, names, lo, hi, base):
    q = ",".join("?" * len(names))
    rows = db.execute(f"SELECT client, name, MAX(ts) AS t FROM dns_query WHERE name IN ({q}) AND ts BETWEEN ? AND ? "
                      "GROUP BY client ORDER BY t DESC", (*names, lo, hi)).fetchall()
    if not rows:
        return "", "unattributed", base(names[0]) or ""
    client, name = rows[0][0], rows[0][1]
    return client, ("attributed" if len(rows) == 1 else "probable"), base(name) or ""


class Matcher:
    def __init__(self, db, match_minutes, sticky_hours, upstreams, base):
        self.db = db
        self.match_s, self.sticky_s = int(match_minutes) * 60, int(sticky_hours) * 3600
        self.upstreams = upstreams          # Pi-hole's resolvers; None when unknown
        self.base = base
        self.usage = Counter()              # (hour, device, tier, domain, remote) -> bytes
        self.outside = Counter()            # (hour, resolver, port) -> lookups
        self.new_conns = self.skipped = 0
        self.hours = set()

    def add(self, flows):
        known = {}
        for h in {hour_of(f.ts) for f in flows}:
            # This hour's addresses so far, else the previous hour's: the address rarely changes.
            row = self.db.execute("SELECT ips FROM wan WHERE hour IN (?, ?) ORDER BY hour DESC LIMIT 1",
                                  (h, h - 3600)).fetchone()
            if row:
                known[h] = set(row[0].split(","))
        wans = wan_addresses(flows, known)
        for h, ips in wans.items():
            self.db.execute("INSERT OR REPLACE INTO wan VALUES (?, ?)", (h, ",".join(sorted(ips))))
        for f in sorted(flows, key=lambda f: f.ts):
            h = hour_of(f.ts)
            ips = wans.get(h, set())
            if f.sa in ips:
                remote, rport, lport, up = f.da, f.dp, f.sp, True
            elif f.da in ips:
                remote, rport, lport, up = f.sa, f.sp, f.dp, False
            else:
                self.skipped += 1
                continue
            self.hours.add(h)
            if rport in DNS_PORTS or (rport == 443 and remote in DOH):
                if up and (self.upstreams is not None) and not (rport in DNS_PORTS and remote in self.upstreams):
                    self.outside[(h, remote, rport)] += 1
                if rport in DNS_PORTS:
                    continue                # DNS itself is not internet use by a device
            device, tier, domain = self._connection(f, remote, rport, lport)
            self.usage[(h, device, tier, domain, remote if tier == "unattributed" else "")] += f.bytes

    def _connection(self, f, remote, rport, lport):
        row = self.db.execute("SELECT id, device, tier, domain FROM conn WHERE proto = ? AND remote = ? AND rport = ? "
                              "AND lport = ? AND last_ts >= ? ORDER BY last_ts DESC LIMIT 1",
                              (f.proto, remote, rport, lport, int(f.ts) - GAP)).fetchone()
        if row:
            self.db.execute("UPDATE conn SET last_ts = MAX(last_ts, ?) WHERE id = ?", (int(f.te), row[0]))
            return row[1], row[2], row[3]
        device, tier, domain = classify(self.db, f.ts, remote, self.match_s, self.sticky_s, self.base)
        self.db.execute("INSERT INTO conn (proto, remote, rport, lport, first_ts, last_ts, device, tier, domain) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (f.proto, remote, rport, lport, int(f.ts), int(f.te), device, tier, domain))
        self.new_conns += 1
        return device, tier, domain

    def save(self):
        self.db.executemany("INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (hour, device, tier, domain, remote) "
                            "DO UPDATE SET bytes = bytes + excluded.bytes",
                            [(*k, v) for k, v in self.usage.items()])
        self.db.executemany("INSERT INTO outside VALUES (?, ?, ?, ?) ON CONFLICT (hour, resolver, port) "
                            "DO UPDATE SET lookups = lookups + excluded.lookups",
                            [(*k, v) for k, v in self.outside.items()])
        self.usage.clear()
        self.outside.clear()
