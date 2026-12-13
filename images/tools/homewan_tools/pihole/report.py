"""The weekly Pi-hole email (SPEC 8.7): health and totals, threats blocked, devices,
new and unknown devices, new domains and categories.

python -m homewan_tools pihole-report [--dry-run]
"""
import html
import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..report import mail
from ..report.settings import Settings, _int, _list
from . import categories
from .api import GRAVITY_STATUSES, BLOCKED_STATUSES, NeedsPassword, Pihole, PiholeError
from .domains import base_domain

STATE_DIR = os.environ.get("HOMEWAN_STATE_DIR", "/state")
OVERRIDES = os.environ.get("HOMEWAN_CATEGORIES", "/etc/homewan/categories.csv")
WEEK = timedelta(days=7)
GRAVITY_STALE_DAYS = 14
HISTORY_MIN_WEEKS = 2


@dataclass
class Device:
    ip: str
    queries: int = 0
    blocked: int = 0
    threats: int = 0
    first: float = 0.0
    names: Counter = field(default_factory=Counter)
    domains: Counter = field(default_factory=Counter)        # full domain -> queries
    bases: Counter = field(default_factory=Counter)          # base domain -> queries
    threat_domains: Counter = field(default_factory=Counter)
    gravity: Counter = field(default_factory=Counter)        # (domain, list_id) -> blocks by a block list

    @property
    def name(self):
        return self.names.most_common(1)[0][0] if self.names else ""


@dataclass
class Week:
    devices: dict
    threat_domains: dict                                     # domain -> Counter(ip)


def scan(rows):
    """One pass over the week's queries. Threats are worked out afterwards (attribute)."""
    devices = {}
    for q in rows:
        client = q.get("client") or {}
        ip = client.get("ip") or "?"
        d = devices.get(ip) or devices.setdefault(ip, Device(ip))
        t = float(q.get("time") or 0)
        d.first = t if not d.first else min(d.first, t)
        d.queries += 1
        if client.get("name"):
            d.names[client["name"]] += 1
        domain = (q.get("domain") or "").lower()
        d.domains[domain] += 1
        b = base_domain(domain)
        if b:
            d.bases[b] += 1
        status = q.get("status") or ""
        if status in BLOCKED_STATUSES:
            d.blocked += 1
            if status in GRAVITY_STATUSES:
                d.gravity[(domain, q.get("list_id"))] += 1
    return Week(devices, defaultdict(Counter))


MAX_LOOKUPS = 5000


def attribute(week, threat_ids, known_ids, lookup):
    """Mark gravity blocks from threat lists. A query's list_id names the list when it is a
    known list ID (as Pi-hole documents); otherwise (Pi-hole 6.x records -3) the blocked
    domain is looked up in Pi-hole's list search. Returns how many domains went unchecked."""
    cache, unchecked = {}, 0
    for d in week.devices.values():
        for (domain, lid), n in d.gravity.items():
            if str(lid) in known_ids:
                hit = str(lid) in threat_ids
            else:
                if domain not in cache:
                    if len(cache) >= MAX_LOOKUPS:
                        unchecked += 1
                        continue
                    cache[domain] = {str(i) for i in lookup(domain)}
                hit = bool(cache[domain] & threat_ids)
            if hit:
                d.threats += n
                d.threat_domains[domain] += n
                week.threat_domains[domain][d.ip] += n
    return unchecked


def cached_lookup(ph, path, now):
    """Pi-hole list search, remembered for a week in path (blocklists change slowly)."""
    try:
        with open(path) as f:
            data = json.load(f)
        if now - data.get("at", 0) > 7 * 86400:
            data = {}
    except (OSError, ValueError, TypeError):      # TypeError: no path (tests, previews without state)
        data = {}
    memo = data.get("domains", {})
    state = {"at": data.get("at", now), "domains": memo, "changed": False}

    def lookup(domain):
        if domain not in memo:
            memo[domain] = sorted(str(i) for i in ph.search(domain))
            state["changed"] = True
        return memo[domain]

    def save():
        if state["changed"] and path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "w") as f:
                json.dump({"at": state["at"], "domains": memo}, f)
            os.replace(path + ".tmp", path)
    return lookup, save


