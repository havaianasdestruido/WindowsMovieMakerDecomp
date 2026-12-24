"""Canonical-URL contract for the GitHub Pages site.

The site is published at ``https://pato.is-a.dev/WindowsMovieMakerDecomp``. These
tests pin the single source of that origin, the page-to-URL mapping used by the
audit, and the audit's failure modes, without needing Ruby, Node or a network.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))

import check_canonical_urls as canonical  # noqa: E402

ORIGIN = 'https://pato.is-a.dev'
BASE_PATH = '/WindowsMovieMakerDecomp'


def read(relative):
    return (ROOT / relative).read_text(encoding='utf-8')


def page(head_tags=''):
    return f'<!doctype html><html><head>{head_tags}</head><body>page</body></html>'


def canonical_tag(href):
    return f'<link rel="canonical" href="{href}">'


class CanonicalPathMapping(unittest.TestCase):
    def test_index_documents_map_to_directory_urls(self):
        self.assertEqual(canonical.expected_path(Path('index.html'), BASE_PATH), '/WindowsMovieMakerDecomp/')
        self.assertEqual(
            canonical.expected_path(Path('docs/index.html'), BASE_PATH),
            '/WindowsMovieMakerDecomp/docs/',
        )

    def test_generated_pages_map_to_extensionless_urls(self):
        self.assertEqual(
            canonical.expected_path(Path('docs/architecture/overview.html'), BASE_PATH),
            '/WindowsMovieMakerDecomp/docs/architecture/overview',
        )

    def test_page_url_uses_the_custom_origin(self):
        self.assertEqual(
            canonical.page_url(Path('index.html'), ORIGIN, BASE_PATH),
            'https://pato.is-a.dev/WindowsMovieMakerDecomp/',
        )


class SiteAudit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.site = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, relative, text):
        path = self.site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def assert_clean(self):
        violations, pages = canonical.audit_site(self.site)
        self.assertEqual([v.render() for v in violations], [])
        self.assertGreater(pages, 0)

    def assert_violation(self, fragment):
        violations, _ = canonical.audit_site(self.site)
        rendered = '\n'.join(v.render() for v in violations)
        self.assertIn(fragment, rendered)

    def test_valid_site_passes_and_counts_pages(self):
        self.write('index.html', page(
            canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/') +
            '<meta property="og:url" content="https://pato.is-a.dev/WindowsMovieMakerDecomp/">' +
            '<meta name="twitter:url" content="https://pato.is-a.dev/WindowsMovieMakerDecomp/">'
        ))
        self.write('docs/overview.html', page(
            canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/docs/overview') +
            '<meta property="og:url" content="https://pato.is-a.dev/WindowsMovieMakerDecomp/docs/overview">'
        ))
        self.write('sitemap.xml', (
            '<urlset><url><loc>https://pato.is-a.dev/WindowsMovieMakerDecomp/</loc></url>'
            '<url><loc>https://pato.is-a.dev/WindowsMovieMakerDecomp/docs/overview</loc></url></urlset>'
        ))
        self.assert_clean()
        _, pages = canonical.audit_site(self.site)
        self.assertEqual(pages, 2)

    def test_404_pages_are_not_audited(self):
        self.write('index.html', page(canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/')))
        self.write('404.html', page(canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/404.html')))
        self.assert_clean()

    def test_old_host_is_rejected(self):
        self.write('index.html', page(
            canonical_tag('https://havaianasdestruido.github.io/WindowsMovieMakerDecomp/')
        ))
        self.assert_violation('canonical host is')
        self.assert_violation("mentions retired host 'havaianasdestruido.github.io'")

    def test_missing_canonical_is_rejected(self):
        self.write('index.html', page('<meta name="description" content="x">'))
        self.assert_violation('missing <link rel="canonical">')

    def test_duplicate_canonicals_are_rejected(self):
        tag = canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/')
        self.write('index.html', page(tag + tag))
        self.assert_violation('2 canonical tags found')

    def test_canonical_without_project_path_is_rejected(self):
        self.write('index.html', page(canonical_tag('https://pato.is-a.dev/')))
        self.assert_violation("expected '/WindowsMovieMakerDecomp/'")

    def test_trailing_slash_mismatch_is_rejected(self):
        self.write('docs/overview.html', page(
            canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/docs/overview/')
        ))
        self.assert_violation("expected '/WindowsMovieMakerDecomp/docs/overview'")

    def test_http_canonical_is_rejected(self):
        self.write('index.html', page(canonical_tag('http://pato.is-a.dev/WindowsMovieMakerDecomp/')))
        self.assert_violation('canonical must use https')

    def test_social_url_mismatch_is_rejected(self):
        self.write('index.html', page(
            canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/') +
            '<meta property="og:url" content="https://havaianasdestruido.github.io/WindowsMovieMakerDecomp/">'
        ))
        self.assert_violation('og:url is')

    def test_sitemap_with_old_host_is_rejected(self):
        self.write('sitemap.xml', (
            '<urlset><url><loc>https://havaianasdestruido.github.io/WindowsMovieMakerDecomp/</loc></url></urlset>'
        ))
        self.assert_violation('sitemap URL uses wrong host')

    def test_cli_exit_codes(self):
        self.write('index.html', page(canonical_tag('https://pato.is-a.dev/WindowsMovieMakerDecomp/')))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(canonical.main([str(self.site)]), 0)
            self.assertEqual(canonical.main([str(self.site / 'missing')]), 2)

        self.write('index.html', page(canonical_tag('https://havaianasdestruido.github.io/WindowsMovieMakerDecomp/')))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(canonical.main([str(self.site)]), 1)


class CanonicalOriginIsSingleSourced(unittest.TestCase):
    """Every configuration surface must name the same origin and project path."""

    def test_checker_defaults(self):
        self.assertEqual(canonical.DEFAULT_ORIGIN, ORIGIN)
        self.assertEqual(canonical.DEFAULT_BASE_PATH, BASE_PATH)

    def test_jekyll_config(self):
        config = read('_config.yml')
        self.assertRegex(config, r'(?m)^url:\s*"https://pato\.is-a\.dev"\s*$')
        self.assertRegex(config, r'(?m)^baseurl:\s*"/WindowsMovieMakerDecomp"\s*$')

    def test_docusaurus_config(self):
        config = read('website/docusaurus.config.js')
        self.assertIn("const siteUrl = 'https://pato.is-a.dev';", config)
        self.assertIn("WMMR_DOCS_BASE_URL || '/WindowsMovieMakerDecomp/docs/'", config)

    def test_offline_build_defaults(self):
        self.assertEqual(read('tools/build_site.py').count('DEFAULT_BASEURL = "/WindowsMovieMakerDecomp"'), 1)
        self.assertIn('"site.url": "https://pato.is-a.dev"', read('tools/build_site.py'))

    def test_head_uses_the_configured_origin(self):
        head = read('_includes/head.html')
        self.assertIn('{%- assign canonical_url = page.url | absolute_url -%}', head)
        self.assertIn('<link rel="canonical" href="{{ canonical_url }}">', head)
        self.assertIn('<meta property="og:url" content="{{ canonical_url }}">', head)
        self.assertNotIn('havaianasdestruido.github.io', head)

    def test_deploy_workflow_runs_the_audit(self):
        workflow = read('.github/workflows/docs.yml')
        self.assertIn('python3 tools/check_canonical_urls.py _site', workflow)
        self.assertIn("if: github.event_name != 'pull_request'", workflow)

    def test_site_sources_do_not_mention_the_retired_host(self):
        sources = [
            '_config.yml',
            '_includes/head.html',
            '_includes/header.html',
            '_includes/footer.html',
            '_layouts/default.html',
            'index.html',
            'website/docusaurus.config.js',
            'tools/build_site.py',
        ]
        for source in sources:
            with self.subTest(source=source):
                self.assertNotIn('havaianasdestruido.github.io', read(source))

        for doc in (ROOT / 'website' / 'docs').rglob('*.md*'):
            with self.subTest(source=str(doc.relative_to(ROOT))):
                self.assertNotIn('havaianasdestruido.github.io', doc.read_text(encoding='utf-8'))

    def test_no_hardcoded_canonical_domains_outside_the_audit(self):
        # Only the audit itself may name the retired host (to detect it).
        for path in (ROOT / 'tools').glob('*.py'):
            if path.name == 'check_canonical_urls.py':
                continue
            with self.subTest(tool=path.name):
                self.assertNotIn('havaianasdestruido.github.io', path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
