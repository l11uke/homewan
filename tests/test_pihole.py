"""Tests for the Pi-hole report, against a fake Pi-hole.
Run from the repo root: python3 -m unittest tests.test_pihole"""
import email
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "images", "tools"))

from homewan_tools.pihole import api, categories, report  # noqa: E402
from homewan_tools.pihole.domains import base_domain  # noqa: E402
from homewan_tools.report.settings import Settings  # noqa: E402

NOW = datetime(2026, 11, 30, 8, 5, tzinfo=timezone.utc)
T = NOW.timestamp()
ENV = {"TZ": "Australia/Brisbane", "PIHOLE_URL": "http://localhost:8080", "PIHOLE_THREAT_LISTS": "2",
       "REPORT_TO": "a@example.com", "SMTP_FROM": "b@example.com", "PIHOLE_NEW_DOMAIN_WEEKS": "4"}


def q(ip, domain, status="FORWARDED", list_id=None, name="", t=None):
    return {"time": t or T - 3600, "domain": domain, "status": status, "list_id": list_id,
            "client": {"ip": ip, "name": name}}


QUERIES = (
    [q("10.0.0.10", "www.google.com", name="desk-pc")] * 50
    + [q("10.0.0.10", "doubleclick.net", "GRAVITY", 1, name="desk-pc")] * 5          # ad list: blocked, not a threat
    + [q("10.0.0.10", "evil.example.ru", "GRAVITY", 2, name="desk-pc")] * 3          # threat list, by list_id
    + [q("10.0.0.10", "bad.example.net", "GRAVITY", -3, name="desk-pc")] * 2         # list_id unknown: looked up
    + [q("10.0.0.10", "tracker.example.com", "GRAVITY", -3, name="desk-pc")] * 2     # looked up: ad list only
    + [q("10.0.0.10", "brand-new.example.org", name="desk-pc")] * 4
    + [q("10.0.0.51", "lgtvsdp.com", name="living-tv")] * 30
    + [q("10.0.0.51", "evil.example.ru", "GRAVITY_CNAME", 2, name="living-tv")]
    + [q("10.0.0.119", "gateway.icloud.com", t=T - 7200)] * 20                      # no name
    + [q("10.0.0.119", "api.whatsapp.net", t=T - 7000)] * 6
    + [q("10.0.0.10", "13.0.0.10.in-addr.arpa", name="desk-pc")]
)


class FakePihole:
    def __init__(self, queries=QUERIES, blocking="enabled", gravity_age_days=2):
        self._queries, self._blocking, self.gravity_age = queries, blocking, gravity_age_days

    def version(self): return "v6.6"
    def blocking(self): return self._blocking
    def summary(self): return {"gravity": {"domains_being_blocked": 509220, "last_update": T - self.gravity_age * 86400}}

    def db_summary(self, start, end):
        if start >= T - 7 * 86400 - 1:
            return {"sum_queries": len(self._queries), "sum_blocked": 9, "percent_blocked": 7.6, "total_clients": 3}
        return {"sum_queries": 100, "sum_blocked": 10, "percent_blocked": 10.0, "total_clients": 2}

    def db_top_clients(self, start, end, blocked=False):
        return [{"ip": "10.0.0.10", "name": "desk-pc", "count": 40}, {"ip": "10.0.0.51", "name": "living-tv", "count": 60}]

    def lists(self):
        return [{"id": 1, "address": "https://example.com/ads.txt", "comment": "Ads"},
                {"id": 2, "address": "https://example.com/tif.txt", "comment": "Threat feed"}]

    def groups(self): return [{"id": 0, "name": "Default"}, {"id": 2, "name": "Ads"}]
    def clients(self): return [{"client": "10.0.0.10", "comment": "desk-pc", "groups": [0, 2]}]
    def queries(self, start, end): return iter(self._queries)

    searched = []

    def search(self, domain):
        self.searched.append(domain)
        return {2} if domain == "bad.example.net" else {1}


def week(end_ts, clients, domains):
    return {"end": end_ts, "clients": clients, "domains": domains}


