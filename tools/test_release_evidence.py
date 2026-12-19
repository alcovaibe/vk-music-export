import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from release_evidence import bundle, CORE

class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.apk=self.root/'fixture.apk';self.apk.write_bytes(b'public APK fixture')
        for name in CORE: (self.root/name).write_text('public evidence fixture')
        (self.root/'toolchain.json').write_text('{}')
        (self.root/'ci').mkdir()
        (self.root/'ci/ci-origin.json').write_text(json.dumps({'verification_run':os.environ.get('GITHUB_RUN_ID',''),'verification_commit':'a'*40}))
        self.info={'tag':'v0.12.1-build.1433','commit':'a'*40,'versionCode':1433}
        p=patch.dict(os.environ,{'GITHUB_ACTIONS':'false'});p.start();self.addCleanup(p.stop)
    def build(self): return bundle(self.info,self.apk,self.root,self.root/'ci',self.root/'upgrades')
    def test_manifest_binds_every_file_and_exact_apk_without_exporting_binary_or_keys(self):
        (self.root/'private.jks').write_text('NEVER EXPORT')
        with zipfile.ZipFile(self.build()) as z:
            m=json.loads(z.read('evidence-manifest.json'))
            self.assertEqual(m['apk']['sha256'],hashlib.sha256(self.apk.read_bytes()).hexdigest())
            self.assertNotEqual(m['manual_acceptance'],'passed_for_exact_apk')
            for name,data in m['files'].items(): self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),data['sha256'])
            self.assertFalse(any(name.endswith(('.apk','.jks')) for name in z.namelist()))
    def test_missing_evidence_does_not_publish_incomplete_archive(self):
        (self.root/'osv.json').unlink()
        with self.assertRaises(ValueError): self.build()
        self.assertFalse((self.root/'release-evidence.zip').exists())
    def test_ci_requires_all_interface_and_updater_reports(self):
        with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}),self.assertRaisesRegex(ValueError,'API 29'): self.build()
    def test_symlink_is_never_archived(self):
        (self.root/'ci/link.txt').symlink_to(self.apk)
        with self.assertRaisesRegex(ValueError,'Symlink'): self.build()
    def test_complete_ci_bundle_checks_each_updater_subject_and_preserves_raw_reports(self):
        manifest={'schemaVersion':1,'platform':'android','channel':'stable','applicationId':'app.alcovaibe.vkmusicexport',
            'release':{'versionName':'0.12.1','versionCode':1433,'minSdk':29,'tag':'v0.12.1-build.1433',
            'apk':'VK-Music-Export-0.12.1-1433.apk','size':7,'sha256':'a'*64}}
        ci=self.root/'ci';fixtures=ci/'Update-channel-fixtures';fixtures.mkdir(parents=True)
        (fixtures/'channel-verification.json').write_text(json.dumps({'state':'candidate_verified','manifest':manifest,
            'apk_verification':{'sha256':'a'*64,'versionCode':1433}}))
        for api in (*range(29,38), '37.2'):
            directory=ci/f'Android-interface-API-{api}';directory.mkdir()
            (directory/'report.xml').write_text('<testsuite tests="1" failures="0"/>')
            directory=ci/f'Update-delivery-API-{api}';directory.mkdir()
            (directory/'result.json').write_text(json.dumps({'api':37 if api=='37.2' else api,'to':1433,'sha256':'a'*64,
                'system_installer':True,'private_marker_preserved':True,'process_restart':True,'offline_restore':True}))
        (ci/'Android-reports').mkdir();(ci/'Android-reports/unit.xml').write_text('<testsuite/>')
        for api in (29,36,37,'37.2'):
            folder=ci/f'R8-playback-API-{api}/r8-evidence';folder.mkdir(parents=True)
            (folder/f'playback-api-{37 if api=="37.2" else api}.json').write_text('{}')
        minor_proofs=[ci/'Android-interface-API-37.2/interface-diagnostics/emulator-sdk.txt',
            ci/'Update-delivery-API-37.2/emulator-sdk.txt',ci/'R8-playback-API-37.2/r8-evidence/emulator-sdk.txt']
        for path in minor_proofs:
            path.parent.mkdir(parents=True,exist_ok=True);path.write_text('37.2\n')
        for language in ('java-kotlin','python','actions'):
            folder=ci/f'SAST-{language}';folder.mkdir();(folder/'analysis.sarif').write_text('{}')
        folder=ci/'Dependency-evidence';folder.mkdir();(folder/'inventory.txt').write_text('fixture')
        with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}):
            with zipfile.ZipFile(self.build()) as z: self.assertIn('ci/Update-delivery-API-37/result.json',z.namelist())
            minor_proofs[0].write_text('37.0\n')
            with self.assertRaisesRegex(ValueError,'wrong SDK 37.2'): self.build()
            minor_proofs[0].write_text('37.2\n')
            fixture = {**manifest, 'release': {**manifest['release'], 'sha256': 'c'*64, 'size': 8}}
            (fixtures/'integration-manifest.json').write_text(json.dumps(fixture))
            for api in (*range(29, 38),'37.2'):
                proof = ci/f'Update-delivery-API-{api}/result.json'
                value = json.loads(proof.read_text())
                value.update(sha256='c'*64, public_apk_sha256='a'*64)
                proof.write_text(json.dumps(value))
            self.assertTrue(self.build().is_file())
            value['public_apk_sha256'] = 'b'*64
            proof.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'Inconsistent updater evidence API 37'):
                self.build()
            value.update(sha256='b'*64, public_apk_sha256='a'*64)
            proof.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,'Inconsistent updater evidence API 37'): self.build()
    def test_equivalent_downloaded_files_produce_same_archive_despite_mtime(self):
        original=self.build().read_bytes()
        for name in CORE: os.utime(self.root/name,(1_000_000_000,1_000_000_000))
        self.assertEqual(original,self.build().read_bytes())
