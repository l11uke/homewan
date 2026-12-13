"""Pi-hole report sections 7 and 8 (SPEC 8.8.5), read from dnsflow.sqlite.

sections() returns plain data; the Pi-hole report renders it with its own
table helpers, so both reports look the same."""
import sqlite3
from collections import defaultdict

TOP_DOMAINS = 5
TOP_REMOTES = 10
COMPLETE_LOW, COMPLETE_HIGH = 0.95, 1.05
PORT_KIND = {53: "DNS", 853: "DNS over TLS", 443: "DNS over HTTPS"}


def size(b):
    b = float(b or 0)
    if not b:
        return "-"
    if b >= 1e9:
        return f"{b / 1e9:.1f} GB"
    if b >= 1e6:
        return f"{b / 1e6:.0f} MB"
    if b < 500:
        return "<1 KB"
    return f"{b / 1e3:.0f} KB"


def open_ro(path):
    """Read-only. immutable=1 lets SQLite open the file on a read-only mount; the
    hourly job checkpoints and closes the database at the end of every run."""
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)


def usage_section(db, start, end, names, base):
    rows = db.execute("SELECT device, tier, domain, remote, SUM(bytes) FROM usage WHERE hour >= ? AND hour < ? "
                      "GROUP BY device, tier, domain, remote", (int(start), int(end))).fetchall()
    total = sum(r[4] for r in rows)
    first = db.execute("SELECT MIN(hour) FROM usage").fetchone()[0]
    if not total:
        return {"total": 0, "first": first}
    per = defaultdict(lambda: {"attributed": 0, "probable": 0, "domains": defaultdict(int)})
    tiers, remotes = defaultdict(int), defaultdict(int)
    for device, tier, domain, remote, b in rows:
        tiers[tier] += b
        if tier == "unattributed":
            remotes[remote] += b
            continue
        d = per[device]
        d[tier] += b
        d["domains"][domain or "(no name)"] += b
    devices = []
    for ip, d in sorted(per.items(), key=lambda kv: -(kv[1]["attributed"] + kv[1]["probable"])):
        tops = sorted(d["domains"].items(), key=lambda kv: -kv[1])[:TOP_DOMAINS]
        devices.append((names.get(ip) or ip, d["attributed"], d["probable"], tops))
    top_remotes = []
    for ip, b in sorted(remotes.items(), key=lambda kv: -kv[1])[:TOP_REMOTES]:
        row = db.execute("SELECT name FROM dns_answer WHERE ip = ? ORDER BY ts DESC LIMIT 1", (ip,)).fetchone()
        top_remotes.append((ip, b, (base(row[0]) or row[0]) if row else ""))
    hourly = dict(db.execute("SELECT hour, SUM(bytes) FROM usage WHERE hour >= ? AND hour < ? GROUP BY hour",
                             (int(start), int(end))).fetchall())
    return {"total": total, "first": first, "tiers": dict(tiers), "devices": devices,
            "unattributed": tiers.get("unattributed", 0), "remotes": top_remotes, "hourly": hourly}


def completeness(flow_hourly, wan_hourly):
    """(share, hours): flow bytes over ntopng's WAN bytes, for hours both recorded.
    The first and last hours are left out: either side may hold a partial hour."""
    hours = sorted(set(flow_hourly) & set(wan_hourly))[1:-1]
    wan = sum(wan_hourly[h] for h in hours)
    if len(hours) < 3 or not wan:
        return None, len(hours)
    return sum(flow_hourly[h] for h in hours) / wan, len(hours)


def first_hour(db, start):
    """The first hour this week with matched traffic or outside lookups, or None."""
    row = db.execute("SELECT MIN(h) FROM (SELECT MIN(hour) AS h FROM usage WHERE hour >= ? "
                     "UNION ALL SELECT MIN(hour) FROM outside WHERE hour >= ?)", (int(start), int(start))).fetchone()
    return row[0]


def outside_section(db, start, end, pihole_queries):
    rows = db.execute("SELECT resolver, port, SUM(lookups) FROM outside WHERE hour >= ? AND hour < ? "
                      "GROUP BY resolver, port ORDER BY 3 DESC", (int(start), int(end))).fetchall()
    out = sum(r[2] for r in rows)
    share = pihole_queries / (pihole_queries + out) if (pihole_queries + out) else None
    return {"rows": [(r, PORT_KIND.get(p, str(p)), n) for r, p, n in rows], "outside": out, "pihole_share": share}
