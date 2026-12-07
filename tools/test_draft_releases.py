import copy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('draft_releases', Path(__file__).with_name('draft-releases.py'))
drafts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drafts)


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.tag = 'v0.14.6-build.1786'
        self.name = 'VK-Music-Export-0.14.6-1786.apk'
        self.digest = 'sha256:'+hashlib.sha256(b'APK').hexdigest()
        self.manifest = {'schemaVersion': 1, 'platform': 'android', 'channel': 'stable',
            'applicationId': 'app.alcovaibe.vkmusicexport',
            'release': {'versionName': '0.14.6', 'versionCode': 1786, 'minSdk': 29,
                        'tag': self.tag, 'apk': self.name, 'size': 3, 'sha256': self.digest[7:]}}
        self.rows = {1: self.row(1, self.tag, self.name), 2: self.row(2, self.tag+'-rc', self.name),
                     3: self.row(3, 'v0.14.3-build.1756', 'VK-Music-Export-0.14.3-1756.apk')}
        self.writes = []
        self.stale = None
        for name, kw in [('api', {'side_effect': self.api}), ('write_api', {'side_effect': self.write}),
                         ('public_manifest', {'side_effect': lambda: copy.deepcopy(self.manifest)}),
                         ('download_apk', {'return_value': self.out/'apk'}), ('verify_apk', {'return_value': {}})]:
            p = patch.object(drafts, name, **kw)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(drafts.time, 'sleep'); p.start(); self.addCleanup(p.stop)

    def row(self, id, tag, name):
        return {'id': id, 'tag_name': tag, 'target_commitish': 'a'*40,
                'draft': False, 'prerelease': tag.endswith('-rc'), 'immutable': False,
                'assets': [{'id': id*10, 'name': name, 'size': 3, 'digest': self.digest, 'state': 'uploaded'}]}

    def api(self, path):
        if path.endswith('/latest'):
            return copy.deepcopy(self.rows[1])
        if '/git/ref/tags/' in path:
            return {'object': {'type': 'commit', 'sha': 'a'*40}}
        id = int(path.rsplit('/', 1)[-1])
        if self.stale and self.stale['id'] == id:
            stale, self.stale = self.stale, None
            return stale
        return copy.deepcopy(self.rows[id])

    def write(self, path, method, data):
        id = int(path.rsplit('/', 1)[-1])
        self.assertEqual((method, data), ('PATCH', {'draft': True}))
        self.writes.append(id)
        self.stale = copy.deepcopy(self.rows[id])
        self.rows[id]['draft'] = True

    def archive(self, ids, apply=True):
        return drafts.archive(self.tag, ids, apply, self.out)

    def test_dry_run_does_not_write_and_verified_apply_retries_stale_read(self):
        self.assertEqual(self.archive([2,3], False)['state'], 'planned')
        self.assertFalse(self.writes)
        self.assertEqual(self.archive([2,3])['state'], 'verified')
        self.assertEqual(self.writes, [2,3])
        self.assertTrue(self.rows[2]['draft'] and self.rows[3]['draft'])
        self.assertFalse(self.rows[1]['draft'])
        self.archive([2,3]); self.assertEqual(self.writes, [2,3])

    def test_latest_or_future_release_blocks_before_mutation(self):
        with self.assertRaises(ValueError):
            self.archive([2,1])
        self.rows[3]['tag_name'] = 'v0.14.7-build.1787-rc'
        with self.assertRaises(ValueError):
            self.archive([2,3])
        self.assertFalse(self.writes)

    def test_public_channel_and_explicit_ids_are_required(self):
        for value in ('', '1,1', 'abc', '1;2'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                drafts.parse_ids(value)
        self.assertEqual(drafts.parse_ids('2, 3'), [2,3])
        self.manifest['release']['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            self.archive([2])
        self.assertFalse(self.writes)

    def test_changed_assets_are_not_accepted_as_archived(self):
        def change(path, method, data):
            self.write(path, method, data)
            self.rows[2]['assets'] = []
        with patch.object(drafts, 'write_api', side_effect=change), self.assertRaisesRegex(ValueError, 'could not be verified'):
            self.archive([2,3])
        self.assertEqual(self.writes, [2])
