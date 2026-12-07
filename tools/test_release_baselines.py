import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().with_name('download-baselines.py')
DATA = b'APK fixture'
DIGEST = 'sha256:' + hashlib.sha256(DATA).hexdigest()


def asset(name, id=1):
    return {'name': name, 'id': id, 'size': len(DATA), 'digest': DIGEST, 'state': 'uploaded'}


def release(tag, **changes):
    version, code = tag.removeprefix('v').removesuffix('-rc').split('-build.')
    return dict({'tag_name': tag, 'draft': False, 'prerelease': tag.endswith('-rc'),
                 'assets': [asset(f'VK-Music-Export-{version}-{code}.apk')]}, **changes)


class PublicBaselineTest(unittest.TestCase):
    def download(self, latest, *, candidate=None, fallback=None, bad_oldest=False,
                 corrupt=False, bad_fallback=False, corrupt_latest=False):
        calls = []
        def gh(args, **kwargs):
            calls.append(args)
            if args[1] == 'api':
                kwargs['stdout'].write(b'bad' if corrupt else DATA)
            else:
                directory = Path(args[args.index('--dir') + 1])
                (directory / args[args.index('--pattern') + 1]).write_bytes(b'bad' if corrupt_latest else DATA)
        oldest = release('v0.9.5-build.1087', id=423526572, draft=True,
                         assets=[asset('VK-Music-Export-0.9.5-1087.apk', 675560408)])
        if bad_oldest:
            oldest['tag_name'] = 'v0.9.4-build.1085'
        def read(args, **kwargs):
            path = args[2].split('/releases/', 1)[1]
            if path == 'latest':
                return json.dumps(latest)
            if path == '423526572':
                return json.dumps(oldest)
            if fallback and path == 'tags/' + fallback['tag_name']:
                return json.dumps(fallback)
            raise AssertionError(path)
        with tempfile.TemporaryDirectory() as temp:
            old = Path.cwd(); os.chdir(temp)
            try:
                if fallback:
                    version, code = fallback['tag_name'].removeprefix('v').split('-build.')
                    channel = {'schemaVersion': 1, 'platform': 'android', 'channel': 'stable',
                        'applicationId': 'app.alcovaibe.vkmusicexport',
                        'release': {'versionName': version, 'versionCode': int(code), 'minSdk': 29,
                                    'tag': fallback['tag_name'], 'apk': fallback['assets'][0]['name'],
                                    'size': len(DATA), 'sha256': '0'*64 if bad_fallback else DIGEST[7:]}}
                    Path('docs/updates').mkdir(parents=True)
                    Path('docs/updates/android.json').write_text(json.dumps(channel))
                env = {'GH_REPO': 'alcovaibe/vk-music-export'}
                if candidate is not None:
                    env['APP_VERSION_CODE'] = str(candidate)
                with patch.dict(os.environ, env, clear=True), patch('subprocess.check_output', side_effect=read), patch('subprocess.run', side_effect=gh):
                    runpy.run_path(str(SCRIPT), run_name='__main__')
                self.assertEqual(Path('upgrade-input/previous.apk').read_bytes(), DATA)
                self.assertEqual(Path('upgrade-input/oldest.apk').read_bytes(), DATA)
            finally:
                os.chdir(old)
        return calls

    def test_baseline_follows_actual_latest_and_keeps_oldest_separately(self):
        calls = self.download(release('v0.10.1-build.1201'), candidate=1202)
        self.assertEqual(calls[0][3], 'v0.10.1-build.1201')
        self.assertEqual(calls[1][:3], ['gh', 'api', 'repos/alcovaibe/vk-music-export/releases/assets/675560408'])

    def test_rc_latest_uses_advertised_stable_not_candidate(self):
        stable = release('v0.10.1-build.1201')
        rc = release('v0.10.2-build.1202-rc')
        self.assertEqual(self.download(rc, candidate=1202, fallback=stable)[0][3], stable['tag_name'])
        with self.assertRaisesRegex(AssertionError, 'bytes differ'):
            self.download(rc, candidate=1202, fallback=stable, bad_fallback=True)

    def test_partial_stable_publication_uses_older_advertised_baseline(self):
        stable = release('v0.10.1-build.1201')
        latest = release('v0.10.2-build.1202')
        self.assertEqual(self.download(latest, candidate=1202, fallback=stable)[0][3], stable['tag_name'])

    def test_same_or_newer_stable_cannot_be_used_as_upgrade_baseline(self):
        latest = release('v0.10.2-build.1202')
        with self.assertRaisesRegex(ValueError, 'already advertised'):
            self.download(latest, candidate=1202, fallback=latest)
        with self.assertRaisesRegex(ValueError, 'newer Latest'):
            self.download(latest, candidate=1201)

    def test_mislabeled_asset_cannot_stand_in_for_latest(self):
        with self.assertRaisesRegex(AssertionError, 'does not match'):
            self.download(release('v0.10.1-build.1201', assets=[asset('VK-Music-Export-0.9.18-1148.apk')]))

    def test_ambiguous_apks_block_upgrade_verification(self):
        with self.assertRaisesRegex(AssertionError, 'ambiguous'):
            self.download(release('v0.10.1-build.1201', assets=[asset('VK-Music-Export-0.10.1-1201.apk'), asset('VK-Music-Export-0.10.0-1200.apk')]))

    def test_different_oldest_release_cannot_replace_hidden_baseline(self):
        with self.assertRaisesRegex(AssertionError, 'identity changed'):
            self.download(release('v0.10.1-build.1201'), bad_oldest=True)

    def test_each_download_requires_exact_metadata_and_bytes(self):
        latest = release('v0.10.1-build.1201')
        for corrupt, corrupt_latest in ((True, False), (False, True)):
            with self.subTest(corrupt=corrupt, corrupt_latest=corrupt_latest), self.assertRaisesRegex(AssertionError, 'digest mismatch'):
                self.download(latest, corrupt=corrupt, corrupt_latest=corrupt_latest)
        latest['assets'][0]['digest'] = None
        with self.assertRaisesRegex(AssertionError, 'verified asset metadata'):
            self.download(latest)
