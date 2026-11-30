"""Regressions for broken navigation, build drift and generated legal assets."""
import importlib.util
from pathlib import Path
import tempfile
import unittest


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


docs = module('documentation_checks', 'check-docs.py')
legal = module('legal_asset_sync', 'sync-legal-docs.py')


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write('README.md', '# Project\n\n[Docs](docs/README.md)\n')
        self.write('docs/README.md', '# Docs\n\n[Guide](guide.md#привет-мир)\n')
        self.write('docs/guide.md', '# Привет мир\n\n[Home](README.md)\n')

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    def test_valid_unicode_anchor_and_navigation(self):
        self.assertEqual(docs.validate(self.root), [])

    def test_missing_file_and_anchor_are_reported(self):
        self.write('docs/guide.md', '# Привет мир\n\n[Bad](absent.md) [Anchor](README.md#missing)\n')
        errors = '\n'.join(docs.validate(self.root))
        self.assertIn('missing local target', errors)
        self.assertIn('missing anchor', errors)

    def test_orphan_is_reported_even_if_it_links_back(self):
        self.write('docs/orphan.md', '# Orphan\n\n[Home](README.md)\n')
        self.assertIn('unreachable', '\n'.join(docs.validate(self.root)))

    def test_fenced_examples_are_not_links_or_headings(self):
        self.write('docs/guide.md', '# Привет мир\n\n```md\n# Example\n[Not a link](absent.md)\n```\n')
        self.assertEqual(docs.validate(self.root), [])
        self.write('docs/guide.md', '# Привет мир\n\n```sh\n')
        self.assertIn('unclosed code fence', '\n'.join(docs.validate(self.root)))

    def test_duplicate_formatted_headings_match_github_anchors(self):
        self.assertEqual(docs.anchors('# `Foo`!\n## **Foo**\n## Foo-1\n## Foo\n'),
                         {'foo', 'foo-1', 'foo-1-1', 'foo-2'})

    def test_escape_from_repo_is_not_accepted(self):
        self.write('docs/guide.md', '# Привет мир\n\n[Outside](../../outside.md)\n')
        self.assertIn('missing local target', '\n'.join(docs.validate(self.root)))

    def test_historical_internals_excluded_but_links_to_archive_checked(self):
        self.write('docs/audits/old.md', '# Old\n\n[Old path](gone.md)\n')
        self.assertEqual(docs.validate(self.root), [])
        self.write('docs/guide.md', '# Привет мир\n\n[Archive](audits/missing.md)\n')
        self.assertIn('missing local target', '\n'.join(docs.validate(self.root)))

    def test_build_requirements_detect_sdk_drift(self):
        self.write('app/build.gradle.kts', 'minSdk = 29\ntargetSdk = 36\nversion = release(37) { minorApiLevel = 1 }\nsourceCompatibility = JavaVersion.VERSION_17\n')
        self.write('.github/workflows/android.yml', "java-version: '21'\nbuild-tools;36.0.0\n")
        self.write('docs/development/build.md', '\n'.join(f'| {key} | {value} |' for key, value in [
            ('Android minSdk','29'), ('Android targetSdk','36'), ('Android compileSdk','37.1'),
            ('Java bytecode','17'), ('JDK для Gradle','21'), ('Android build-tools','36.0.0')]))
        self.assertEqual(docs.build_contract(self.root), [])
        self.write('app/build.gradle.kts', (self.root / 'app/build.gradle.kts').read_text().replace('minSdk = 29','minSdk = 30'))
        self.assertIn('minSdk', '\n'.join(docs.build_contract(self.root)))


class LegalAssetTests(unittest.TestCase):
    def test_check_is_read_only_and_full_texts_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = {
                'NOTICE': 'Notice\n', 'LICENSE': 'Full GPL\n', 'third_party/Apache-2.0.txt': 'Full Apache\n',
                'docs/policies/privacy.md': '# Privacy\n\nUnicode: данные 🎵\n',
                'docs/policies/third-party-notices.md': '# Components\n',
            }
            for name, text in sources.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
            self.assertEqual(len(legal.sync(root, check=True)), 4)
            self.assertFalse((root / 'app').exists())
            legal.sync(root)
            self.assertEqual(legal.sync(root, check=True), [])
            output = root / 'app/src/main/assets/legal'
            expected = 'Notice\n\n\nFull GPL\n\n\n# Components\n\n\nFull Apache\n'
            self.assertEqual((output / 'licenses.txt').read_text(), expected)
            # CRLF drift must be detected without rewriting in --check mode.
            privacy = output / 'privacy.txt'
            canonical = privacy.read_bytes()
            privacy.write_bytes(canonical.replace(b'\n', b'\r\n'))
            self.assertEqual(legal.sync(root, check=True), ['app/src/main/assets/legal/privacy.txt'])
            self.assertIn(b'\r\n', privacy.read_bytes())
            legal.sync(root)
            self.assertEqual(privacy.read_bytes(), canonical)
            (root / 'docs/policies/privacy.md').write_text('Updated privacy\n')
            before = (output / 'privacy.txt').read_bytes()
            self.assertEqual(legal.sync(root, check=True), ['app/src/main/assets/legal/privacy.txt'])
            self.assertEqual((output / 'privacy.txt').read_bytes(), before)
            legal.sync(root)
            self.assertEqual((output / 'privacy.txt').read_text(), 'Updated privacy\n')
