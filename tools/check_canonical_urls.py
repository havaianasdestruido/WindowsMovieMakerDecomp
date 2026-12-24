#!/usr/bin/env python3
"""tools/check_canonical_urls.py

Audit the assembled GitHub Pages output (``_site/``) so the canonical story cannot
drift again.

The site is published under the custom domain ``https://pato.is-a.dev`` at the
project path ``/WindowsMovieMakerDecomp``. Every page must therefore declare:

    <link rel="canonical" href="https://pato.is-a.dev/WindowsMovieMakerDecomp/…">

and the URL must be the one that actually serves the file (the landing page ends
with ``/``; documentation pages are emitted as ``<route>.html`` and served
without an extension). Open Graph / Twitter URLs must agree with it, and no page,
sitemap or text asset may mention the retired ``havaianasdestruido.github.io``
host.

Usage:
    python3 tools/check_canonical_urls.py _site
    python3 tools/check_canonical_urls.py _site --origin https://pato.is-a.dev \
        --base-path /WindowsMovieMakerDecomp

Exit status is 0 only when every page passes. Designed for CI: the pull request
build and the deploy build both run it before the artifact is uploaded.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ORIGIN = "https://pato.is-a.dev"
DEFAULT_BASE_PATH = "/WindowsMovieMakerDecomp"

# Hosts that used to serve this site. They now redirect to the canonical origin,
# so a canonical pointing at them is an "alternate page with a redirect" that
# Google refuses to index.
LEGACY_HOSTS = ("havaianasdestruido.github.io",)

# 404 documents are intentionally excluded: they are not indexed and Docusaurus
# gives them a literal ``<route>404.html`` canonical.
SKIP_HTML_NAMES = {"404.html"}

CANONICAL_TAG_RE = re.compile(
    r"<link\b(?=[^>]*\brel\s*=\s*[\"']canonical[\"'])[^>]*>", re.IGNORECASE
)
META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
HREF_RE = re.compile(r"\bhref\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)
CONTENT_RE = re.compile(r"\bcontent\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)
ATTR_RE = re.compile(r"\b(property|name)\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)

SOCIAL_URL_KEYS = {"og:url", "twitter:url"}
TEXT_ASSET_SUFFIXES = {".html", ".htm", ".xml", ".txt", ".json", ".md", ".svg"}


@dataclass(frozen=True)
class Violation:
    path: str
    message: str

    def render(self) -> str:
        return f"{self.path}: {self.message}"


def normalize_origin(origin: str) -> str:
    origin = origin.strip().rstrip("/")
    parts = urllib.parse.urlsplit(origin)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"origin must be an absolute https URL, got {origin!r}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(f"origin must not carry a path, got {origin!r}")
    return origin


def normalize_base_path(base_path: str) -> str:
    base_path = "/" + base_path.strip().strip("/")
    return "/" if base_path == "/" else base_path.rstrip("/")


def expected_path(relative_html: Path, base_path: str) -> str:
    """Return the URL path that a generated HTML file is published at.

    * ``index.html`` (any depth) is served at the directory URL with a trailing
      slash: ``_site/index.html`` -> ``/WindowsMovieMakerDecomp/``.
    * every other page is emitted by Docusaurus as ``<route>.html`` and GitHub
      Pages serves it extensionless: ``docs/architecture/overview.html`` ->
      ``/WindowsMovieMakerDecomp/docs/architecture/overview``.
    """
    parts = list(relative_html.parts)
    if parts[-1] == "index.html":
        directory = parts[:-1]
        tail = "/".join(directory)
        return f"{base_path}/{tail}/" if tail else f"{base_path}/"
    return f"{base_path}/{'/'.join(parts[:-1] + [relative_html.stem])}"


def page_url(relative_html: Path, origin: str, base_path: str) -> str:
    return origin + expected_path(relative_html, base_path)


def extract_canonicals(text: str) -> list[str]:
    hrefs: list[str] = []
    for tag in CANONICAL_TAG_RE.findall(text):
        match = HREF_RE.search(tag)
        if match:
            hrefs.append(match.group(1).strip())
    return hrefs


def extract_social_urls(text: str) -> dict[str, list[str]]:
    """Return ``{key: [content, ...]}`` for og:url and twitter:url tags."""
    found: dict[str, list[str]] = {}
    for tag in META_TAG_RE.findall(text):
        key_match = ATTR_RE.search(tag)
        if not key_match:
            continue
        key = key_match.group(2).strip().lower()
        if key not in SOCIAL_URL_KEYS:
            continue
        content_match = CONTENT_RE.search(tag)
        if content_match:
            found.setdefault(key, []).append(content_match.group(1).strip())
    return found


def validate_canonical(
    relative_html: Path, hrefs: list[str], origin: str, base_path: str
) -> list[str]:
    """Validate the canonical declarations for one page and return messages."""
    problems: list[str] = []
    expected = page_url(relative_html, origin, base_path)
    expected_path_value = expected_path(relative_html, base_path)

    if not hrefs:
        return [f"missing <link rel=\"canonical\"> (expected {expected})"]
    if len(hrefs) > 1:
        problems.append(f"{len(hrefs)} canonical tags found, expected exactly 1")
        return problems

    href = hrefs[0]
    parts = urllib.parse.urlsplit(href)

    if parts.scheme != "https":
        problems.append(f"canonical must use https, got {href!r}")
    if parts.netloc != urllib.parse.urlsplit(origin).netloc:
        problems.append(
            f"canonical host is {parts.netloc or '(none)'!r}, expected "
            f"{urllib.parse.urlsplit(origin).netloc!r} ({href!r})"
        )
    if parts.query or parts.fragment:
        problems.append(f"canonical must not carry a query or fragment ({href!r})")
    if parts.path.endswith("/index.html"):
        problems.append(f"canonical must not name index.html ({href!r})")
    if parts.path != expected_path_value:
        problems.append(
            f"canonical path is {parts.path!r}, expected {expected_path_value!r}"
        )
    if href != expected:
        problems.append(f"canonical is {href!r}, expected {expected!r}")

    return problems


def validate_social(
    relative_html: Path, social: dict[str, list[str]], origin: str, base_path: str
) -> list[str]:
    problems: list[str] = []
    expected = page_url(relative_html, origin, base_path)
    for key, values in sorted(social.items()):
        if len(values) > 1:
            problems.append(f"{len(values)} {key} tags found, expected at most 1")
        for value in values:
            if value != expected:
                problems.append(f"{key} is {value!r}, expected {expected!r}")
    return problems


def audit_site(
    site_dir: Path, origin: str = DEFAULT_ORIGIN, base_path: str = DEFAULT_BASE_PATH
) -> tuple[list[Violation], int]:
    """Audit ``site_dir``; return (violations, audited_page_count)."""
    origin = normalize_origin(origin)
    base_path = normalize_base_path(base_path)
    site_dir = Path(site_dir)

    violations: list[Violation] = []
    pages = 0

    html_files = sorted(p for p in site_dir.rglob("*.html") if p.is_file())
    for html_file in html_files:
        rel = html_file.relative_to(site_dir)
        text = html_file.read_text(encoding="utf-8", errors="replace")
        if rel.name not in SKIP_HTML_NAMES:
            pages += 1
            for problem in validate_canonical(
                rel, extract_canonicals(text), origin, base_path
            ):
                violations.append(Violation(rel.as_posix(), problem))
            for problem in validate_social(
                rel, extract_social_urls(text), origin, base_path
            ):
                violations.append(Violation(rel.as_posix(), problem))
        for host in LEGACY_HOSTS:
            if host in text:
                violations.append(
                    Violation(rel.as_posix(), f"mentions retired host {host!r}")
                )

    for sitemap in sorted(site_dir.rglob("sitemap.xml")):
        rel = sitemap.relative_to(site_dir)
        text = sitemap.read_text(encoding="utf-8", errors="replace")
        for loc in LOC_RE.findall(text):
            parts = urllib.parse.urlsplit(loc)
            if parts.netloc != urllib.parse.urlsplit(origin).netloc:
                violations.append(
                    Violation(rel.as_posix(), f"sitemap URL uses wrong host: {loc!r}")
                )
                continue
            if not parts.path.startswith(base_path + "/"):
                violations.append(
                    Violation(
                        rel.as_posix(),
                        f"sitemap URL is outside {base_path}: {loc!r}",
                    )
                )
            if parts.path.endswith(".html"):
                violations.append(
                    Violation(
                        rel.as_posix(), f"sitemap URL must be extensionless: {loc!r}"
                    )
                )

    for asset in sorted(p for p in site_dir.rglob("*") if p.is_file()):
        if asset.suffix.lower() not in TEXT_ASSET_SUFFIXES:
            continue
        if asset.suffix.lower() == ".html":
            continue  # already scanned page by page
        rel = asset.relative_to(site_dir)
        text = asset.read_text(encoding="utf-8", errors="replace")
        for host in LEGACY_HOSTS:
            if host in text:
                violations.append(
                    Violation(rel.as_posix(), f"mentions retired host {host!r}")
                )

    return violations, pages


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify canonical URLs in the assembled GitHub Pages site."
    )
    parser.add_argument(
        "site_dir",
        nargs="?",
        default="_site",
        help="assembled site directory (default: _site)",
    )
    parser.add_argument(
        "--origin",
        default=DEFAULT_ORIGIN,
        help=f"canonical origin (default: {DEFAULT_ORIGIN})",
    )
    parser.add_argument(
        "--base-path",
        default=DEFAULT_BASE_PATH,
        help=f"project path on the origin (default: {DEFAULT_BASE_PATH})",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    site_dir = Path(args.site_dir)
    if not site_dir.is_dir():
        print(f"error: site directory not found: {site_dir}", file=sys.stderr)
        return 2

    violations, pages = audit_site(site_dir, args.origin, args.base_path)
    if violations:
        print(
            f"Canonical audit FAILED: {len(violations)} problem(s) across "
            f"{pages} page(s) in {site_dir}",
            file=sys.stderr,
        )
        for violation in violations:
            print(f"  {violation.render()}", file=sys.stderr)
        return 1

    print(
        f"Canonical audit passed: {pages} page(s) point at "
        f"{normalize_origin(args.origin)}{normalize_base_path(args.base_path)}/"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
