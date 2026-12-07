"""Verify the resume path using a complete synthetic evidence archive and no writes."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from release_gate import SCENARIOS
from channel_contract import PACKAGE

spec = importlib.util.spec_from_file_location('resume_channel', Path(__file__).with_name('resume-update-channel.py'))
resume = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resume)


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tag = 'v0.14.6-build.1786'
        self.name = 'VK-Music-Export-0.14.6-1786.apk'
        self.apk = b'synthetic APK bytes'
        self.sha = hashlib.sha256(self.apk).hexdigest()
        self.info = {'tag': self.tag, 'apk': self.name, 'commit': 'a'*40, 'releaseCommit': 'b'*40,
                     'versionCode': 1786, 'versionName': '0.14.6', 'applicationId': PACKAGE,
                     'minSdk': 29, 'buildRun': '123'}
        self.acceptance = {'status': 'passed', 'source_commit': 'a'*40, 'version_code': 1786,
            'candidate_run': '123', 'apk_sha256': self.sha, 'tester': 'test fixture',
            'tested_at': '2026-12-07', 'device': 'test fixture', 'android_version': 'Android test',
            'scenarios': {name: {'status': 'passed', 'evidence': 'Synthetic unit test fixture only.'} for name in SCENARIOS}}
        self.archive = self.root/'release-evidence.zip'
        self.release = {'tag_name': self.tag, 'draft': False, 'prerelease': False,
                        'target_commitish': 'b'*40, 'assets': []}
        self.make_evidence()

    def make_evidence(self, manual='passed_for_exact_apk'):
        def encode(obj):
            return json.dumps(obj).encode()
        files = {
            'release/build-info.json': encode(self.info),
            'release/SHA256SUMS.txt': f'{self.sha}  {self.name}\n'.encode(),
            'release/upgrade-check.txt': b'PASS: synthetic evidence',
            'release/sbom.cdx.json': encode({'bomFormat': 'CycloneDX', 'components': [{'name': 'fixture'}]}),
            'release/osv.json': encode({'findings': []}),
            'release/release-certificate.pem': b'synthetic public certificate',
            'release/LICENSE': b'fixture license', 'release/NOTICE': b'fixture notice',
            'ci/ci-origin.json': encode({'verification_run': '456', 'verification_commit': 'b'*40}),
            'acceptance/current.json': encode(self.acceptance),
        }
        manifest = {'schema': 2, 'source_commit': 'a'*40, 'tag': self.tag, 'version_code': 1786,
            'manual_acceptance': manual, 'verification_run': '456',
            'apk': {'name': self.name, 'sha256': self.sha, 'size': len(self.apk)},
            'files': {name: {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()} for name, data in files.items()}}
        with zipfile.ZipFile(self.archive, 'w') as out:
            out.writestr('evidence-manifest.json', encode(manifest))
            for name, data in files.items():
                out.writestr(name, data)
        self.release['assets'] = [
            {'name': self.name, 'size': len(self.apk), 'digest': 'sha256:'+self.sha, 'state': 'uploaded'},
            {'name': self.archive.name, 'size': self.archive.stat().st_size,
             'digest': 'sha256:'+hashlib.sha256(self.archive.read_bytes()).hexdigest(), 'state': 'uploaded'},
        ]

    def run_resume(self, tag=None, corrupt=False):
        def download(command, **kwargs):
            folder = Path(command[command.index('--dir')+1])
            (folder/self.name).write_bytes(b'corrupt' if corrupt else self.apk)
            (folder/self.archive.name).write_bytes(self.archive.read_bytes())
            return subprocess.CompletedProcess(command, 0)
        with patch.object(resume, 'api', return_value=self.release), patch.object(resume.subprocess, 'run', side_effect=download), patch.object(resume, 'publish_channel', return_value={'state':'pending_review'}) as publish:
            try:
                return resume.resume(tag or self.tag, self.root/'out')
            finally:
                self.calls = publish.call_count

    def test_verified_latest_is_delivered_without_rebuilding(self):
        self.assertEqual(self.run_resume()['state'], 'pending_review')
        self.assertEqual(self.calls, 1)

    def test_wrong_asset_or_verification_commit_blocks_delivery(self):
        with self.assertRaisesRegex(ValueError, 'asset bytes differ'):
            self.run_resume(corrupt=True)
        self.assertEqual(self.calls, 0)
        self.release['target_commitish'] = 'c'*40
        with self.assertRaisesRegex(ValueError, 'target differs'):
            self.run_resume()
        self.assertEqual(self.calls, 0)

    def test_only_exact_accepted_stable_latest(self):
        with self.assertRaises(ValueError):
            self.run_resume(self.tag+'-rc')
        self.release['draft'] = True
        with self.assertRaisesRegex(ValueError, 'published stable'):
            self.run_resume()
        self.release['draft'] = False
        self.make_evidence(manual='pending_or_other_apk')
        with self.assertRaisesRegex(ValueError, 'accepted durable evidence'):
            self.run_resume()
        self.assertEqual(self.calls, 0)
        self.acceptance['apk_sha256'] = '0'*64
        self.make_evidence()
        with self.assertRaisesRegex(ValueError, 'exact APK'):
            self.run_resume()
        self.assertEqual(self.calls, 0)
