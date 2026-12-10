"""reconnect 的记账回归：只允许把真正在线的网络地址写进 data/addr。"""
import importlib.util
import socket
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "device.py").exists():
    ROOT = Path.cwd()


def load_subject(addr_file: Path):
    config = types.ModuleType("config")
    config.SHOT_DIR = Path(tempfile.mkdtemp())
    config.PKG = "cn.xuexi.android"
    config.ADDR_FILE = addr_file
    with patch.dict(sys.modules, {"config": config}):
        spec = importlib.util.spec_from_file_location("_device_under_test", ROOT / "device.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class ReconnectRemembersOnlineSerial(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addr = self.tmp / "addr"
        self.subject = load_subject(self.addr)
        self.subject._scan_ports = lambda host: []

    def test_wrong_candidate_not_persisted(self):
        self.addr.write_text("10.0.0.1:33429")
        with patch.object(self.subject.subprocess, "run"), \
             patch.object(self.subject, "_serials",
                          side_effect=lambda: ["10.0.0.9:38855"]):
            self.assertTrue(self.subject.reconnect())
        self.assertEqual(self.addr.read_text(), "10.0.0.9:38855")

    def test_online_candidate_is_persisted(self):
        self.addr.write_text("10.0.0.9:38855")
        with patch.object(self.subject.subprocess, "run"), \
             patch.object(self.subject, "_serials",
                          side_effect=lambda: ["10.0.0.9:38855"]):
            self.assertTrue(self.subject.reconnect())
        self.assertEqual(self.addr.read_text(), "10.0.0.9:38855")

    def test_usb_only_keeps_previous_address(self):
        self.addr.write_text("10.0.0.9:38855")
        with patch.object(self.subject.subprocess, "run"), \
             patch.object(self.subject, "_serials", side_effect=lambda: ["USB0000000000001"]):
            self.assertTrue(self.subject.reconnect())
        self.assertEqual(self.addr.read_text(), "10.0.0.9:38855")

    def test_nothing_online_stays_offline(self):
        self.addr.write_text("10.0.0.1:33429")
        with patch.object(self.subject.subprocess, "run"), \
             patch.object(self.subject, "_serials", side_effect=lambda: []):
            self.assertFalse(self.subject.reconnect())
        self.assertEqual(self.addr.read_text(), "10.0.0.1:33429")


class ScanCandidatesAreBounded(unittest.TestCase):
    """防火墙整段 accept 的主机会吐出上百个候选，把预检拖成空转。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addr = self.tmp / "addr"
        self.addr.write_text("10.0.0.1:30001")
        self.subject = load_subject(self.addr)

    def _listener(self, hang: bool) -> int:
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        held = []

        def serve():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                if hang:
                    held.append(conn)
                else:
                    conn.close()

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(srv.close)
        return srv.getsockname()[1]

    def test_silent_ports_are_dropped(self):
        live = self._listener(hang=False)
        silent = self._listener(hang=True)
        self.assertEqual(self.subject._adb_like("127.0.0.1", [live, silent]), [live])

    def test_scanned_candidates_are_capped(self):
        self.subject._scan_ports = lambda host: list(range(30000, 30100))
        self.subject._adb_like = lambda host, ports: list(ports)
        tried = []

        def fake_run(cmd, *args, **kwargs):
            tried.append(cmd[-1])

        with patch.object(self.subject.subprocess, "run", side_effect=fake_run), \
             patch.object(self.subject, "_serials", side_effect=lambda: []):
            self.assertFalse(self.subject.reconnect())
        scanned = [t for t in tried if t.startswith("10.0.0.1:30")]
        self.assertEqual(len(scanned), self.subject.MAX_SCAN_PER_HOST)

    def test_port_sink_host_is_skipped(self):
        self.subject._scan_ports = lambda host: list(range(30000, 30000 + self.subject.MAX_OPEN_PORTS + 1))
        self.subject._adb_like = lambda host, ports: self.fail("端口全收的主机不该进入筛选")
        tried = []

        def fake_run(cmd, *args, **kwargs):
            tried.append(cmd[-1])

        with patch.object(self.subject.subprocess, "run", side_effect=fake_run), \
             patch.object(self.subject, "_serials", side_effect=lambda: []):
            self.assertFalse(self.subject.reconnect())
        self.assertEqual([t for t in tried if t.startswith("10.0.0.1:")], ["10.0.0.1:30001"])

    def test_budget_stops_connect_loop(self):
        self.subject._scan_ports = lambda host: []
        self.subject.RECONNECT_BUDGET = 0
        with patch.object(self.subject.subprocess, "run",
                          side_effect=AssertionError("预算耗尽后不该再连")), \
             patch.object(self.subject, "_serials", side_effect=AssertionError("同上")):
            self.assertFalse(self.subject.reconnect())


if __name__ == "__main__":
    unittest.main()
