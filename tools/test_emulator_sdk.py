import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('check-emulator-sdk.sh').resolve()

class EmulatorSdkTest(unittest.TestCase):
    def check_sdk(self, expected, actual, full):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            adb = root / 'adb'
            adb.write_text('#!/bin/bash\ncase "$3" in\nro.build.version.sdk) echo "$ACTUAL_API";;\nro.build.version.sdk_full) echo "$ACTUAL_FULL";;\n*) exit 1;;\nesac\n')
            adb.chmod(0o755)
            report = root / 'report.txt'
            env = dict(os.environ, PATH=td + os.pathsep + os.environ['PATH'],
                       ACTUAL_API=actual, ACTUAL_FULL=full)
            result = subprocess.run(['bash', str(SCRIPT), expected, str(report)], env=env,
                                    capture_output=True, text=True)
            return result.returncode, report.read_text().strip() if report.exists() else None

    def test_exact_qpr2(self):
        self.assertEqual(self.check_sdk('37.2', '37', '37.2'), (0, '37.2'))

    def test_other_minor_or_missing_property_fails_closed(self):
        for full in ('37', '37.0', '37.1', '37.3', ''):
            with self.subTest(full=full):
                self.assertEqual(self.check_sdk('37.2', '37', full), (2, None))

    def test_older_api_and_base_37(self):
        self.assertEqual(self.check_sdk('29', '29', ''), (0, '29'))
        self.assertEqual(self.check_sdk('37.0', '37', '37'), (0, '37.0'))
        self.assertEqual(self.check_sdk('37.0', '37', '37.2'), (2, None))
