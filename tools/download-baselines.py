"""Download exact published stable and oldest archived APK baselines."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from channel_contract import REPO, validate_manifest


def api(path):
    return json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/{path}'], text=True))


def apk_asset(release, name):
    matches = [a for a in release['assets'] if a['name'] == name]
    assert len(matches) == 1, 'Stable APK is missing or ambiguous'
    asset = matches[0]
    assert (asset['state'] == 'uploaded' and type(asset['size']) is int and asset['size'] > 0
            and re.fullmatch(r'sha256:[a-f0-9]{64}', asset.get('digest') or '')), 'Baseline has no verified asset metadata'
    return asset


def check_bytes(path, asset):
    assert path.stat().st_size == asset['size'] and 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest() == asset['digest'], 'Baseline APK digest mismatch'


def candidate_code():
    # Recovery has an existing signed build-info; RC builds pass APP_VERSION_CODE.
    info = Path('release-output/build-info.json')
    if info.is_file():
        return int(json.loads(info.read_text())['versionCode'])
    raw = os.environ.get('APP_VERSION_CODE')
    return int(raw) if raw else None


def download():
    assert os.environ.get('GH_REPO', REPO) == REPO
    out = Path('upgrade-input'); out.mkdir(exist_ok=True)
    latest = api('releases/latest')
    tag = latest['tag_name']
    match = re.fullmatch(r'v([0-9.]+)-build\.([0-9]+)(-rc)?', tag)
    assert match, 'Latest has an unknown release identity'
    candidate = candidate_code()
    fallback = None
    if candidate is not None and int(match[2]) > candidate:
        raise ValueError('A newer Latest exists; refusing to use an older release candidate')
    # A previous recovery may have published the stable release before its channel
    # PR was created. Never use a same-version candidate as its own upgrade base.
    if match[3] or (candidate is not None and int(match[2]) == candidate):
        fallback = validate_manifest(json.loads(Path('docs/updates/android.json').read_text()))
        tag = fallback['tag']
        if candidate is not None and fallback['versionCode'] >= candidate:
            raise ValueError('Candidate already advertised or not newer; use Resume stable channel delivery')
        release = api('releases/tags/' + tag)
        assert release['tag_name'] == tag, 'Advertised baseline identity changed'
    else:
        release = latest
    assert not release['draft'] and not release['prerelease'], 'Baseline must be public stable'
    version = re.fullmatch(r'v([0-9.]+)-build\.([0-9]+)', tag)
    assert version, 'Baseline is not a stable Android release'
    if candidate is not None:
        assert int(version[2]) < candidate, 'Baseline must be strictly older than candidate'
    names = [a['name'] for a in release['assets'] if re.fullmatch(r'VK-Music-Export-[0-9.]+-[0-9]+\.apk', a['name'])]
    assert len(names) == 1, 'Stable APK is missing or ambiguous'
    assert names[0] == f'VK-Music-Export-{version[1]}-{version[2]}.apk', 'Stable asset does not match its release tag'
    asset = apk_asset(release, names[0])
    if fallback is not None:
        assert asset['size'] == fallback['size'] and asset['digest'] == 'sha256:' + fallback['sha256'], 'Advertised stable baseline bytes differ from manifest'
    subprocess.run(['gh', 'release', 'download', tag, '--repo', REPO,
                    '--pattern', names[0], '--dir', str(out), '--clobber'], check=True)
    check_bytes(out / names[0], asset)
    (out / names[0]).replace(out / 'previous.apk')

    # Oldest baseline is a private draft; download by immutable asset ID.
    oldest = api('releases/423526572')
    assert oldest['id'] == 423526572 and oldest['tag_name'] == 'v0.9.5-build.1087', 'Oldest baseline identity changed'
    oldest_name = 'VK-Music-Export-0.9.5-1087.apk'
    asset = apk_asset(oldest, oldest_name)
    assert asset['id'] == 675560408, 'Oldest APK asset identity changed'
    with (out / 'oldest.apk').open('wb') as output:
        subprocess.run(['gh', 'api', f'repos/{REPO}/releases/assets/{asset["id"]}',
                        '-H', 'Accept: application/octet-stream'], stdout=output, check=True)
    check_bytes(out / 'oldest.apk', asset)
    (out / 'baselines.json').write_text(json.dumps({'stable': tag, 'oldest': oldest['tag_name']}, indent=2) + '\n')


if __name__ == '__main__':
    download()
