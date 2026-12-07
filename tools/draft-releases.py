"""Review and archive explicitly selected historical release IDs; never remove assets or tags."""
import argparse
import json
from pathlib import Path
import re
import runpy
import tempfile
import time

from channel_contract import REPO, release_code, validate_manifest
from channel_public import public_manifest, download_apk, verify_apk
from update_channel import api, write_api


def parse_ids(raw):
    parts = [value.strip() for value in raw.split(',')]
    if not 1 <= len(parts) <= 100 or any(not re.fullmatch(r'[1-9][0-9]{0,18}', part) for part in parts):
        raise ValueError('Provide 1–100 explicit numeric release IDs')
    ids = [int(part) for part in parts]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate release IDs')
    return ids


def snapshot(row):
    return {'id': row['id'], 'tag': row['tag_name'], 'target': row['target_commitish'],
            'assets': sorted((a['id'], a['name'], a['size'], a.get('digest')) for a in row['assets'])}


def archive(expected_latest, ids, apply=False, output=Path('archive-evidence')):
    latest_code = release_code(expected_latest)
    output.mkdir(parents=True, exist_ok=True)
    check_latest = runpy.run_path(str(Path(__file__).with_name('check-update-channel.py')))['check_latest']

    def stable():
        manifest = public_manifest()
        if validate_manifest(manifest)['tag'] != expected_latest:
            raise ValueError('Public update channel has not delivered the expected Latest')
        latest = api(f'repos/{REPO}/releases/latest')
        check_latest(manifest, latest)
        return manifest, latest

    initial_manifest, latest = stable()
    if apply:
        with tempfile.TemporaryDirectory() as directory:
            apk = download_apk(initial_manifest, Path(directory))
            verify_apk(apk, initial_manifest)
    def unchanged_latest():
        manifest, actual = stable()
        if manifest != initial_manifest or actual['id'] != latest['id'] or snapshot(actual) != snapshot(latest):
            raise ValueError('Latest changed during archival')

    def release(id):
        return api(f'repos/{REPO}/releases/{id}')

    def tag_ref(tag):
        return api(f'repos/{REPO}/git/ref/tags/{tag}')['object']

    if not ids or len(ids) != len(set(ids)):
        raise ValueError('No unique archive targets')
    targets = []
    for id in ids:
        row = release(id)
        tag = row['tag_name']
        code = release_code(tag.removesuffix('-rc'))
        if row['id'] != id or id == latest['id'] or tag == expected_latest or code > latest_code or row.get('immutable'):
            raise ValueError('Latest, future, immutable or mismatched release is not archivable: ' + tag)
        targets.append((row, tag_ref(tag)))
    report = {'schema': 1, 'expected_latest': expected_latest, 'apply': apply,
              'targets': [snapshot(row) for row, _ in targets], 'completed': [], 'state': 'planned'}
    def save():
        (output/'report.json').write_text(json.dumps(report, indent=2)+'\n')
    save()
    try:
        for before, ref in targets:
            unchanged_latest()
            id, tag = before['id'], before['tag_name']
            current = release(id)
            if snapshot(current) != snapshot(before) or tag_ref(tag) != ref:
                raise ValueError('Release changed before mutation: ' + tag)
            if apply and not current['draft']:
                write_api(f'repos/{REPO}/releases/{id}', 'PATCH', {'draft': True})
            for attempt in range(8 if apply else 1):
                after = release(id)
                if snapshot(after) == snapshot(before) and (not apply or after['draft']) and tag_ref(tag) == ref:
                    break
                if not apply or attempt == 7:
                    raise ValueError('Draft state, tag or assets could not be verified: ' + tag)
                time.sleep(3)
            report['completed'].append({'id': id, 'tag': tag, 'draft': after['draft']})
            save()
        unchanged_latest()
        report['state'] = 'verified' if apply else 'planned'
        save()
        return report
    except Exception:
        report['state'] = 'failed'
        save()
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--latest', required=True)
    parser.add_argument('--release-ids', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = archive(args.latest, parse_ids(args.release_ids), args.apply)
    print(json.dumps(result, indent=2))
