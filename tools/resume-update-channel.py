"""Resume delivery of the already published accepted stable APK, without rebuilding or retagging."""
import argparse
import json
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import zipfile

from channel_contract import REPO, file_hash, release_code
from release_gate import validate_acceptance
from update_channel import api, channel_manifest, publish_channel

MAX_EVIDENCE = 500 * 1024 * 1024


def asset_for(release, name, limit):
    assets = [a for a in release['assets'] if a['name'] == name]
    if len(assets) != 1:
        raise ValueError('Missing or ambiguous published asset: ' + name)
    asset = assets[0]
    if (asset['state'] != 'uploaded' or type(asset['size']) is not int
            or not 0 < asset['size'] <= limit
            or not re.fullmatch(r'sha256:[a-f0-9]{64}', asset.get('digest') or '')):
        raise ValueError('Unverified published asset metadata: ' + name)
    return asset


def verify_asset(path, asset):
    if path.stat().st_size != asset['size'] or 'sha256:' + file_hash(path) != asset['digest']:
        raise ValueError('Published asset bytes differ: ' + path.name)


def resume(tag, output=Path('channel-resume')):
    version = release_code(tag)
    release = api(f'repos/{REPO}/releases/latest')
    if release['tag_name'] != tag or release['draft'] or release['prerelease']:
        raise ValueError('Resume requires the current published stable Latest')
    name = f'VK-Music-Export-{tag[1:].split("-build.")[0]}-{version}.apk'
    apk_asset = asset_for(release, name, 100 * 1024 * 1024)
    evidence_asset = asset_for(release, 'release-evidence.zip', MAX_EVIDENCE)
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        subprocess.run(['gh', 'release', 'download', tag, '--repo', REPO, '--dir', temporary,
                        '--pattern', name, '--pattern', 'release-evidence.zip'], check=True)
        apk, archive = folder / name, folder / 'release-evidence.zip'
        verify_asset(apk, apk_asset)
        verify_asset(archive, evidence_asset)
        verify = runpy.run_path(str(Path(__file__).with_name('verify-release-evidence.py')))['verify']
        manifest = verify(archive, apk, expected_apk_sha256=apk_asset['digest'][7:])
        if manifest['schema'] != 2 or manifest['tag'] != tag or manifest['manual_acceptance'] != 'passed_for_exact_apk':
            raise ValueError('Stable release lacks exact accepted durable evidence')
        with zipfile.ZipFile(archive) as source:
            info = json.loads(source.read('release/build-info.json'))
            acceptance = json.loads(source.read('acceptance/current.json'))
        if info.get('releaseCommit', info['commit']) != release['target_commitish']:
            raise ValueError('Published release target differs from durable verification commit')
        validate_acceptance(acceptance, info, apk)
        channel_manifest(info, release, apk)
        # publish_channel repeats public release, exact bytes and pinned signer checks
        # before any branch/PR write; it never modifies the release or main.
        return publish_channel(info, apk, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--output', type=Path, default=Path('channel-resume'))
    args = parser.parse_args()
    result = resume(args.tag, args.output)
    if result['state'] == 'pending_manual_pr':
        raise SystemExit('Channel PR still requires manual creation; see the job summary.')