OLD = [week(T - 14 * 86400, ["10.0.0.10", "10.0.0.51"], {"10.0.0.10": ["google.com", "doubleclick.net"], "10.0.0.51": ["lgtvsdp.com"]}),
       week(T - 7 * 86400, ["10.0.0.10", "10.0.0.51"], {"10.0.0.10": ["google.com"], "10.0.0.51": ["lgtvsdp.com"]})]


def build(history, fake=None, cache=None, overrides=None):
    return report.build(fake or FakePihole(), Settings(env=dict(ENV)), NOW, history, cache, overrides)


class DomainTests(unittest.TestCase):
    def test_base_domain(self):
        self.assertEqual(base_domain("a.b.example.co.uk"), "example.co.uk")
        self.assertEqual(base_domain("WWW.Google.com."), "google.com")
        for local in ("kitchen-tablet", "13.1.168.192.in-addr.arpa", "_dns.resolver.arpa", "nas.lan", "pi.hole", ""):
            self.assertIsNone(base_domain(local), local)


class ScanTests(unittest.TestCase):
    def test_counts_and_threats(self):
        w = report.scan(QUERIES)
        looked = []
        unchecked = report.attribute(w, {"2"}, {"1", "2"}, lambda d: looked.append(d) or ({"2"} if d == "bad.example.net" else {"1"}))
        pc, tv, phone = w.devices["10.0.0.10"], w.devices["10.0.0.51"], w.devices["10.0.0.119"]
        self.assertEqual((pc.queries, pc.blocked, pc.threats, unchecked), (67, 12, 5, 0))
        self.assertEqual((tv.threats, phone.threats, phone.name), (1, 0, ""))
        self.assertEqual(dict(w.threat_domains["evil.example.ru"]), {"10.0.0.10": 3, "10.0.0.51": 1})
        self.assertEqual(dict(w.threat_domains["bad.example.net"]), {"10.0.0.10": 2})
        self.assertEqual(sorted(looked), ["bad.example.net", "tracker.example.com"])   # known list IDs need no lookup
        self.assertNotIn("in-addr.arpa", " ".join(pc.bases))
        self.assertEqual(phone.first, T - 7200)

    def test_lookup_cap(self):
        w = report.scan([q("1", f"d{i}.example.com", "GRAVITY", -3) for i in range(5)])
        with mock.patch.object(report, "MAX_LOOKUPS", 3):
            self.assertEqual(report.attribute(w, {"2"}, {"2"}, lambda d: {"2"}), 2)
        self.assertEqual(w.devices["1"].threats, 3)

    def test_cached_lookup(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "listmatch.json")
        fake = FakePihole(); fake.searched = []
        look, save = report.cached_lookup(fake, path, T)
        look("bad.example.net"); look("bad.example.net"); save()
        self.assertEqual(fake.searched, ["bad.example.net"])
        look, save = report.cached_lookup(fake, path, T + 3600)
        self.assertEqual(look("bad.example.net"), ["2"])
        self.assertEqual(fake.searched, ["bad.example.net"])            # remembered
        look, save = report.cached_lookup(fake, path, T + 8 * 86400)
        look("bad.example.net")
        self.assertEqual(len(fake.searched), 2)                         # a week later: asked again


