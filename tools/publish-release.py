"""Publish a tested RC, or promote the exact manually accepted APK to stable."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from release_gate import verify_stable
from release_notes import notes_for
from update_channel import publish_channel
from release_evidence import bundle

info = json.loads(Path('release-output/build-info.json').read_text())
channel = os.environ['RELEASE_CHANNEL']
assert channel in ('rc', 'stable'), 'Explicit release channel is required'
source_sha = os.environ.get('RELEASE_SOURCE_SHA', os.environ['GITHUB_SHA'])
assert re.fullmatch(r'[0-9a-f]{40}', source_sha) and info['commit'] == source_sha
release_commit = os.environ.get('RELEASE_TARGET_SHA', source_sha)
assert re.fullmatch(r'[0-9a-f]{40}', release_commit)
assert info.get('releaseCommit', source_sha) == release_commit
assert Path('release-output/upgrade-check.txt').read_text().startswith('PASS:')
apk = Path('release-output') / info['apk']
if channel == 'stable':
    verify_stable(info, apk)
tag = info['tag'] + ('-rc' if channel == 'rc' else '')
changes = notes_for(info['versionName'])
repo = os.environ['GITHUB_REPOSITORY']

def read_release(endpoint):
    result = subprocess.run(['gh', 'api', f'repos/{repo}/releases/{endpoint}'],
                            capture_output=True, text=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    # A transport/authentication/rate-limit failure is not evidence of absence.
    if re.search(r'\bHTTP 404\b', result.stderr or ''):
        return None
    raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr)


def check_existing(release):
    assert release['tag_name'] == tag and release['target_commitish'] == release_commit, 'Tag points to another source revision'
    assert not release['draft'] and release['prerelease'] == (channel == 'rc'), 'Existing release has another channel or is archived'
    assets = release['assets']
    for name in (info['apk'], 'SHA256SUMS.txt', 'release-evidence.zip'):
        matches = [asset for asset in assets if asset['name'] == name]
        assert len(matches) == 1, 'Existing release is incomplete or ambiguous; inspect it manually'
        asset = matches[0]
        assert asset['state'] == 'uploaded' and asset['size'] > 0 and re.fullmatch(r'sha256:[a-f0-9]{64}', asset.get('digest') or ''), 'Existing release has unverified asset metadata'
        if name != 'release-evidence.zip':
            local = Path('release-output') / name
            assert local.stat().st_size == asset['size'] and 'sha256:' + hashlib.sha256(local.read_bytes()).hexdigest() == asset['digest'], 'Existing release APK or checksum bytes differ'


existing = read_release('tags/' + tag)
if existing is not None:
    check_existing(existing)
    print(f'Release {tag} already exists with matching APK and checksum; assets were not replaced.')
else:
    notes = Path(os.environ['RUNNER_TEMP']) / 'release-notes.md'
    notes.write_text(f"VK Music Export {info['versionName']} · сборка {info['versionCode']} · {channel}\n\n{changes}\n\n"
        f"Исходный коммит APK: `{source_sha}`.\nКоммит проверки: `{release_commit}`.\n\n"
        'Лицензия приложения: GNU GPL версии 3 или любой более поздней версии (`GPL-3.0-or-later`).\n'
        f"[Исходный код этой сборки](https://github.com/{os.environ['GITHUB_REPOSITORY']}/archive/{source_sha}.tar.gz), "
        f"[инструкции сборки](https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{source_sha}/README.md). "
        'Лицензия и уведомления правообладателя включены в APK и архив исходников.\n\n'
        f"[Отчёты CI](https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/"
        f"{info.get('verificationRun', os.environ.get('GITHUB_RUN_ID', info.get('buildRun', '')))}): "
        'build-info, проверка обновления, SBOM, OSV, публичный сертификат и лицензии '
        'публикуются в release-evidence.zip рядом с APK (включая отчёты CI и внутренние SHA-256). ' +
        ('Для RC ручная приёмка реального аккаунта и фоновой работы ещё обязательна перед stable.\n' if channel == 'rc' else 'Ручная приёмка точного APK проверена штатным release gate.\n'))
    make_latest = channel == 'stable'
    if make_latest:
        latest = read_release('latest')
        if latest is not None:
            latest_tag = latest['tag_name']
            match = re.fullmatch(r'v[0-9.]+-build\.(\d+)(-rc)?', latest_tag)
            assert match, 'Latest release has an unknown version code'
            make_latest = info['versionCode'] > int(match[1]) or latest_tag == tag + '-rc'
    names = (info['apk'], 'SHA256SUMS.txt', 'release-certificate.pem', 'build-info.json', 'upgrade-check.txt', 'sbom.cdx.json', 'osv.json', 'LICENSE', 'NOTICE')
    assert all((Path('release-output') / name).is_file() for name in names), 'Release evidence is incomplete'
    evidence = bundle(info, apk)
    import importlib.util
    spec = importlib.util.spec_from_file_location('verify_evidence', Path(__file__).with_name('verify-release-evidence.py'))
    verifier = importlib.util.module_from_spec(spec); spec.loader.exec_module(verifier)
    verifier.verify(evidence, apk, info['commit'])
    assets = [str(apk), str(Path('release-output') / 'SHA256SUMS.txt'), str(evidence)]
    command = ['gh', 'release', 'create', tag, *assets, '--target', release_commit,
        '--title', f"VK Music Export {info['versionName']} · {info['versionCode']}" + (' RC' if channel == 'rc' else ''),
        '--notes-file', str(notes), '--latest=' + str(make_latest).lower()]
    if channel == 'rc':
        command.append('--prerelease')
    subprocess.run(command, check=True)
with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
    summary.write(f"Release channel: **{channel}**\n\nhttps://github.com/{os.environ['GITHUB_REPOSITORY']}/releases/tag/{tag}\n")
if channel == 'stable':
    publish_channel(info, apk)