# ---------- history ----------

def history_path():
    return os.path.join(STATE_DIR, "pihole", "history.json")


def load_history():
    try:
        with open(history_path()) as f:
            return json.load(f).get("weeks", [])
    except (OSError, ValueError):
        return []


def save_history(weeks):
    path = history_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump({"weeks": weeks}, f)
    os.replace(path + ".tmp", path)


def prior_weeks(weeks, now):
    """Stored weeks that ended at least 3 days before now, so a second run in one week does not count itself."""
    cut = now.timestamp() - 3 * 86400
    return [w for w in weeks if w.get("end", 0) <= cut]


def next_history(weeks, now, week, keep):
    entry = {"end": now.timestamp(), "clients": sorted(week.devices),
             "domains": {ip: sorted(d.bases) for ip, d in week.devices.items()}}
    return (prior_weeks(weeks, now) + [entry])[-max(keep, 1):]


# ---------- formatting ----------

def esc(x):
    return html.escape(str(x))


def table(headers, rows, align=None):
    align = align or ["left"] * len(headers)
    th = "".join(f'<th style="text-align:{a};padding:4px 8px;border-bottom:1px solid #ccc">{esc(h)}</th>' for h, a in zip(headers, align))
    trs = "".join("<tr>" + "".join(f'<td style="text-align:{a};padding:4px 8px">{esc(c)}</td>' for c, a in zip(r, align)) + "</tr>" for r in rows)
    return f'<table style="border-collapse:collapse;font-size:14px">{f"<tr>{th}</tr>"}{trs}</table>'


def plain_table(headers, rows):
    lines = ["  " + " | ".join(str(h) for h in headers)]
    lines += ["  " + " | ".join(str(c) for c in r) for r in rows]
    return lines


def pct(part, whole):
    return f"{100 * part / whole:.1f}%" if whole else "-"


def change(now_v, before):
    if not before:
        return "new" if now_v else "-"
    return f"{100 * (now_v - before) / before:+.0f}%"


def label(d, names):
    return d.name or names.get(d.ip) or d.ip


# ---------- the report ----------