class ReportTests(unittest.TestCase):
    def test_first_week(self):
        subject, plain, html, hist = build([])
        self.assertEqual(subject, "homewan Pi-hole: 6 threats blocked")
        self.assertIn("Building history: 0 of 2 weeks", plain)
        self.assertIn("New devices start next week", plain)
        self.assertIn("(no name) at 10.0.0.119: no name", plain)       # unknown devices are shown from week one
        self.assertIn("gateway.icloud.com | 20", plain)
        self.assertEqual(len(hist), 1)
        self.assertEqual(set(hist[0]["domains"]["10.0.0.51"]), {"lgtvsdp.com", "example.ru"})

    def test_sections_with_history(self):
        subject, plain, html, hist = build(OLD)
        self.assertEqual(subject, "homewan Pi-hole: 6 threats blocked, 1 new device")
        # threats: per device and top domains, ads list excluded
        self.assertIn("6 queries blocked by the threat lists.", plain)
        self.assertIn("bad.example.net | 2 | desk-pc", plain)
        self.assertNotIn("tracker.example.com | 2", plain.split("DEVICES")[0])
        self.assertIn("evil.example.ru | 4 | desk-pc, living-tv", plain)
        self.assertNotIn("doubleclick.net | 5 | desk-pc", plain.split("DEVICES")[0])
        # devices: groups from client entries, change from last week
        self.assertIn("desk-pc | 10.0.0.10 | Default, Ads | 67 | 17.9% | 5 | +68%", plain)
        self.assertIn("living-tv | 10.0.0.51 | Default | 31", plain)
        self.assertIn("(no name) | 10.0.0.119 | Default | 26 | 0.0% | 0 | new", plain)
        # new device with its top domains
        self.assertIn("(no name) at 10.0.0.119: new this week, no name", plain)
        # new domains: base domains not seen in earlier weeks; the new device is left out
        nd = plain.split("NEW DOMAINS")[1].split("CATEGORIES")[0]
        self.assertIn("desk-pc: 4 new", nd)
        self.assertIn("example.org | 4", nd)
        self.assertIn("example.ru | 3", nd)
        self.assertNotIn("google.com", nd)
        self.assertNotIn("10.0.0.119", nd)
        self.assertIn("living-tv: 1 new", nd)
        self.assertIn("<h3>Categories</h3>", html)
        self.assertEqual(len(hist), 3)

    def test_rerun_in_same_week_does_not_count_itself(self):
        _, _, _, hist = build(OLD)
        later = NOW + timedelta(hours=2)
        h2 = report.next_history(hist, later, report.scan(QUERIES), 4)
        self.assertEqual(len(h2), 3)                           # replaced this week's entry, did not add one
        self.assertEqual(report.prior_weeks(hist, later), OLD)

    def test_history_keeps_n_weeks(self):
        many = [week(T - (i + 1) * 7 * 86400, [], {}) for i in range(8)][::-1]
        _, _, _, hist = build(many)
        self.assertEqual(len(hist), 4)
        self.assertEqual(hist[-1]["end"], T)

    def test_no_threat_lists_and_warnings(self):
        env = dict(ENV, PIHOLE_THREAT_LISTS="")
        subject, plain, html, _ = report.build(FakePihole(blocking="disabled", gravity_age_days=30), Settings(env=env), NOW, [], None, None)
        self.assertIn("No threat lists chosen", plain)
        self.assertIn("WARNING: Blocking is disabled", plain)
        self.assertIn("WARNING: Blocklists last updated", plain)
        self.assertTrue(subject.endswith("(2 warnings)"))
        self.assertTrue(subject.startswith("homewan Pi-hole: 0 threats blocked"))

    def test_failure_email(self):
        subject, plain, html = report.failure_email(Settings(env=dict(ENV)), NOW, "cannot reach Pi-hole")
        self.assertEqual(subject, "homewan Pi-hole: Pi-hole unreachable")
        self.assertIn("could not read Pi-hole at http://localhost:8080", plain)


class CategoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, sid, lines):
        with open(os.path.join(self.cache, sid + ".txt"), "w") as f:
            f.write("\n".join(lines) + "\n")

    def test_classify_order_subdomains_and_overrides(self):
        self.write("blp-ads", ["# comment", "doubleclick.net", "lgtvsdp.com"])
        self.write("hz-lgwebos", ["*.lgtvsdp.com"])
        self.write("blp-gambling", ["0.0.0.0 example.ru"])
        cats = categories.classify({"doubleclick.net", "lgtvsdp.com", "example.ru", "google.com", "mine.com"},
                                   self.cache, {"mine.com": "Family"})
        self.assertEqual(cats["doubleclick.net"], "Ads")
        self.assertEqual(cats["lgtvsdp.com"], "Device telemetry: LG webOS")   # earlier source wins
        self.assertEqual(cats["example.ru"], "Gambling")
        self.assertEqual(cats["google.com"], categories.UNCATEGORISED)
        self.assertEqual(cats["mine.com"], "Family")

    def test_refresh_downloads_stale_and_keeps_cache_on_failure(self):
        calls = []

        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def ok(url):
            calls.append(url)
            return R(b"example.com\n")
        self.assertEqual(categories.refresh(self.cache, opener=ok), [])
        self.assertEqual(len(calls), len(categories.SOURCES))
        calls.clear()
        self.assertEqual(categories.refresh(self.cache, opener=ok), [])       # fresh: nothing downloaded
        self.assertEqual(calls, [])

        def fail(url):
            raise OSError("offline")
        later = time.time() + 8 * 86400
        self.assertEqual(categories.refresh(self.cache, now=later, opener=fail), [])   # old copies still used
        empty = tempfile.mkdtemp()
        self.assertEqual(len(categories.refresh(empty, opener=fail)), len(categories.SOURCES))

    def test_overrides_file(self):
        p = os.path.join(self.cache, "categories.csv")
        with open(p, "w") as f:
            f.write("# my categories\ndomain,category\nSchool.edu.au,School\n")
        self.assertEqual(categories.load_overrides(p), {"school.edu.au": "School"})
        self.assertEqual(categories.load_overrides(os.path.join(self.cache, "none.csv")), {})

    def test_report_uses_categories(self):
        self.write("hz-lgwebos", ["lgtvsdp.com"])
        with mock.patch.object(categories, "refresh", return_value=["blp-ads"]):
            _, plain, _, _ = build(OLD, cache=self.cache)
        cat = plain.split("CATEGORIES")[1]
        self.assertIn("Device telemetry: LG webOS | 30", cat)
        self.assertIn("living-tv | Device telemetry: LG webOS 96.8% | 3.2%", cat)
        self.assertIn("Shares are of each device's queries", cat)
        self.assertIn("1 of", cat)                                # one list could not be downloaded


