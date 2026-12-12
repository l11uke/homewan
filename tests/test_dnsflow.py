"""Tests for the dnsflow job (SPEC 8.8). Run: python3 -m unittest tests.test_dnsflow"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "images", "tools"))

from homewan_tools.dnsflow import dnslog, flows, job, store  # noqa: E402
from homewan_tools.dnsflow.flows import Flow  # noqa: E402

UTC = timezone.utc
WAN = "198.51.100.1"
# 2026-12-09 10:00:00 UTC
T0 = int(datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC).timestamp())


def logline(ts, text):
    d = datetime.fromtimestamp(ts, UTC)
    return f"{d:%b} {d.day:2d} {d:%H:%M:%S} dnsmasq[58]: {text}\n"


def up(ts, remote, rport, nbytes, lport=40000, proto=6, dur=1):
    return Flow(ts, ts + dur, proto, WAN, lport, remote, rport, 1, nbytes)


def down(ts, remote, rport, nbytes, lport=40000, proto=6, dur=1):
    return Flow(ts, ts + dur, proto, remote, rport, WAN, lport, 1, nbytes)


class ParserTests(unittest.TestCase):
    def test_cname_chain_and_types(self):
        p = dnslog.Parser(UTC, datetime(2026, 12, 13, tzinfo=UTC))
        for line in [
            logline(T0, "query[A] www.example.org from 192.0.2.10"),
            logline(T0, "reply www.example.org is <CNAME>"),
            logline(T0, "reply edge.cdn.example.net is <CNAME>"),
            logline(T0, "reply e1.cdn.example.net is 203.0.113.7"),
            logline(T0, "reply e1.cdn.example.net is 203.0.113.8"),
            logline(T0 + 1, "reply other.example.com is 203.0.113.9"),
            logline(T0 + 1, "reply other.example.com is 2001:db8::1"),
            logline(T0 + 1, "reply blocked.example is 0.0.0.0"),
            logline(T0 + 1, "reply nothing.example is NODATA-IPv4"),
            "garbage line\n",
        ]:
            p.feed(line)
        self.assertEqual(p.queries, [(T0, "192.0.2.10", "www.example.org")])
        self.assertEqual(p.answers, [(T0, "203.0.113.7", "www.example.org"), (T0, "203.0.113.8", "www.example.org"),
                                     (T0 + 1, "203.0.113.9", "other.example.com")])

    def test_year_rolls_back_for_december_in_january(self):
        p = dnslog.Parser(UTC, datetime(2027, 1, 2, tzinfo=UTC))
        p.feed("Dec 31 23:59:59 dnsmasq[58]: query[A] a.example from 192.0.2.1\n")
        self.assertEqual(datetime.fromtimestamp(p.queries[0][0], UTC).year, 2026)

    def test_local_time_zone(self):
        p = dnslog.Parser(ZoneInfo("Australia/Brisbane"), datetime(2026, 12, 13, tzinfo=UTC))
        p.feed("Dec  9 20:00:00 dnsmasq[58]: query[A] a.example from 192.0.2.1\n")
        self.assertEqual(p.queries[0][0], T0)          # 20:00 AEST = 10:00 UTC


class RotationTests(unittest.TestCase):
    def test_reads_across_rotation_and_waits_for_partial_lines(self):
        d = tempfile.mkdtemp()
        cur, old = os.path.join(d, "pihole.log"), os.path.join(d, "pihole.log.1")
        now = datetime(2026, 12, 13, tzinfo=UTC)
        with open(cur, "w") as f:
            f.write(logline(T0, "query[A] one.example from 192.0.2.1"))
        p = dnslog.Parser(UTC, now)
        ino, off = dnslog.read_new(d, 0, 0, p)
        self.assertEqual(len(p.queries), 1)
        with open(cur, "a") as f:
            f.write(logline(T0 + 1, "query[A] two.example from 192.0.2.1"))
            f.write("Dec  9 10:00:02 dnsmasq[58]: query[A] half")       # still being written
        os.rename(cur, old)
        with open(cur, "w") as f:
            f.write(logline(T0 + 3, "query[A] three.example from 192.0.2.1"))
        p = dnslog.Parser(UTC, now)
        ino, off = dnslog.read_new(d, ino, off, p)
        self.assertEqual([q[2] for q in p.queries], ["two.example", "three.example"])
        p = dnslog.Parser(UTC, now)
        self.assertEqual(dnslog.read_new(d, ino, off, p), (ino, off))
        self.assertEqual(p.queries, [])


class FlowParseTests(unittest.TestCase):
    def test_parse_nfdump_rows(self):
        text = ("2026-12-09 10:00:00.331,2026-12-09 10:00:01.000,6    ,  198.51.100.1, 40000,  203.0.113.7,   443,  3,  1500\n"
                "2026-12-09 10:00:00.331,2026-12-09 10:00:00.331,1    ,  198.51.100.1,     0,  203.0.113.7,   3.3,  1,    56\n"
                "bad line\n")
        fl = flows.parse(text)
        self.assertEqual(len(fl), 2)
        self.assertEqual((fl[0].ts, fl[0].proto, fl[0].dp, fl[0].bytes), (T0 + 0.331, 6, 443, 1500))
        self.assertEqual(fl[1].dp, 0)

    def test_finished_files_skip_current(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "2026", "12", "09"))
        for name in ("2026/12/09/nfcapd.202612091000", "nfcapd.current.123", "1970/nfcapd.197001011005"):
            os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
            open(os.path.join(d, name), "w").close()
        names = sorted(os.path.basename(p) for p, _ in flows.finished_files(d))
        self.assertEqual(names, ["nfcapd.197001011005", "nfcapd.202612091000"])


class WanTests(unittest.TestCase):
    def test_address_change_inside_the_hour(self):
        from homewan_tools.dnsflow.match import wan_addresses
        old, new = "198.51.100.1", "198.51.100.77"
        fl = [Flow(T0 + i, T0 + i, 6, old, 40000 + i, f"203.0.113.{i % 200}", 443, 1, 100) for i in range(100)]
        fl += [Flow(T0 + 1000 + i, T0 + 1000 + i, 6, f"203.0.113.{i % 200}", 443, new, 40000 + i, 1, 100) for i in range(100)]
        fl.append(Flow(T0 + 5, T0 + 5, 17, "192.168.1.5", 5353, "224.0.0.251", 5353, 1, 50))
        self.assertEqual(wan_addresses(fl), {T0: {old, new}})

    def test_one_flow_with_a_known_address(self):
        from homewan_tools.dnsflow.match import wan_addresses
        self.assertEqual(wan_addresses([down(T0, "203.0.113.7", 443, 1)], {T0: {WAN}}), {T0: {WAN}})


class JobTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.logs = os.path.join(self.dir, "logs")
        self.flowdir = os.path.join(self.dir, "flows")
        os.makedirs(self.logs)
        os.makedirs(self.flowdir)
        self.db = os.path.join(self.dir, "dnsflow.sqlite")
        self.cfg = {"tz": UTC, "match_minutes": 60, "sticky_hours": 24, "retention_days": 30}
        self.files = {}

    def write_log(self, lines):
        with open(os.path.join(self.logs, "pihole.log"), "a") as f:
            f.writelines(logline(ts, text) for ts, text in lines)

    def add_file(self, name, fl):
        path = os.path.join(self.flowdir, name)
        with open(path, "w") as f:
            f.write(name)
        self.files[path] = fl

    def run_job(self, **kw):
        return job.run(self.db, self.flowdir, self.logs, self.cfg, write=False, now=T0 + 7200,
                       read_flows=lambda p: self.files[p], upstreams={"9.9.9.9", "149.112.112.112"}, **kw)

    def usage(self):
        con = sqlite3.connect(self.db)
        rows = con.execute("SELECT device, tier, domain, remote, SUM(bytes) FROM usage GROUP BY device, tier, domain, remote").fetchall()
        con.close()
        return {(d, t, dom, r): b for d, t, dom, r, b in rows}

    def test_tiers_connections_and_outside_dns(self):
        self.write_log([
            (T0 - 10800, "query[A] old.example.com from 192.0.2.30"),          # 3 h before: sticky only
            (T0 - 10800, "reply old.example.com is 203.0.113.30"),
            (T0 - 60, "query[A] www.example.org from 192.0.2.10"),
            (T0 - 60, "reply www.example.org is <CNAME>"),
            (T0 - 60, "reply e1.cdn.example.net is 203.0.113.7"),
            (T0 - 50, "query[A] shared.example.net from 192.0.2.10"),
            (T0 - 50, "reply shared.example.net is 203.0.113.20"),
            (T0 - 40, "query[A] shared.example.net from 192.0.2.11"),
            (T0 - 40, "reply shared.example.net is 203.0.113.20"),
        ])
        self.add_file("nfcapd.202612091000", [
            down(T0, "203.0.113.7", 443, 1_000_000, lport=50001, dur=190),
            up(T0, "203.0.113.7", 443, 20_000, lport=50001),
            down(T0 + 200, "203.0.113.7", 443, 500_000, lport=50001),         # same connection continues
            down(T0 + 5, "203.0.113.20", 443, 300_000, lport=50002),           # two devices asked: probable
            down(T0 + 6, "203.0.113.30", 443, 70_000, lport=50003),            # sticky fallback
            down(T0 + 7, "203.0.113.99", 443, 9_000, lport=50004),             # never resolved
            up(T0 + 8, "9.9.9.9", 53, 80, lport=50005, proto=17),              # Pi-hole's own upstream
            up(T0 + 9, "8.8.8.8", 53, 70, lport=50006, proto=17),              # outside Pi-hole
            up(T0 + 10, "1.1.1.1", 443, 900, lport=50007),                     # DNS over HTTPS
            Flow(T0 + 11, T0 + 12, 6, "192.0.2.200", 1, "192.0.2.201", 2, 1, 5),  # touches no WAN address
        ])
        stats = self.run_job()
        self.assertEqual(stats["dns_queries"], 4)
        self.assertEqual(stats["flow_files"], 1)
        u = self.usage()
        self.assertEqual(u[("192.0.2.10", "attributed", "example.org", "")], 1_520_000)
        self.assertEqual(u[("192.0.2.11", "probable", "example.net", "")], 300_000)
        self.assertEqual(u[("192.0.2.30", "attributed", "example.com", "")], 70_000)
        self.assertEqual(u[("", "unattributed", "", "203.0.113.99")], 9_000)
        self.assertIn(("", "unattributed", "", "1.1.1.1"), u)                  # DoH bytes stay as use
        self.assertFalse(any(k[3] in ("9.9.9.9", "8.8.8.8") for k in u))      # port 53 is not use
        self.assertEqual(stats["new_connections"], 5)
        self.assertEqual(stats["skipped_flows"], 1)
        con = sqlite3.connect(self.db)
        outside = dict(((r, p), n) for r, p, n in con.execute("SELECT resolver, port, lookups FROM outside"))
        self.assertEqual(outside, {("8.8.8.8", 53): 1, ("1.1.1.1", 443): 1})
        lines = job.influx_lines(con, {T0})
        self.assertTrue(any(l.startswith("device_traffic,device=192.0.2.10,tier=attributed bytes=1520000i") for l in lines))
        self.assertTrue(any(l.startswith("dns_outside,resolver=8.8.8.8 lookups=1i") for l in lines))
        con.close()

        # A second run reads only what is new; the open connection keeps its match.
        self.write_log([(T0 + 300, "query[A] www.example.org from 192.0.2.99")])
        self.add_file("nfcapd.202612091005", [down(T0 + 320, "203.0.113.7", 443, 100, lport=50001)])
        stats = self.run_job()
        self.assertEqual((stats["dns_queries"], stats["flow_files"], stats["new_connections"]), (1, 1, 0))
        self.assertEqual(self.usage()[("192.0.2.10", "attributed", "example.org", "")], 1_520_100)

    def test_outside_not_counted_when_upstreams_unknown(self):
        self.write_log([(T0, "query[A] a.example from 192.0.2.1")])
        self.add_file("nfcapd.202612091000", [up(T0, "8.8.8.8", 53, 70, proto=17)])
        job.run(self.db, self.flowdir, self.logs, self.cfg, write=False, now=T0 + 600,
                read_flows=lambda p: self.files[p], upstreams=None)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM outside").fetchone()[0], 0)
        con.close()

    def test_prune(self):
        self.write_log([(T0, "query[A] a.example from 192.0.2.1")])
        self.add_file("nfcapd.202612091000", [down(T0, "203.0.113.5", 443, 10)])
        os.utime(os.path.join(self.flowdir, "nfcapd.202612091000"), (T0, T0))
        job.run(self.db, self.flowdir, self.logs, self.cfg, write=False, now=T0 + 31 * 86400,
                read_flows=lambda p: self.files[p], upstreams=set())
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM dns_query").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM usage").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM flow_file").fetchone()[0], 0)
        con.close()
        self.assertEqual(os.listdir(self.flowdir), [])

    def test_newer_schema_refused(self):
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO meta VALUES ('schema_version', '99')")
        con.commit()
        con.close()
        with self.assertRaises(store.NewerSchema):
            store.connect(self.db)


if __name__ == "__main__":
    unittest.main()
