from __future__ import annotations

import csv
import socket
import tempfile
import unittest
from pathlib import Path

from config_collector import cli
from config_collector.device import CiscoTelnetSession, Credentials, LoginError, clean_output
from config_collector.inventory import CommandSet, Device, InventoryError, load_commands, load_devices
from config_collector.telnet import IAC, TelnetClient

from tests.mock_device import DeviceProfile, MockDevice

CREDS = Credentials("admin", "pass", "secret")
TIMEOUTS = {"connect": 3.0, "login": 5.0, "command": 10.0}
COMMANDS = CommandSet(
    {
        "ios": ["show version", "show running-config", "show vlan brief"],
        "c1300": ["show version", "show running-config"],
    }
)
VERSION = "Cisco IOS Software, Version 15.2(7)E\r\n{host} uptime is 1 week"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SessionTest(unittest.TestCase):
    def test_ios_login_enable_and_commands(self):
        prof = DeviceProfile(kind="ios", hostname="HONTEN-SW01", outputs={"show version": VERSION})
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            s.connect(CREDS)
            self.assertEqual(s.detected_type, "ios")
            self.assertEqual(s.prompt_name, "HONTEN-SW01")
            out = s.run_command("show version")
            self.assertEqual(out, "Cisco IOS Software, Version 15.2(7)E\nHONTEN-SW01 uptime is 1 week\n")
            cfg = s.run_command("show running-config")
            self.assertTrue(cfg.startswith("Building configuration..."))
            self.assertTrue(cfg.rstrip().endswith("end"))
            self.assertIn("fake prompt line HONTEN-SW01#", cfg)
            self.assertNotIn("More", cfg)
            s.close()
        self.assertIn("enable", prof.received)
        self.assertIn("terminal length 0", prof.received)
        self.assertIn("terminal width 511", prof.received)

    def test_c1300_detect_privileged(self):
        prof = DeviceProfile(kind="c1300", hostname="umeda-sw01", start_privileged=True)
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            s.connect(CREDS)
            self.assertEqual(s.detected_type, "c1300")
            self.assertEqual(s.device_type, "c1300")
            s.close()
        self.assertNotIn("enable", prof.received)
        self.assertIn("terminal datadump", prof.received)
        self.assertNotIn("terminal length 0", prof.received)

    def test_device_type_override(self):
        prof = DeviceProfile(kind="c1300", hostname="sw", start_privileged=True)
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            s.connect(CREDS, device_type="ios")
            self.assertEqual(s.detected_type, "c1300")
            self.assertEqual(s.device_type, "ios")
            s.close()
        self.assertIn("terminal length 0", prof.received)

    def test_paging_fallback(self):
        prof = DeviceProfile(hostname="R2", start_privileged=True, ignore_paging_commands=True)
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            s.connect(CREDS)
            cfg = s.run_command("show running-config")
            s.close()
        self.assertNotIn("More", cfg)
        self.assertNotIn("\b", cfg)
        self.assertIn(" description port29", cfg)
        self.assertEqual(cfg.count("interface GigabitEthernet0/"), 29)

    def test_auth_failure(self):
        prof = DeviceProfile(password="other")
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            with self.assertRaises(LoginError):
                s.connect(CREDS)
            s.close()

    def test_enable_failure(self):
        prof = DeviceProfile(enable_password="other")
        with MockDevice(prof) as dev:
            s = CiscoTelnetSession("127.0.0.1", dev.port, 3, 5, 10)
            with self.assertRaises(LoginError):
                s.connect(CREDS)
            s.close()


class CollectDeviceTest(unittest.TestCase):
    def test_files_and_invalid_command(self):
        prof = DeviceProfile(hostname="HONTEN-RT01", outputs={"show version": VERSION})
        with MockDevice(prof) as dev, tempfile.TemporaryDirectory() as tmp:
            d = Device("001", "本店", "HONTEN-RT01", f"127.0.0.1:{dev.port}")
            r = cli.collect_device(d, CREDS, COMMANDS, Path(tmp), "261221_1200", TIMEOUTS)
            self.assertEqual(r.status, "一部NG")
            self.assertEqual(r.ng_commands, ["show vlan brief"])
            folder = Path(tmp) / "001_本店" / "261221_1200"
            names = sorted(p.name for p in folder.iterdir())
            self.assertEqual(names, ["HONTEN-RT01_show_running-config.txt",
                                     "HONTEN-RT01_show_version.txt",
                                     "HONTEN-RT01_show_vlan_brief.txt"])
            raw = (folder / "HONTEN-RT01_show_version.txt").read_bytes()
            self.assertTrue(raw.startswith(b"HONTEN-RT01#show version\r\nCisco IOS"))

    def test_connection_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Device("001", "", "X", f"127.0.0.1:{free_port()}")
            r = cli.collect_device(d, CREDS, COMMANDS, Path(tmp), "s", TIMEOUTS)
            self.assertEqual(r.status, "NG")
            self.assertIn("接続できません", r.message)


