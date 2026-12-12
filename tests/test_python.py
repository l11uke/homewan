"""Unit tests for the Python parts. Run: python3 -m unittest tests/test_python.py"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "images", "tools"))
sys.path.insert(0, os.path.join(ROOT, "lib", "py"))
FIX = os.path.join(ROOT, "tests", "fixtures", "tools")

from homewan_tools import influx, smart, speedtest  # noqa: E402
import render  # noqa: E402
import pihole_logdir  # noqa: E402
import dnsflow_state  # noqa: E402


class TestInfluxLine(unittest.TestCase):
    def test_escaping_and_types(self):
        ln = influx.line("speedtest", {"server": "Example Net, Brisbane", "isp": None},
                         {"download": 740.5, "bytes_used": 12, "ok": True, "note": 'a "b"', "skip": None}, ts=1700000000.9)
        self.assertEqual(ln, 'speedtest,server=Example\\ Net\\,\\ Brisbane download=740.5,bytes_used=12i,ok=true,note="a \\"b\\"" 1700000000')

    def test_no_fields(self):
        with self.assertRaises(ValueError):
            influx.line("x", {}, {"a": None})


class TestSpeedtest(unittest.TestCase):
    def test_parse(self):
        with open(os.path.join(FIX, "speedtest.json")) as f:
            tags, fields = speedtest.parse(json.load(f))
        self.assertEqual(tags, {"server": "Example Net Brisbane", "isp": "Example ISP"})
        self.assertEqual(fields["download"], 740.0)
        self.assertEqual(fields["upload"], 42.0)
        self.assertEqual(fields["ping"], 9.42)
        self.assertEqual(fields["bytes_used"], 1163000000)
        self.assertEqual(fields["packet_loss"], 0.0)

    def test_no_external_ip_stored(self):
        with open(os.path.join(FIX, "speedtest.json")) as f:
            tags, fields = speedtest.parse(json.load(f))
        self.assertNotIn("203.0.113.7", json.dumps([tags, fields]))


class TestSmart(unittest.TestCase):
    def test_parse_ata(self):
        with open(os.path.join(FIX, "smartctl-ata.json")) as f:
            fields = smart.parse(json.load(f))
        self.assertEqual(fields, {"passed": True, "temperature": 38.0, "power_on_hours": 51234,
                                  "reallocated": 2, "pending": 0, "uncorrectable": 0, "crc_errors": 14})

    def test_device_path_map(self):
        os.environ["SMART_DEVICE_PATHS"] = "ata-X:Y=/dev/sdz,usb-Q=/dev/sdq"
        try:
            self.assertEqual(smart.device_path("usb-Q"), "/dev/sdq")
        finally:
            del os.environ["SMART_DEVICE_PATHS"]


class TestRender(unittest.TestCase):
    def test_conditionals_and_values(self):
        tpl = "a={{A}}\n#%if B\nb on ${KEEP}\n#%if !C\nnot c\n#%endif\n#%endif\n#%if !B\nb off\n#%endif\n"
        self.assertEqual(render.render(tpl, {"A": "1", "B": "yes", "C": "no"}, "t"), "a=1\nb on ${KEEP}\nnot c\n")
        self.assertEqual(render.render(tpl, {"A": "1", "B": "no"}, "t"), "a=1\nb off\n")

    def test_missing_value_fails(self):
        with self.assertRaises(SystemExit):
            render.render("{{NOPE}}", {}, "t")

    def test_load_quotes(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("# c\nA='x y'\nB=z\nC=''\n")
        try:
            self.assertEqual(render.load([f.name]), {"A": "x y", "B": "z", "C": ""})
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()


class TestPiholeLogdir(unittest.TestCase):
    def test_find(self):
        mounted = [{"Name": "/ph", "Config": {"Image": "pihole/pihole:latest"},
                    "Mounts": [{"Source": "/srv/log", "Destination": "/var/log/pihole"}]}]
        inside = [{"Name": "/ph", "Config": {"Image": "pihole/pihole:2026.04.0"}, "Mounts": []}]
        other = [{"Name": "/db", "Config": {"Image": "influxdb:2.7"}, "Mounts": []}]
        self.assertEqual(pihole_logdir.find(json.dumps(mounted)), "mounted /srv/log")
        self.assertEqual(pihole_logdir.find(json.dumps(inside)), "unmounted ph")
        old = pihole_logdir.TEST
        pihole_logdir.TEST = True
        try:
            self.assertEqual(pihole_logdir.find(json.dumps(other)), "none")
            self.assertEqual(pihole_logdir.find(""), "none")
            self.assertEqual(pihole_logdir.find("not json"), "none")
        finally:
            pihole_logdir.TEST = old

    def test_check(self):
        old = pihole_logdir.TEST
        pihole_logdir.TEST = False
        try:
            with tempfile.TemporaryDirectory() as d:
                self.assertTrue(pihole_logdir.check(d).startswith("FAIL there is no pihole.log"))
                with open(os.path.join(d, "pihole.log"), "w") as f:
                    f.write("Dec  9 20:37:51 dnsmasq[58]: reply example.org is NODATA-IPv4\n")
                self.assertIn("query logging", pihole_logdir.check(d))
                with open(os.path.join(d, "pihole.log"), "a") as f:
                    f.write("Dec  9 20:37:52 dnsmasq[58]: reply cdn.example.net is 203.0.113.7\n")
                self.assertEqual(pihole_logdir.check(d), "OK Dec 9 20:37:52")
                os.utime(os.path.join(d, "pihole.log"), (1, 1))
                self.assertTrue(pihole_logdir.check(d).startswith("STALE "))
        finally:
            pihole_logdir.TEST = old


class TestDnsflowState(unittest.TestCase):
    def test_summary(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "last-run.json")
            self.assertEqual(dnsflow_state.summary(p), "NONE")
            with open(p, "w") as f:
                json.dump({"ok": True, "ts": 1000, "flow_files": 12, "new_connections": 900, "seconds": 4.2}, f)
            self.assertEqual(dnsflow_state.summary(p, now=1000 + 600),
                             "OK last run 10 min ago: 12 flow files, 900 new connections, 4.2s")
            self.assertTrue(dnsflow_state.summary(p, now=1000 + 3 * 3600).startswith("FAIL last run was 180 min ago"))
            with open(p, "w") as f:
                json.dump({"ok": False, "ts": 1000, "error": "no pihole.log"}, f)
            self.assertEqual(dnsflow_state.summary(p, now=1060), "FAIL last run 1 min ago failed: no pihole.log")
