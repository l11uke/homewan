"""The hourly dnsflow job: read new DNS lines and flow files, match, write, prune.

homewan run dnsflow [--dry-run]. --dry-run works on a copy of the database and
writes nothing to InfluxDB."""
import fcntl
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import influx
from . import dnslog, flows, store
from .match import Matcher

DIR = os.environ.get("DNSFLOW_DIR", "/dnsflow")
LOG_DIR = os.environ.get("PIHOLE_LOG_DIR", "/pihole-log")
BATCH_FILES = 12            # flow files matched per database commit


def settings():
    e = os.environ
    return {
        "tz": ZoneInfo(e.get("TZ") or "UTC"),
        "match_minutes": int(e.get("DNSFLOW_MATCH_MINUTES") or 60),
        "sticky_hours": int(e.get("DNSFLOW_STICKY_HOURS") or 24),
        "retention_days": int(e.get("DNSFLOW_RETENTION_DAYS") or 30),
    }


def pihole_upstreams():
    """Pi-hole's own resolvers, so its forwarded lookups are not counted as outside Pi-hole."""
    from ..pihole.api import Pihole
    with Pihole(os.environ.get("PIHOLE_URL", "http://localhost"), os.environ.get("PIHOLE_PASSWORD", "")) as ph:
        conf = ph.call("GET", "/config/dns/upstreams")
    ups = conf.get("config", {}).get("dns", {}).get("upstreams", [])
    return {u.split("#")[0].strip("[]") for u in ups if u}


def base_domain():
    try:
        from ..pihole.domains import base_domain as b
        return b
    except ImportError:          # tldextract missing: keep the last two labels
        return lambda n: ".".join((n or "").split(".")[-2:]) or None


def influx_lines(db, hours):
    lines = []
    for h in sorted(hours):
        for device, tier, b in db.execute("SELECT device, tier, SUM(bytes) FROM usage WHERE hour = ? GROUP BY device, tier", (h,)):
            lines.append(influx.line("device_traffic", {"device": device or "none", "tier": tier}, {"bytes": int(b)}, ts=h))
        for resolver, n in db.execute("SELECT resolver, SUM(lookups) FROM outside WHERE hour = ? GROUP BY resolver", (h,)):
            lines.append(influx.line("dns_outside", {"resolver": resolver}, {"lookups": int(n)}, ts=h))
    return lines


def prune(db, flow_dir, days, now):
    cut = int(now) - days * 86400
    for table, col in (("dns_query", "ts"), ("dns_answer", "ts"), ("conn", "last_ts"), ("usage", "hour"),
                       ("outside", "hour"), ("wan", "hour")):
        db.execute(f"DELETE FROM {table} WHERE {col} < ?", (cut,))
    removed = 0
    for path, _size in flows.finished_files(flow_dir):
        try:
            if os.path.getmtime(path) < cut:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    known = [r[0] for r in db.execute("SELECT path FROM flow_file")]
    db.executemany("DELETE FROM flow_file WHERE path = ?", [(p,) for p in known if not os.path.exists(p)])
    return removed


def run(db_path, flow_dir, log_dir, cfg, write=True, now=None, read_flows=flows.read, upstreams=None, log=print):
    now = now or time.time()
    db = store.connect(db_path)
    stats = {"dns_queries": 0, "dns_answers": 0, "flow_files": 0, "flows": 0, "new_connections": 0, "warnings": []}

    # 1. DNS lines
    parser = dnslog.Parser(cfg["tz"], datetime.fromtimestamp(now, cfg["tz"]))
    inode, offset = int(store.get(db, "log_inode", 0)), int(store.get(db, "log_offset", 0))
    if not os.path.exists(os.path.join(log_dir, "pihole.log")):
        raise RuntimeError(f"no pihole.log in Pi-hole's log folder ({log_dir} in the container)")
    inode, offset = dnslog.read_new(log_dir, inode, offset, parser)
    with db:
        db.executemany("INSERT INTO dns_query VALUES (?, ?, ?)", parser.queries)
        db.executemany("INSERT INTO dns_answer VALUES (?, ?, ?)", parser.answers)
        store.put(db, "log_inode", inode)
        store.put(db, "log_offset", offset)
    stats["dns_queries"], stats["dns_answers"] = len(parser.queries), len(parser.answers)

    # 2 to 6. Flow files, oldest first, a batch per commit
    if upstreams is None:
        try:
            upstreams = pihole_upstreams()
        except Exception as e:  # Pi-hole unreachable: match anyway, skip the outside count
            stats["warnings"].append(f"Pi-hole's resolvers unknown ({e}); DNS outside Pi-hole not counted this run")
            upstreams = None
    m = Matcher(db, cfg["match_minutes"], cfg["sticky_hours"], upstreams, base_domain())
    done = {p: s for p, s in db.execute("SELECT path, size FROM flow_file")}
    todo = [(p, s) for p, s in flows.finished_files(flow_dir) if done.get(p) != s]
    for i in range(0, len(todo), BATCH_FILES):
        batch, fl = todo[i:i + BATCH_FILES], []
        for p, _s in batch:
            fl.extend(read_flows(p))
        with db:
            m.add(fl)
            m.save()
            db.executemany("INSERT OR REPLACE INTO flow_file VALUES (?, ?, ?)", [(p, s, int(now)) for p, s in batch])
        stats["flow_files"] += len(batch)
        stats["flows"] += len(fl)
    stats["new_connections"] = m.new_conns
    if m.skipped:
        stats["skipped_flows"] = m.skipped

    # 7. InfluxDB: whole-hour totals for every hour touched, so rewriting is safe
    if write and m.hours:
        influx.write("network", influx_lines(db, m.hours), "INFLUX_TOKEN_DNSFLOW")

    # 8. Prune
    with db:
        stats["flow_files_removed"] = prune(db, flow_dir, cfg["retention_days"], now)
    db.close()
    return stats


def main(args):
    dry = "--dry-run" in args
    cfg = settings()
    os.makedirs(DIR, exist_ok=True)
    lock = open(os.path.join(DIR, "dnsflow.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("dnsflow: another run is still going; skipping this one")
        return 0
    db_path = os.path.join(DIR, "dnsflow.sqlite")
    t0, state = time.time(), {}
    try:
        if dry:
            tmp = tempfile.mkdtemp()
            work = os.path.join(tmp, "dnsflow.sqlite")
            if os.path.exists(db_path):
                shutil.copy(db_path, work)
            stats = run(work, os.path.join(DIR, "flows"), LOG_DIR, cfg, write=False)
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            stats = run(db_path, os.path.join(DIR, "flows"), LOG_DIR, cfg)
        state = {"ok": True, **stats}
        print("dnsflow: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in stats.items() if k != "warnings"))
        for w in stats["warnings"]:
            print(f"dnsflow: warning: {w}")
        return 0
    except Exception as e:
        state = {"ok": False, "error": str(e)}
        print(f"dnsflow: failed: {e}", file=sys.stderr)
        return 1
    finally:
        if not dry:
            state.update({"ts": int(t0), "seconds": round(time.time() - t0, 1)})
            with open(os.path.join(DIR, "last-run.json.tmp"), "w") as f:
                json.dump(state, f)
            os.replace(os.path.join(DIR, "last-run.json.tmp"), os.path.join(DIR, "last-run.json"))
