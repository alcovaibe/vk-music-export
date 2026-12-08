from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import emulator_heap as heap


class EmulatorHeapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.props = {"ro.kernel.qemu": "1", "ro.build.version.sdk": "29",
                      "ro.debuggable": "1", heap.PROP: "", "dalvik.vm.heapsize": "512m"}
        self.uid = "2000"
        self.accept = True
        self.run = Mock(side_effect=self.command)

    def command(self, *args):
        if args[:2] == ("shell", "getprop"):
            return self.props.get(args[2], "")
        if args == ("shell", "id", "-u"):
            return self.uid
        if args == ("root",):
            self.uid = "0"
        if args == ("unroot",):
            self.uid = "2000"
        if args[:2] == ("shell", "setprop") and self.accept:
            self.props[args[2]] = args[3]
        return ""

    def test_repairs_missing_limit_and_restarts_runtime(self):
        heap.prepare(self.path, self.run)
        calls = [call.args for call in self.run.call_args_list]
        self.assertLess(calls.index(("shell", "setprop", heap.PROP, "128m")), calls.index(("shell", "stop")))
        self.assertLess(calls.index(("shell", "stop")), calls.index(("shell", "start")))
        self.assertLess(calls.index(("shell", "start")), calls.index(("unroot",)))
        self.assertEqual(self.uid, "2000")
        self.assertEqual((self.path / "heap-growth-before.txt").read_text(), "\n")
        self.assertEqual((self.path / "heap-growth-after.txt").read_text(), "128m\n")

    def test_healthy_limit_is_not_modified(self):
        self.props[heap.PROP] = "192m"
        heap.prepare(self.path, self.run)
        self.assertNotIn(("root",), [call.args for call in self.run.call_args_list])
        self.assertEqual(self.props[heap.PROP], "192m")

    def test_physical_device_or_wrong_api_rejected(self):
        for name, value in (("ro.kernel.qemu", "0"), ("ro.build.version.sdk", "34")):
            original = self.props[name]
            self.props[name] = value
            with self.assertRaisesRegex(RuntimeError, "disposable"):
                heap.prepare(self.path, self.run)
            self.props[name] = original
        self.assertNotIn(("root",), [call.args for call in self.run.call_args_list])

    def test_failed_property_readback_does_not_run_tests(self):
        self.accept = False
        with self.assertRaisesRegex(RuntimeError, "not applied"):
            heap.prepare(self.path, self.run)
        self.assertEqual(self.uid, "2000")
        self.assertNotIn(("shell", "stop"), [call.args for call in self.run.call_args_list])

    def test_invalid_maximum_refused(self):
        self.props["dalvik.vm.heapsize"] = "64m"
        with self.assertRaisesRegex(RuntimeError, "maximum heap"):
            heap.prepare(self.path, self.run)
        self.assertNotIn(("root",), [call.args for call in self.run.call_args_list])

    def test_low_limit_is_repaired(self):
        self.props[heap.PROP] = "16m"
        heap.prepare(self.path, self.run)
        self.assertEqual(self.props[heap.PROP], "128m")


if __name__ == "__main__":
    unittest.main()
