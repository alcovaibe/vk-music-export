"""Render APK legal assets from canonical sources; --check never writes files."""
import argparse
from pathlib import Path


def outputs(root):
    def read(path):
        return (root / path).read_text(encoding='utf-8')
    application = read('NOTICE') + '\n\n' + read('LICENSE')
    components = read('docs/policies/third-party-notices.md') + '\n\n' + read('third_party/Apache-2.0.txt')
    return {
        'privacy.txt': read('docs/policies/privacy.md'),
        'app_license.txt': application,
        'components.txt': components,
        'licenses.txt': application + '\n\n' + components,
    }


def sync(root, check=False):
    mismatches = []
    for name, content in outputs(root).items():
        path = root / 'app/src/main/assets/legal' / name
        # Preserve deterministic LF bytes even when run on Windows.
        expected = content.encode('utf-8')
        if not path.is_file() or path.read_bytes() != expected:
            mismatches.append(str(path.relative_to(root)))
            if not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(expected)
    return mismatches


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    changed = sync(Path(__file__).resolve().parents[1], args.check)
    if args.check and changed:
        raise SystemExit('Outdated APK legal assets; run python3 tools/sync-legal-docs.py:\n' + '\n'.join(changed))
    print('PASS: APK legal assets match canonical sources.' if args.check else f'Updated {len(changed)} APK legal assets.')
