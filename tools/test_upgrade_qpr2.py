import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('upgrade-check-qpr2.sh').resolve()

class UpgradeQpr2Test(unittest.TestCase):
    def run_upgrade(self, fail):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'tools').mkdir()
            shutil.copyfile(SCRIPT, root/'tools/upgrade-check-qpr2.sh')
            (root/'tools/check-emulator-sdk.sh').write_text('printf "37.2\\n" > "$2"\n')
            for baseline in ('stable','oldest'):
                d=root/'upgrade-results'/baseline
                d.mkdir(parents=True)
                (d/'result.txt').write_text('PASS: API 36\n')
            (root/'release-output').mkdir()
            (root/'release-output/upgrade-check.txt').write_text('PASS: API 36\n')
            (root/'tools/upgrade-check-all.sh').write_text(
                'mkdir -p upgrade-results/stable upgrade-results/oldest\n'
                'printf "PASS: API 37.2\\n" > upgrade-results/stable/result.txt\n'
                'printf "PASS: API 37.2\\n" > upgrade-results/oldest/result.txt\n'
                'printf "PASS: API 37.2\\n" > release-output/upgrade-check.txt\n'
                + ('exit 1\n' if fail else 'exit 0\n'))
            result=subprocess.run(['bash','tools/upgrade-check-qpr2.sh'],cwd=root,
                                  capture_output=True,text=True)
            self.assertEqual((root/'upgrade-results/stable/result.txt').read_text(),'PASS: API 36\n')
            self.assertEqual((root/'upgrade-results/api-37.2/stable/result.txt').read_text(),'PASS: API 37.2\n')
            self.assertEqual((root/'upgrade-results/api-37.2/emulator-sdk.txt').read_text(),'37.2\n')
            marker=root/'release-output/upgrade-check.txt'
            if fail:
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(marker.exists())
            else:
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertTrue(marker.read_text().startswith('PASS: signed upgrade validated on API 36 and 37.2.'))

    def test_both_successful_upgrade_reports_preserved(self):
        self.run_upgrade(False)

    def test_failure_removes_aggregate_pass_and_preserves_reports(self):
        self.run_upgrade(True)