class MainTest(unittest.TestCase):
    def test_end_to_end(self):
        p1 = DeviceProfile(hostname="SW1", outputs={"show version": VERSION, "show vlan brief": "1 default active"})
        p2 = DeviceProfile(kind="c1300", hostname="SW2", start_privileged=True, outputs={"show version": VERSION})
        with MockDevice(p1) as d1, MockDevice(p2) as d2, tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "devices.csv").write_text(
                "site,site_name,hostname,ip,device_type,enabled,note\n"
                f"001,本店,SW1,127.0.0.1:{d1.port},,1,\n"
                f"002,,SW2,127.0.0.1:{d2.port},auto,,\n"
                f"003,,SW3,127.0.0.1:{free_port()},,0,対象外\n",
                encoding="cp932",
            )
            (tmp / "commands.txt").write_text("[ios]\nshow version\nshow vlan brief\n[c1300]\nshow version\n")
            rc = cli.main([str(tmp / "devices.csv"), "-c", str(tmp / "commands.txt"), "-o", str(tmp / "out")],
                          creds=CREDS)
            self.assertEqual(rc, 0)
            logs = list((tmp / "out" / "_logs").glob("*_result.csv"))
            self.assertEqual(len(logs), 1)
            with open(logs[0], encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([(r["hostname"], r["status"], r["used_type"]) for r in rows],
                             [("SW1", "OK", "ios"), ("SW2", "OK", "c1300")])
            self.assertEqual(len(list((tmp / "out" / "002").glob("*/SW2_show_version.txt"))), 1)


class InventoryTest(unittest.TestCase):
    def test_load_devices(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "d.csv"
            p.write_bytes(
                "\ufeffSite,Site_Name,Hostname,IP,Device_Type,Enabled,Note\n"
                "001,本店,R1,192.0.2.1,,1,\n"
                "# コメント,,,,,,\n"
                ",,,,,,\n"
                "002,梅田,S1,192.0.2.2,C1300,no,x\n".encode("utf-8")
            )
            devs = load_devices(p)
        self.assertEqual([d.hostname for d in devs], ["R1", "S1"])
        self.assertEqual(devs[0].device_type, "auto")
        self.assertTrue(devs[0].enabled)
        self.assertEqual(devs[1].device_type, "c1300")
        self.assertFalse(devs[1].enabled)

    def test_load_devices_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "d.csv"
            p.write_text("site,hostname,ip,device_type\n001,R1,,\n001,R2,192.0.2.1,nxos\n")
            with self.assertRaises(InventoryError) as cm:
                load_devices(p)
            self.assertIn("ip が空", str(cm.exception))
            self.assertIn("nxos", str(cm.exception))
            p.write_text("site,hostname\n001,R1\n")
            with self.assertRaises(InventoryError):
                load_devices(p)

    def test_template_and_commands_files(self):
        root = Path(__file__).resolve().parent.parent
        devs = load_devices(root / "devices_template.csv")
        self.assertEqual(len(devs), 4)
        cs = load_commands(root / "commands.txt")
        self.assertIn("show running-config", cs.for_type("ios"))
        self.assertIn("show running-config", cs.for_type("c1300"))

    def test_filter(self):
        devs = [Device("001", "本店", "R1", "1.1.1.1"), Device("002", "梅田", "R2", "1.1.1.2"),
                Device("002", "梅田", "R3", "1.1.1.3", enabled=False)]
        self.assertEqual([d.hostname for d in cli.filter_devices(devs, ["梅田"], [])], ["R2"])
        self.assertEqual([d.hostname for d in cli.filter_devices(devs, [], ["1.1.1.1"])], ["R1"])


class HelperTest(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(cli.safe_name("show ip route | include 0.0.0.0"), "show_ip_route_include_0.0.0.0")
        self.assertEqual(cli.safe_name("show running-config"), "show_running-config")

    def test_clean_output(self):
        self.assertEqual(clean_output("a\r\n\x1b[2Kb \x08\x08c\r\n"), "a\nc\n")

    def test_iac_unescape(self):
        c = TelnetClient.__new__(TelnetClient)
        c._buf, c._raw, c._eof = bytearray(), bytearray(), False
        c._raw.extend(b"ab" + bytes([IAC, IAC]) + b"c\r\x00d" + bytes([IAC]))
        c._process_raw()
        self.assertEqual(bytes(c._buf), b"ab\xffc\rd")
        self.assertEqual(bytes(c._raw), bytes([IAC]))


if __name__ == "__main__":
    unittest.main()