def build(ph, s, now, history, cache_dir=None, overrides=None):
    """Returns (subject, plain, html, new_history). Raises PiholeError when Pi-hole cannot be read."""
    tz = s.tz
    end, start = now, now - WEEK
    threat_ids = set(_list(s.get("PIHOLE_THREAT_LISTS")))
    keep = _int(s.get("PIHOLE_NEW_DOMAIN_WEEKS"), 4) or 4

    version, blocking, summary = ph.version(), ph.blocking(), ph.summary()
    this_sum = ph.db_summary(start.timestamp(), end.timestamp())
    last_sum = ph.db_summary((start - WEEK).timestamp(), start.timestamp())
    last_clients = {c.get("ip"): c.get("count", 0) for c in ph.db_top_clients((start - WEEK).timestamp(), start.timestamp())}
    lists = {str(x.get("id")): x for x in ph.lists()}
    group_names = {g.get("id"): g.get("name", str(g.get("id"))) for g in ph.groups()}
    comment_names, groups_of = {}, {}
    for c in ph.clients():
        key = str(c.get("client", ""))
        groups_of[key] = c.get("groups") or [0]
        if c.get("comment"):
            comment_names[key] = c["comment"]
    week = scan(ph.queries(start.timestamp(), end.timestamp()))
    lookup, save_lookups = cached_lookup(ph, os.path.join(os.path.dirname(cache_dir), "listmatch.json") if cache_dir else None, now.timestamp())
    unchecked = attribute(week, threat_ids, set(lists), lookup) if threat_ids else 0
    save_lookups()
    devs = sorted(week.devices.values(), key=lambda d: -d.queries)

    warnings, sections, text = [], [], []

    def section(title, body_html, body_text, note=None):
        sections.append(f"<h3>{esc(title)}</h3>{f'<p>{esc(note)}</p>' if note else ''}{body_html}")
        text.extend(["", title.upper()] + ([note] if note else []) + body_text)

    # 0. warnings
    if blocking != "enabled":
        warnings.append(f"Blocking is {blocking}: Pi-hole is answering without blocking anything.")
    grav = summary.get("gravity", {})
    last_update = grav.get("last_update")
    if last_update and (now.timestamp() - float(last_update)) > GRAVITY_STALE_DAYS * 86400:
        warnings.append(f"Blocklists last updated {datetime.fromtimestamp(float(last_update), tz):%-d %b %Y}: run 'pihole -g' or check Pi-hole's update schedule.")

    # 1. health and totals
    q_now, q_then = this_sum.get("sum_queries", 0), last_sum.get("sum_queries", 0)
    b_now, b_then = this_sum.get("sum_blocked", 0), last_sum.get("sum_blocked", 0)
    rows = [
        ("Queries", f"{q_now:,}", f"{q_then:,}", change(q_now, q_then)),
        ("Blocked", f"{b_now:,}", f"{b_then:,}", change(b_now, b_then)),
        ("Blocked share", pct(b_now, q_now), pct(b_then, q_then), ""),
        ("Devices", f"{len(week.devices)}", f"{len(last_clients)}", change(len(week.devices), len(last_clients))),
    ]
    threat_desc = ", ".join(f"{lists[i].get('comment') or lists[i].get('address')}" for i in sorted(threat_ids) if i in lists) or "none chosen"
    upd = datetime.fromtimestamp(float(last_update), tz).strftime("%-d %b") if last_update else "unknown"
    note = (f"Pi-hole {version}, blocking {blocking}. {grav.get('domains_being_blocked', 0):,} domains on the blocklists, "
            f"updated {upd}. Threat lists: {threat_desc}.")
    section("Health and totals", table(["", "This week", "Last week", "Change"], rows, ["left", "right", "right", "right"]),
            plain_table(["", "This week", "Last week", "Change"], rows), note)

    # 2. threats blocked
    total_threats = sum(d.threats for d in devs)
    if not threat_ids:
        section("Threats blocked", "", [], "No threat lists chosen. Pick them with: sudo homewan reconfigure")
    elif not total_threats:
        section("Threats blocked", "", [], "None this week.")
    else:
        per = [(label(d, comment_names), d.ip, d.threats, len(d.threat_domains)) for d in devs if d.threats]
        per.sort(key=lambda r: -r[2])
        top = sorted(week.threat_domains.items(), key=lambda kv: -sum(kv[1].values()))[:10]
        trows = [(dom, sum(c.values()), ", ".join(label(week.devices[ip], comment_names) for ip, _ in c.most_common()))
                 for dom, c in top]
        h = (table(["Device", "IP", "Blocks", "Domains"], per, ["left", "left", "right", "right"])
             + "<p><b>Top threat domains</b></p>" + table(["Domain", "Blocks", "Asked by"], trows, ["left", "right", "left"]))
        section("Threats blocked", h,
                plain_table(["Device", "IP", "Blocks", "Domains"], per) + ["", "  Top threat domains"] + plain_table(["Domain", "Blocks", "Asked by"], trows),
                f"{total_threats:,} queries blocked by the threat lists."
                + (f" {unchecked:,} blocked domains were not checked (over {MAX_LOOKUPS:,})." if unchecked else ""))

    # 3. devices
    def groups_label(ip):
        return ", ".join(group_names.get(g, str(g)) for g in groups_of.get(ip, [0]))
    def shown(d):
        lb = label(d, comment_names)
        return "(no name)" if lb == d.ip else lb
    drows = [(shown(d), d.ip, groups_label(d.ip), f"{d.queries:,}", pct(d.blocked, d.queries), d.threats,
              change(d.queries, last_clients.get(d.ip, 0))) for d in devs]
    hdr = ["Device", "IP", "Groups", "Queries", "Blocked", "Threats", "vs last week"]
    section("Devices", table(hdr, drows, ["left", "left", "left", "right", "right", "right", "right"]), plain_table(hdr, drows))

    # 4. new and unknown devices
    prior = prior_weeks(history, now)
    known = {ip for w in prior for ip in w.get("clients", [])}
    have_history = bool(prior)
    picked = [d for d in devs if (have_history and d.ip not in known) or not label(d, comment_names) or label(d, comment_names) == d.ip]
    if picked:
        hs, ts = "", []
        for d in picked:
            why = []
            if have_history and d.ip not in known:
                why.append("new this week")
            if label(d, comment_names) == d.ip:
                why.append("no name")
            first = datetime.fromtimestamp(d.first, tz).strftime("%a %-d %b %H:%M")
            title = f"{shown(d)} at {d.ip}: {', '.join(why)}; first query {first}; {d.queries:,} queries"
            top = [(dom, n) for dom, n in d.domains.most_common(10)]
            hs += f"<p><b>{esc(title)}</b></p>" + table(["Domain", "Queries"], top, ["left", "right"])
            ts += ["", "  " + title] + plain_table(["Domain", "Queries"], top)
        note = None if have_history else "New devices start next week, once homewan has a week of history; devices without a name are shown now."
        section("New and unknown devices", hs, ts, note)
    else:
        section("New and unknown devices", "", [], "None this week." if have_history else
                "Every device has a name. New devices start next week, once homewan has a week of history.")

    # 5. new domains
    if len(prior) < HISTORY_MIN_WEEKS:
        section("New domains", "", [], f"Building history: {len(prior)} of {HISTORY_MIN_WEEKS} weeks.")
    else:
        recent = prior[-keep:]
        hs, ts, any_new = "", [], False
        for d in devs:
            if d.ip not in known:
                continue                                    # a new device: everything is new, shown above
            seen = set()
            for w in recent:
                seen.update(w.get("domains", {}).get(d.ip, []))
            new = Counter({b: n for b, n in d.bases.items() if b not in seen})
            if not new:
                continue
            any_new = True
            top = new.most_common(5)
            title = f"{label(d, comment_names)}: {len(new)} new"
            hs += f"<p><b>{esc(title)}</b></p>" + table(["Domain", "Queries"], top, ["left", "right"])
            ts += ["", "  " + title] + plain_table(["Domain", "Queries"], top)
        section("New domains", hs, ts if any_new else [],
                f"Base domains each device asked for this week and not in the previous {len(recent)} weeks." if any_new else "None this week.")

    # 6. categories
    all_bases = {b for d in devs for b in d.bases}
    missing = categories.refresh(cache_dir) if cache_dir else []
    cats = categories.classify(all_bases, cache_dir, overrides) if cache_dir else {b: categories.UNCATEGORISED for b in all_bases}
    house, per_dev = Counter(), {}
    for d in devs:
        c = Counter()
        for b, n in d.bases.items():
            c[cats.get(b, categories.UNCATEGORISED)] += n
        per_dev[d.ip] = c
        house.update(c)
    total = sum(house.values())
    hrows = [(cat, f"{n:,}", pct(n, total)) for cat, n in house.most_common()]
    prows = []
    for d in devs:
        c = per_dev[d.ip]
        tops = [(cat, n) for cat, n in c.most_common() if cat != categories.UNCATEGORISED][:3]
        prows.append((label(d, comment_names), "; ".join(f"{cat} {pct(n, d.queries)}" for cat, n in tops) or "-",
                      pct(c.get(categories.UNCATEGORISED, 0), d.queries)))
    note = ("What the domains are known for, from public lists. A category describes the domain, not what anyone did. "
            "Shares are of each device's queries; local names and reverse lookups make up the rest.")
    if missing:
        note += f" {len(missing)} of {len(categories.SOURCES)} lists could not be downloaded this week."
    h = (table(["Category", "Queries", "Share"], hrows, ["left", "right", "right"])
         + "<p><b>Top categories per device</b></p>" + table(["Device", "Top categories", "Uncategorised"], prows, ["left", "left", "right"]))
    section("Categories", h, plain_table(["Category", "Queries", "Share"], hrows) + ["", "  Top categories per device"]
            + plain_table(["Device", "Top categories", "Uncategorised"], prows), note)

    # 7 and 8. Traffic by device from DNS (SPEC 8.8.5). A failure here costs these two
    # sections only: the rest of the report still goes out, with a warning.
    if s.get("DNSFLOW") == "yes":
        names = dict(comment_names)
        names.update({d.ip: label(d, comment_names) for d in devs})
        try:
            dnsflow_sections(section, warnings, s, start.timestamp(), end.timestamp(), names,
                             lambda a, b: ph.db_summary(a, b).get("sum_queries", 0))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never fatal
            warnings.append(f"The traffic-by-device sections could not be built: {e}")

    new_devices = sum(1 for d in devs if have_history and d.ip not in known)
    bits = [f"{total_threats} threat{'s' if total_threats != 1 else ''} blocked"]
    if new_devices:
        bits.append(f"{new_devices} new device{'s' if new_devices != 1 else ''}")
    subject = f"homewan Pi-hole: {', '.join(bits)}" + (f" ({len(warnings)} warning{'s' if len(warnings) > 1 else ''})" if warnings else "")
    return (subject, *render(s, start, end, warnings, sections, text), next_history(history, now, week, keep))