class ApiTests(unittest.TestCase):
    def opener(self, routes, seen):
        class R(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def op(req, timeout):
            seen.append((req.get_method(), req.full_url, req.get_header("X-ftl-sid")))
            path = req.full_url.split("/api", 1)[1].split("?")[0]
            status, body = routes(req.get_method(), path, req.full_url)
            if status >= 400:
                raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(body).encode()))
            r = R(json.dumps(body).encode())
            r.status = status
            return r
        return op

    def test_session_and_paging(self):
        seen = []
        page = [{"time": 1, "domain": "a.com", "client": {"ip": "1"}}] * 3

        def routes(method, path, url):
            if path == "/auth" and method == "POST":
                return 200, {"session": {"valid": True, "sid": "S"}}
            if path == "/auth":
                return 204, {}
            if path == "/queries":
                return 200, {"queries": page if "start=0" in url or "start=3" in url else page[:1], "cursor": 99}
            return 404, {}
        with api.Pihole("http://pi:8080", "pw", opener=self.opener(routes, seen)) as ph:
            rows = list(ph.queries(0, 10, page=3))
        self.assertEqual(len(rows), 7)
        qs = [u for m, u, s in seen if "/queries" in u]
        self.assertIn("disk=true", qs[0])
        self.assertIn("cursor=99", qs[1])
        self.assertTrue(all(s == "S" for m, u, s in seen[1:4]))
        self.assertEqual(seen[-1][0], "DELETE")

    def test_bad_bytes_and_control_characters_are_tolerated(self):
        class R(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        body = b'{"queries":[{"domain":"caf\xd0.example","client":{"ip":"1","name":"tab\there"}}]}'
        ph = api.Pihole("http://pi", opener=lambda req, t: R(body))
        rows = list(ph.queries(0, 1, page=10))
        self.assertEqual(rows[0]["domain"], "caf\ufffd.example")
        self.assertEqual(rows[0]["client"]["name"], "tab\there")

    def test_html_reply_names_the_address_and_broken_json_does_not(self):
        class R(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with self.assertRaisesRegex(api.PiholeError, "web address"):
            api.Pihole("http://pi", opener=lambda req, t: R(b"<html>nginx</html>")).version()
        with self.assertRaisesRegex(api.PiholeError, "could not be read"):
            api.Pihole("http://pi", opener=lambda req, t: R(b'{"version": ')).version()

    def test_needs_password(self):
        seen = []
        with self.assertRaises(api.NeedsPassword):
            with api.Pihole("http://pi", opener=self.opener(lambda m, p, u: (200, {"session": {"valid": False}}), seen)):
                pass
        with self.assertRaises(api.NeedsPassword):
            api.Pihole("http://pi", opener=self.opener(lambda m, p, u: (401, {}), seen)).call("GET", "/stats/summary")

    def test_unreachable(self):
        def op(req, timeout):
            raise urllib.error.URLError("refused")
        with self.assertRaisesRegex(api.PiholeError, "cannot reach Pi-hole"):
            api.Pihole("http://pi", opener=op).version()


class MainTests(unittest.TestCase):
    def test_dry_run_saves_and_keeps_history(self):
        tmp = tempfile.mkdtemp()
        with mock.patch.object(report, "STATE_DIR", tmp), mock.patch.dict(os.environ, ENV), \
                mock.patch.object(report, "Pihole", lambda url, pw: _Ctx(_fresh())), \
                mock.patch.object(categories, "refresh", return_value=[]):
            self.assertEqual(report.main(["--dry-run"]), 0)
        with open(os.path.join(tmp, "report-preview", "pihole-report.eml"), "rb") as f:
            msg = email.message_from_bytes(f.read())
        self.assertEqual(msg["Subject"], "homewan Pi-hole: 6 threats blocked")
        self.assertFalse(os.path.exists(os.path.join(tmp, "pihole", "history.json")))

    def test_send_saves_history_and_failure_still_emails(self):
        tmp = tempfile.mkdtemp()
        sent = []
        with mock.patch.object(report, "STATE_DIR", tmp), mock.patch.dict(os.environ, ENV), \
                mock.patch.object(report, "Pihole", lambda url, pw: _Ctx(_fresh())), \
                mock.patch.object(categories, "refresh", return_value=[]), \
                mock.patch.object(report.mail, "send", lambda s, m: sent.append(m)):
            report.main([])
        self.assertTrue(os.path.exists(os.path.join(tmp, "pihole", "history.json")))

        def down(url, pw):
            raise api.PiholeError("cannot reach Pi-hole at http://localhost:8080/api: refused")
        with mock.patch.object(report, "STATE_DIR", tmp), mock.patch.dict(os.environ, ENV), \
                mock.patch.object(report, "Pihole", down), \
                mock.patch.object(report.mail, "send", lambda s, m: sent.append(m)):
            report.main([])
        self.assertEqual(sent[-1]["Subject"], "homewan Pi-hole: Pi-hole unreachable")
        with open(os.path.join(tmp, "pihole", "history.json")) as f:
            self.assertEqual(len(json.load(f)["weeks"]), 1)


def _fresh():
    """A FakePihole whose blocklists updated 2 days before the real clock, which main() reads."""
    return FakePihole(gravity_age_days=(T - time.time()) / 86400 + 2)


class _Ctx:
    def __init__(self, fake): self.fake = fake
    def __enter__(self): return self.fake
    def __exit__(self, *a): return False


if __name__ == "__main__":
    unittest.main()


class DnsflowSectionTests(unittest.TestCase):
    """Report sections 7 and 8 (SPEC 8.8.5), from a small dnsflow database."""

    def count(self, a, b):
        self.counted = (a, b)
        return 9000

    def make_db(self):
        from homewan_tools.dnsflow import store
        d = tempfile.mkdtemp()
        path = os.path.join(d, "dnsflow.sqlite")
        db = store.connect(path)
        h = int(T) // 3600 * 3600 - 6 * 3600
        with db:
            for i in range(5):
                db.execute("INSERT INTO usage VALUES (?, '10.0.0.10', 'attributed', 'steamcontent.com', '', ?)", (h + i * 3600, 2_000_000_000))
                db.execute("INSERT INTO usage VALUES (?, '10.0.0.51', 'probable', 'netflix.com', '', ?)", (h + i * 3600, 300_000_000))
                db.execute("INSERT INTO usage VALUES (?, '', 'unattributed', '', '203.0.113.9', ?)", (h + i * 3600, 100_000_000))
            db.execute("INSERT INTO dns_answer VALUES (?, '203.0.113.9', 'cdn.example.net')", (h,))
            db.execute("INSERT INTO outside VALUES (?, '8.8.8.8', 53, 900)", (h,))
            db.execute("INSERT INTO outside VALUES (?, '1.1.1.1', 443, 100)", (h,))
        db.close()
        return path, h

    def run_sections(self, path, wan):
        out, warnings = [], []
        report.dnsflow_sections(lambda title, h, txt, note=None: out.append((title, h, "\n".join(txt), note)),
                                warnings, Settings(env=dict(ENV)), T - 7 * 86400, T, {"10.0.0.10": "leah-pc"},
                                self.count, db_path=path, wan_source=lambda s, a, b: wan)
        return out, warnings

    def test_sections(self):
        path, h = self.make_db()
        wan = {h + i * 3600: 2_400_000_000 for i in range(5)}
        out, warnings = self.run_sections(path, wan)
        self.assertEqual([o[0] for o in out], ["Internet use by device", "DNS outside Pi-hole"])
        use = out[0][2]
        self.assertIn("Total internet use 12.0 GB: 83.3% attributed to one device, 12.5% probable, 4.2% unattributed.", use)
        self.assertIn("leah-pc | 10.0 GB | - | steamcontent.com 10.0 GB", use)
        self.assertIn("10.0.0.51 | - | 1.5 GB | netflix.com 1.5 GB", use)
        self.assertIn("203.0.113.9 | 500 MB | example.net", use)
        self.assertIn("Capture check: the flow records hold 100.0% of ntopng's WAN bytes over 3 hours.", use)
        self.assertEqual(warnings, [])
        dns = out[1][2]
        self.assertIn("Pi-hole answered 90.0% of lookups since 30 Nov 12:00; 1,000 went to other resolvers.", dns)
        self.assertEqual(self.counted, (h, T))        # Pi-hole counted over the same hours
        self.assertIn("8.8.8.8 | DNS | 900", dns)
        self.assertIn("1.1.1.1 | DNS over HTTPS | 100", dns)

    def test_low_capture_warns(self):
        path, h = self.make_db()
        out, warnings = self.run_sections(path, {h + i * 3600: 4_000_000_000 for i in range(5)})
        self.assertEqual(len(warnings), 1)
        self.assertIn("recorded 60% of ntopng's WAN bytes", warnings[0])

    def test_capture_check_failure_is_a_note(self):
        path, h = self.make_db()
        out, warnings = [], []

        def broken(s, a, b):
            raise RuntimeError("database unreachable")
        report.dnsflow_sections(lambda title, h, txt, note=None: out.append("\n".join(txt)), warnings,
                                Settings(env=dict(ENV)), T - 7 * 86400, T, {}, self.count, db_path=path, wan_source=broken)
        self.assertIn("Capture check unavailable: database unreachable", out[0])
        self.assertEqual(warnings, [])

    def test_report_survives_a_missing_database(self):
        env = dict(ENV, DNSFLOW="yes")
        with mock.patch.dict(os.environ, {"DNSFLOW_DB": "/nonexistent/dnsflow.sqlite"}):
            subject, plain, html, _ = report.build(_fresh(), Settings(env=env), datetime.fromtimestamp(time.time(), timezone.utc), [], None, None)
        self.assertIn("WARNING: The traffic-by-device sections could not be built", plain)
        self.assertIn("CATEGORIES", plain)
        self.assertTrue(subject.endswith("(1 warning)"))

    def test_off_by_default(self):
        _, plain, _, _ = build([])
        self.assertNotIn("INTERNET USE BY DEVICE", plain)


class WanHourlyTests(unittest.TestCase):
    def test_reads_underscore_columns(self):
        import pandas as pd
        df = pd.DataFrame({"_time": [pd.Timestamp("2026-11-30T09:00:00Z")], "_value": [123.0]})

        class FakeSource:
            def __init__(self, s):
                pass

            def wan_hourly(self, a, b):
                return df

            def close(self):
                pass
        with mock.patch("homewan_tools.report.queries.Source", FakeSource):
            got = report.wan_hourly(Settings(env=dict(ENV)), T - 3600, T)
        self.assertEqual(got, {int(pd.Timestamp("2026-11-30T08:00:00Z").timestamp()): 123.0})

    def test_size(self):
        from homewan_tools.dnsflow.report import size
        self.assertEqual([size(0), size(80), size(4_000), size(5e6), size(1.25e9)], ["-", "<1 KB", "4 KB", "5 MB", "1.2 GB"])
