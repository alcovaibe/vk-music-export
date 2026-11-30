"""Validate active documentation, local links/anchors, navigation and build requirements."""
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
OWN_BLOB = 'https://github.com/alcovaibe/vk-music-export/blob/main/'


def active_pages(root):
    return [root / 'README.md'] + sorted(
        p for p in (root / 'docs').rglob('*.md')
        if 'audits' not in p.relative_to(root / 'docs').parts or p == root / 'docs/audits/README.md'
    )


def prose(text):
    lines, fence = [], None
    for line in text.splitlines():
        match = re.match(r'^\s*(`{3,}|~{3,})', line)
        if match:
            mark = match[1]
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
            continue
        if fence is None:
            lines.append(line)
    return '\n'.join(lines), fence


def anchors(text):
    plain, _ = prose(text)
    result = set()
    for heading in re.findall(r'^#{1,6}\s+(.+?)(?:\s+#+)?$', plain, re.M):
        heading = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', heading)
        heading = re.sub(r'<[^>]+>', '', heading).replace('`', '').replace('*', '')
        slug = ''.join(c for c in heading.lower() if c in '_- ' or unicodedata.category(c)[0] not in 'PS')
        slug = slug.replace(' ', '-')
        candidate, n = slug, 0
        while candidate in result:
            n += 1
            candidate = f'{slug}-{n}'
        result.add(candidate)
    return result


def validate(root):
    root = root.resolve()
    errors, graph = [], {}
    pages = active_pages(root)
    for path in pages:
        relative = str(path.relative_to(root))
        text = path.read_text(encoding='utf-8')
        plain, fence = prose(text)
        if fence:
            errors.append(f'{relative}: unclosed code fence')
        if len(re.findall(r'^#\s+\S', plain, re.M)) != 1:
            errors.append(f'{relative}: expected exactly one H1')
        if not text.endswith('\n') or any(line.rstrip() != line for line in text.splitlines()):
            errors.append(f'{relative}: missing final newline or trailing whitespace')
        if re.search(r'^#{1,6}\s+(?:TODO|TBD|Заглушка)\b', plain, re.M | re.I):
            errors.append(f'{relative}: unfinished heading')
        graph[path] = set()
        for label, target in re.findall(r'!?\[([^\]]*)\]\(([^\s)]+)(?:\s+"[^"]*")?\)', plain):
            if not label.strip():
                errors.append(f'{relative}: empty link/alt text')
            if target.startswith(OWN_BLOB):
                target = '/' + target[len(OWN_BLOB):]
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc:
                continue  # External availability is not deterministic and may require credentials.
            file_part = unquote(parsed.path)
            dest = ((root / file_part.lstrip('/')) if file_part.startswith('/') else
                    (path.parent / file_part) if file_part else path).resolve()
            if not dest.is_relative_to(root) or not dest.exists():
                errors.append(f'{relative}: missing local target {target}')
                continue
            if dest.is_dir():
                dest = dest / 'README.md' if (dest / 'README.md').is_file() else dest
            if dest.suffix.lower() == '.md' and dest.is_file():
                graph[path].add(dest)
                if parsed.fragment and unquote(parsed.fragment) not in anchors(dest.read_text(encoding='utf-8')):
                    errors.append(f'{relative}: missing anchor {target}')
    entrance = root / 'docs/README.md'
    seen, pending = set(), [entrance]
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        pending.extend(graph.get(path, set()) - seen)
    for path in pages:
        if path != root / 'README.md' and path not in seen:
            errors.append(f'{path.relative_to(root)}: unreachable from docs/README.md')
    return errors


def build_contract(root):
    errors = []
    gradle = (root / 'app/build.gradle.kts').read_text(encoding='utf-8')
    doc = (root / 'docs/development/build.md').read_text(encoding='utf-8')
    sdk = {
        'Android minSdk': re.search(r'minSdk\s*=\s*(\d+)', gradle)[1],
        'Android targetSdk': re.search(r'targetSdk\s*=\s*(\d+)', gradle)[1],
        'Android compileSdk': re.search(r'version\s*=\s*release\((\d+)\)', gradle)[1] + '.' +
                              re.search(r'minorApiLevel\s*=\s*(\d+)', gradle)[1],
        'Java bytecode': re.search(r'sourceCompatibility\s*=\s*JavaVersion.VERSION_(\d+)', gradle)[1],
    }
    workflow = (root / '.github/workflows/android.yml').read_text(encoding='utf-8')
    sdk['JDK для Gradle'] = re.search(r"java-version:\s*'?(\d+)", workflow)[1]
    sdk['Android build-tools'] = re.search(r'build-tools;(\d+\.\d+\.\d+)', workflow)[1]
    for field, value in sdk.items():
        if not re.search(r'\|\s*' + re.escape(field) + r'\s*\|\s*' + re.escape(value) + r'\s*\|', doc):
            errors.append(f'docs/development/build.md: {field} must match build inputs ({value})')
    return errors


if __name__ == '__main__':
    errors = validate(ROOT) + build_contract(ROOT)
    if errors:
        raise SystemExit('\n'.join(errors))
    print(f'PASS: {len(active_pages(ROOT))} active Markdown pages; links, anchors, navigation and build requirements.')