def wan_hourly(s, start, end):
    """ntopng's WAN bytes per hour, keyed by the hour's start (aggregateWindow labels the end)."""
    from ..report.queries import Source
    src = Source(s)
    try:
        df = src.wan_hourly(datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc))
    finally:
        src.close()
    # Column access by name: itertuples() renames columns that start with an underscore.
    return {int(t.timestamp()) - 3600: float(v or 0) for t, v in zip(df["_time"], df["_value"])}


def dnsflow_sections(section, warnings, s, start, end, names, pihole_count, db_path=None, wan_source=wan_hourly):
    """pihole_count(start, end): Pi-hole's client queries in that span, so its share covers the
    same hours as the outside lookups."""
    from ..dnsflow import report as dr
    db = dr.open_ro(db_path or os.environ.get("DNSFLOW_DB", "/dnsflow/dnsflow.sqlite"))
    try:
        u = dr.usage_section(db, start, end, names, base_domain)
        since = dr.first_hour(db, start)
        o = dr.outside_section(db, start, end, pihole_count(since, end) if since is not None else 0)
    finally:
        db.close()

    title = "Internet use by device"
    if not u["total"]:
        since = f" Matching started {datetime.fromtimestamp(u['first'], s.tz):%-d %b %H:%M}." if u.get("first") else ""
        section(title, "", [], "No traffic matched this week yet." + since)
    else:
        t = u["total"]
        tiers = u["tiers"]
        share = (f"Total internet use {dr.size(t)}: {pct(tiers.get('attributed', 0), t)} attributed to one device, "
                 f"{pct(tiers.get('probable', 0), t)} probable, {pct(tiers.get('unattributed', 0), t)} unattributed.")
        hdr = ["Device", "Attributed", "Probable", "Top domains"]
        rows = [(name, dr.size(a), dr.size(pr), "; ".join(f"{d} {dr.size(b)}" for d, b in tops))
                for name, a, pr, tops in u["devices"]]
        rhdr = ["Address", "Unattributed", "Last name seen"]
        rrows = [(ip, dr.size(b), n or "-") for ip, b, n in u["remotes"]]
        try:
            share_c, hours = dr.completeness(u["hourly"], wan_source(s, start, end))
            if share_c is None:
                check = "Capture check: not enough hours recorded by both ntopng and the flow capture yet."
            else:
                check = f"Capture check: the flow records hold {share_c:.1%} of ntopng's WAN bytes over {hours} hours."
                if not dr.COMPLETE_LOW <= share_c <= dr.COMPLETE_HIGH:
                    warnings.append(f"The flow capture recorded {share_c:.0%} of ntopng's WAN bytes this week; "
                                    "traffic by device may be incomplete (sudo homewan doctor).")
        except Exception as e:  # noqa: BLE001
            check = f"Capture check unavailable: {e}"
        note = ("Attribution comes from DNS: each connection is credited to the device that looked up its address. "
                "Probable means several devices looked up the same name; the most recent is shown.")
        h = (f"<p>{esc(share)}</p>" + table(hdr, rows, ["left", "right", "right", "left"])
             + f"<p>Unattributed: {esc(dr.size(u['unattributed']))}. Top addresses:</p>"
             + table(rhdr, rrows, ["left", "right", "left"]) + f"<p style=\"color:#666\">{esc(check)}</p>")
        txt = ([f"  {share}"] + plain_table(hdr, rows) + ["", f"  Unattributed: {dr.size(u['unattributed'])}. Top addresses:"]
               + plain_table(rhdr, rrows) + ["", f"  {check}"])
        section(title, h, txt, note)

    title = "DNS outside Pi-hole"
    if o["pihole_share"] is None:
        section(title, "", [], "No lookups recorded this week.")
        return
    span = "this week" if since <= start + 3600 else f"since {datetime.fromtimestamp(since, s.tz):%-d %b %H:%M}"
    lead = (f"Pi-hole answered {o['pihole_share']:.1%} of lookups {span}; "
            f"{o['outside']:,} went to other resolvers.")
    hdr = ["Resolver", "Kind", "Lookups"]
    rows = [(r, k, f"{n:,}") for r, k, n in o["rows"]]
    note = ("One resolver with a steady rate around the clock usually means the router's own connection checks. "
            "The mirror cannot tell which device sent the rest.")
    section(title, f"<p>{esc(lead)}</p>" + (table(hdr, rows, ["left", "left", "right"]) if rows else ""),
            [f"  {lead}"] + (plain_table(hdr, rows) if rows else []), note)


