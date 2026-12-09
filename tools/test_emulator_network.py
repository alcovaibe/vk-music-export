import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import emulator_network as net


def dump(caps="INTERNET&VALIDATED", default=100):
    return (f"Active default network: {default}\n"
            f"  NetworkAgentInfo{{network{{100}} nc{{[ Transports: WIFI Capabilities: {caps} ]}}}}\n"
            "  NetworkAgentInfo{network{101} nc{[ Transports: CELLULAR Capabilities: INTERNET&VALIDATED ]}}\n")


class EmulatorNetworkTests(unittest.TestCase):
    def test_resolver_selection(self):
        servers = net.candidates(["nameserver 127.0.0.53\nnameserver 168.63.129.16\nnameserver ::1\n",
                                  "nameserver 168.63.129.16\nnameserver 10.1.2.3\nnameserver bad\n"])
        self.assertEqual(servers, ["168.63.129.16", "10.1.2.3"])
        probe = lambda server, name: server == "168.63.129.16" or (server == "8.8.8.8" and name == net.NAMES[0])
        self.assertEqual(net.select_dns(servers, probe), ["168.63.129.16"])
        self.assertEqual(net.select_dns(servers, lambda *_: False), [])

    def test_dns_requires_successful_matching_answer(self):
        good = struct.pack("!HHHHHH", 42, 0x8180, 1, 1, 0, 0)
        self.assertTrue(net.valid_dns_response(good, 42))
        self.assertFalse(net.valid_dns_response(good, 43))
        self.assertFalse(net.valid_dns_response(b"short", 42))
        for flags, answers in [(0x0100, 1), (0x8183, 1), (0x8380, 1), (0x8180, 0)]:
            self.assertFalse(net.valid_dns_response(struct.pack("!HHHHHH", 42, flags, 1, answers, 0, 0), 42))
        self.assertIn(b"\x03www\x06google\x03com\x00", net.query_packet("www.google.com", 42))

    def test_only_default_validated_network_counts(self):
        self.assertTrue(net.active_validated(dump()))
        self.assertFalse(net.active_validated(dump("INTERNET&NOT_VALIDATED")))
        self.assertFalse(net.active_validated(dump("INTERNET")))
        self.assertFalse(net.active_validated(dump(default=102)))
        self.assertTrue(net.active_validated(dump("INTERNET", default=101)))
        self.assertFalse(net.active_validated("Active default network: none"))

    def test_ready_does_not_change_healthy_emulator(self):
        with tempfile.TemporaryDirectory() as root:
            shell = Mock(side_effect=["1", dump(), dump()])
            net.ready(Path(root), shell, Mock())
            self.assertEqual(shell.call_count, 3)
            self.assertTrue((Path(root)/"connectivity-preflight.txt").exists())

    def test_reconnect_once_and_fail_if_unvalidated(self):
        with tempfile.TemporaryDirectory() as root:
            shell = Mock(side_effect=lambda *args: "1" if args[0] == "getprop" else dump("INTERNET") if args[0] == "dumpsys" else "")
            with self.assertRaisesRegex(RuntimeError, "CI environment"):
                net.ready(Path(root), shell, Mock())
            calls = [call.args for call in shell.call_args_list]
            self.assertEqual(calls.count(("svc", "wifi", "disable")), 1)
            self.assertEqual(calls.count(("svc", "wifi", "enable")), 1)

    def test_physical_device_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            shell = Mock(return_value="0")
            with self.assertRaisesRegex(RuntimeError, "disposable"):
                net.ready(Path(root), shell, Mock())
            shell.assert_called_once_with("getprop", "ro.kernel.qemu")


if __name__ == "__main__":
    unittest.main()
