"""离线验证已配对的同一台 Android 设备重连。"""

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import config
import device
import portable

OLD = "192.0.2.15:30001"
NEW = "192.0.2.15:30002"
OTHER = "192.0.2.18:40001"
ID = hashlib.sha256(b"serial").hexdigest()


class DeviceAddress(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.addr = self.path / "addr"
        self.addr.write_text(OLD)
        self.binding = self.path / "device.id"
        self.binding.write_text(ID)
        for ctx in (
            patch.multiple(config, DEVICE_SERIAL="", DATA_DIR=self.path, create=True),
            patch.multiple(device, ADDR_FILE=self.addr, SERIAL=None, ACTIVE=False),
            patch.object(device.time, "sleep"),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.online = self.stub(device, "_serials", return_value=[])
        self.ident = self.stub(portable, "identity", return_value=ID)
        self.run = self.stub(device.subprocess, "run", return_value=Mock(stdout=""))

    def stub(self, owner, name, **kwargs):
        ctx = patch.object(owner, name, **kwargs)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def test_port_change(self):
        config.DEVICE_SERIAL = OLD
        self.online.side_effect = [[], [], [], [NEW]]
        self.run.return_value.stdout = "adb-serial-x _adb-tls-connect._tcp. " + NEW
        self.assertEqual(device.serial(), NEW)
        self.assertEqual(self.addr.read_text(), NEW)

    def test_new_ip_same_service(self):
        self.run.return_value.stdout = "adb-serial-x _adb-tls-connect._tcp " + OTHER
        self.assertEqual(device._addresses(OLD, ID), [OTHER])

    def test_pairing_and_foreign_services_ignored(self):
        self.run.return_value.stdout = (
            "adb-other-x _adb-tls-connect._tcp "
            + OTHER
            + "\nadb-serial-x _adb-tls-pairing._tcp "
            + NEW
        )
        self.assertEqual(device._addresses(OLD, ID), [])

    def test_wrong_id_does_not_change_cache(self):
        self.online.return_value = [NEW]
        self.ident.return_value = "different"
        with self.assertRaises(RuntimeError):
            device.serial()
        self.assertEqual(self.addr.read_text(), OLD)
        self.assertIsNone(device.SERIAL)

    def test_usb_preserves_network(self):
        self.online.return_value = ["usb"]
        self.assertEqual(device.serial(), "usb")
        self.assertEqual(self.addr.read_text(), OLD)

    def test_multiple_transports_ambiguous(self):
        self.online.return_value = ["usb", OLD]
        with self.assertRaises(RuntimeError):
            device.serial()

    def test_matching_device_among_other_devices(self):
        self.online.return_value = [NEW, OTHER]
        self.ident.side_effect = lambda addr: ID if addr == NEW else "other"
        self.assertEqual(device.serial(), NEW)

    def test_explicit_usb_never_falls_back(self):
        config.DEVICE_SERIAL = "usb"
        self.online.return_value = [OLD]
        with self.assertRaises(RuntimeError):
            device.serial()

    def test_alias_is_one_device(self):
        self.online.return_value = ["adb-serial-xyz._adb-tls-connect._tcp", NEW]
        self.assertEqual(device.serial(), NEW)

    def test_connect_timeout_validated(self):
        self.online.side_effect = [[], [OLD]]
        self.run.side_effect = subprocess.TimeoutExpired("adb", 5)
        self.assertEqual(device.serial(), OLD)

    def test_no_discovery_without_binding(self):
        self.binding.unlink()
        with self.assertRaises(RuntimeError):
            device.serial()
        self.run.assert_called_once()

    def test_monitor_does_not_write_new_address(self):
        self.online.side_effect = [[], [], [], [NEW]]
        self.run.return_value.stdout = "adb-serial-x _adb-tls-connect._tcp. " + NEW
        self.assertEqual(device._serial(remember=False), NEW)
        self.assertEqual(self.addr.read_text(), OLD)

    def test_no_server_during_preflight(self):
        self.online.side_effect = RuntimeError("ADB server unavailable")
        with patch.object(portable, "on_transport_error", device.check_transport):
            with self.assertRaises(device.Disconnected):
                device._serial()

    def test_duplicate_addresses_bounded(self):
        self.run.return_value.stdout = (
            "adb-serial-x _adb-tls-connect._tcp " + NEW + "\n"
        ) * 10
        with patch.object(device, "_direct_addresses", return_value=[]), self.assertRaises(RuntimeError):
            device.serial()
        self.assertEqual(
            [
                c.args[0][-1]
                for c in self.run.call_args_list
                if c.args[0][1] == "connect"
            ],
            [OLD, NEW],
        )

    def test_invalid_port_not_used(self):
        for value in ["192.0.2.1:0", "192.0.2.1:65536", "-x", "192.0.2.1:80 foo"]:
            self.assertIsNone(device._endpoint(value))

    def test_direct_lookup_after_empty_broadcast(self):
        self.online.side_effect = [[], [], [], [], [NEW]]
        with patch.object(device, "_direct_addresses", return_value=[NEW]) as lookup:
            self.assertEqual(device.serial(), NEW)
            lookup.assert_called_once_with(OLD, ID)
        self.assertEqual(self.addr.read_text(), NEW)

    def test_direct_dns_service_filter(self):
        import dns.message
        import dns.rrset
        service = "_adb-tls-connect._tcp.local."
        reply = dns.message.make_response(dns.message.make_query(service, "PTR"))
        for name, port in [("adb-serial-a", 30001), ("adb-serial-a\\032\\0402\\041", 30002),
                           ("adb-foreign-b", 30003)]:
            instance = name + "." + service
            reply.answer.append(dns.rrset.from_text(service, 10, "IN", "PTR", instance))
            reply.additional.append(dns.rrset.from_text(instance, 10, "IN", "SRV",
                                                       f"0 0 {port} phone.local."))
        with patch("socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.recv.return_value = reply.to_wire()
            self.assertEqual(device._direct_addresses(OLD, ID), [NEW, OLD])
            sock.connect.assert_called_once_with(("192.0.2.15", 5353))
            sock.recv.return_value = b"broken"
            self.assertEqual(device._direct_addresses(OLD, ID), [])
            sock.recv.side_effect = TimeoutError()
            self.assertEqual(device._direct_addresses(OLD, ID), [])

    def test_no_direct_query_without_private_bound_address(self):
        with patch("socket.socket") as factory:
            for saved, binding in [(OLD, ""), ("8.8.8.8:12345", ID), (None, ID)]:
                self.assertEqual(device._direct_addresses(saved, binding), [])
            factory.assert_not_called()

    def test_lost_back_response_never_sends_a_second_key(self):
        with (
            patch.object(device, "key", side_effect=subprocess.TimeoutExpired("adb", 30)) as key,
            patch.object(device, "ensure_resolution") as verify,
            patch.object(device, "activity", return_value=device.PKG + "/.HomeActivity"),
        ):
            device.back_to_feed()
            verify.assert_called_once()
            key.assert_called_once_with(4)

    def test_back_timeout_on_another_screen_stops(self):
        with (
            patch.object(device, "key", side_effect=subprocess.TimeoutExpired("adb", 30)) as key,
            patch.object(device, "ensure_resolution"),
            patch.object(device, "activity", return_value="other/.HomeActivity"),
        ):
            with self.assertRaises(RuntimeError):
                device.back_to_feed()
            key.assert_called_once_with(4)