def render(s, start, end, warnings, sections, text):
    tz = s.tz
    period = f"{start.astimezone(tz):%-d %b} to {end.astimezone(tz):%-d %b %Y}"
    warn_html = "".join(f'<p style="color:#b00"><b>Warning:</b> {esc(w)}</p>' for w in warnings)
    body = (f'<html><body style="font-family:sans-serif;max-width:760px">'
            f"<h2>homewan Pi-hole report</h2><p>{esc(period)}</p>{warn_html}{''.join(sections)}"
            f'<p style="color:#666;font-size:12px">Sent by homewan from Pi-hole at {esc(s.get("PIHOLE_URL"))}.</p></body></html>')
    plain = "\n".join([f"homewan Pi-hole report, {period}", ""] + [f"WARNING: {w}" for w in warnings] + text)
    return plain, body


def failure_email(s, now, error):
    start = now - WEEK
    plain, body = render(s, start, now, [f"homewan could not read Pi-hole at {s.get('PIHOLE_URL')}: {error}"], [], [])
    return "homewan Pi-hole: Pi-hole unreachable", plain, body


def main(args):
    s = Settings()
    dry = "--dry-run" in args
    now = datetime.now(timezone.utc)
    history = load_history()
    cache = os.path.join(STATE_DIR, "pihole", "lists")
    new_history = None
    try:
        with Pihole(s.get("PIHOLE_URL"), os.environ.get("PIHOLE_PASSWORD", "")) as ph:
            subject, plain, body, new_history = build(ph, s, now, history, cache, categories.load_overrides(OVERRIDES))
    except (PiholeError, NeedsPassword) as e:
        subject, plain, body = failure_email(s, now, e)
    msg = mail.build(s, subject, plain, body)
    if dry:
        outdir = os.path.join(STATE_DIR, "report-preview")
        os.makedirs(outdir, exist_ok=True)
        mail.save(msg, os.path.join(outdir, "pihole-report.eml"))
        print(f"OK: Pi-hole report saved to {outdir}/pihole-report.eml (not sent): {subject}")
        return 0
    mail.send(s, msg)
    if new_history is not None:
        save_history(new_history)
    print(f"OK: Pi-hole report sent to {', '.join(s.report_to)}: {subject}")
    return 0
