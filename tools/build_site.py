#!/usr/bin/env python3
"""
tools/build_site.py

Helper script to assemble and preview the Jekyll primary webpage + Docusaurus /docs
locally or in environments without Ruby/Jekyll.

The offline renderer implements the small Liquid subset the site actually uses
(variables, `absolute_url`, `assign`, `include` and simple `if` blocks) so a local
build reproduces the canonical URLs of the GitHub Pages build. The production
origin and project path come from the same defaults as tools/check_canonical_urls.py.
"""

import os
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "_site"
WEBSITE_DIR = REPO_ROOT / "website"
WEBSITE_BUILD_DIR = WEBSITE_DIR / "build"

DEFAULT_BASEURL = "/WindowsMovieMakerDecomp"

ASSIGN_RE = re.compile(
    r"{%-?\s*assign\s+([A-Za-z_][\w.]*)\s*=\s*(.+?)\s*-?%}", flags=re.DOTALL
)
VARIABLE_RE = re.compile(r"{{\s*(.+?)\s*}}", flags=re.DOTALL)


def _absolute_url(value: str, context: dict) -> str:
    """Liquid's `absolute_url`: site.url + site.baseurl + value."""
    origin = str(context.get("site.url", "")).strip().rstrip("/")
    baseurl = str(context.get("site.baseurl", "")).strip().strip("/")
    path = str(value).strip()
    if not path.startswith("/"):
        path = "/" + path
    url = f"{origin}/{baseurl}{path}" if baseurl else f"{origin}{path}"
    # Collapse accidental duplicate slashes without touching the "https://" scheme.
    return re.sub(r"(?<!:)/{2,}", "/", url)


def _evaluate(expression: str, context: dict) -> str:
    chunks = [chunk.strip() for chunk in expression.split("|")]
    token = chunks[0]
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        value = token[1:-1]
    else:
        value = context.get(token, "")

    for chunk in chunks[1:]:
        name, _, argument = chunk.partition(":")
        name, argument = name.strip(), argument.strip()
        if name == "absolute_url":
            value = _absolute_url(value, context)
        elif name == "append":
            suffix = argument.strip()
            if len(suffix) >= 2 and suffix[0] == suffix[-1] and suffix[0] in "\"'":
                suffix = suffix[1:-1]
            value = f"{value}{suffix}"
        else:
            raise ValueError(f"Unsupported Liquid filter in offline renderer: {name!r}")

    return str(value)


def render_liquid_simple(template_str: str, context: dict) -> str:
    """Simple Liquid variable & include substitution for local offline testing."""

    # Process includes: {% include head.html %}, etc.
    def include_replacer(match):
        inc_name = match.group(1).strip()
        inc_path = REPO_ROOT / "_includes" / inc_name
        if inc_path.exists():
            return render_liquid_simple(inc_path.read_text(encoding="utf-8"), context)
        return ""

    content = re.sub(r"{%\s*include\s+([a-zA-Z0-9_\-\.]+)\s*%}", include_replacer, template_str)

    # Process {% assign name = expression %} in document order.
    def assign_replacer(match):
        context[match.group(1)] = _evaluate(match.group(2), context)
        return ""

    content = ASSIGN_RE.sub(assign_replacer, content)

    # Process variables and filter chains: {{ site.baseurl }}, {{ page.url | absolute_url }}.
    content = VARIABLE_RE.sub(lambda match: _evaluate(match.group(1), context), content)

    # Clean any remaining simple conditionals or empty liquid tags if present
    content = re.sub(r"{%\s*if\s+[^%]+?\s*%}(.*?){%\s*endif\s*%}", r"\1", content, flags=re.DOTALL)
    content = re.sub(r"{%\s*[^%]+?\s*%}", "", content)
    return content


def build_jekyll_offline(baseurl: str = DEFAULT_BASEURL):
    """Renders Jekyll site without needing ruby/bundler installed."""
    print(f"[1/3] Building primary Jekyll site (baseurl='{baseurl}')...")
    SITE_DIR.mkdir(parents=True, exist_ok=True)

    context = {
        "site.title": "WindowsMovieMakerDecomp",
        "site.description": "Windows Live Movie Maker 2012 (codename Sundance) reconstructed from binary analysis as C++14 / ATL / WTL source, matching MSVC 11.0 binaries with 116 verified contract tests.",
        "site.url": "https://pato.is-a.dev",
        "site.baseurl": baseurl,
        "site.repository_url": "https://github.com/havaianasdestruido/WindowsMovieMakerDecomp",
        "page.title": "Windows Live Movie Maker 2012 Source Reconstruction",
        "page.description": "Windows Live Movie Maker 2012 (codename Sundance) reconstructed from binary analysis as C++14 / ATL / WTL source, matching MSVC 11.0 binaries with 116 verified contract tests.",
        "page.url": "/",
    }

    # Copy assets
    dest_assets = SITE_DIR / "assets"
    if dest_assets.exists():
        shutil.rmtree(dest_assets)
    shutil.copytree(REPO_ROOT / "assets", dest_assets)

    # Render index.html
    raw_index = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    # strip frontmatter
    if raw_index.startswith("---"):
        _, _, body = raw_index.split("---", 2)
    else:
        body = raw_index

    # Read default layout
    layout = (REPO_ROOT / "_layouts" / "default.html").read_text(encoding="utf-8")
    page_html = layout.replace("{{ content }}", body)
    rendered = render_liquid_simple(page_html, context)

    (SITE_DIR / "index.html").write_text(rendered, encoding="utf-8")
    (SITE_DIR / ".nojekyll").touch()
    print("  -> Primary Jekyll site built into _site/")


def merge_docusaurus_docs(baseurl: str = ""):
    """Copies Docusaurus build output into _site/docs/"""
    print("[2/3] Merging Docusaurus docs into _site/docs/...")
    docs_dest = SITE_DIR / "docs"
    if docs_dest.exists():
        shutil.rmtree(docs_dest)

    if not WEBSITE_BUILD_DIR.exists():
        print(f"ERROR: Docusaurus build directory {WEBSITE_BUILD_DIR} does not exist. Run 'npm --prefix website run build' first.")
        sys.exit(1)

    shutil.copytree(WEBSITE_BUILD_DIR, docs_dest)
    print("  -> Docusaurus docs merged into _site/docs/")


def verify_site_structure():
    """Validates the output directory has all required assets and pages."""
    print("[3/3] Verifying assembled site...")
    assert (SITE_DIR / "index.html").exists(), "Missing _site/index.html"
    assert (SITE_DIR / ".nojekyll").exists(), "Missing _site/.nojekyll"
    assert (SITE_DIR / "assets" / "css" / "style.css").exists(), "Missing _site/assets/css/style.css"
    assert (SITE_DIR / "docs" / "index.html").exists(), "Missing _site/docs/index.html"
    assert (SITE_DIR / "docs" / "architecture" / "overview.html").exists() or (SITE_DIR / "docs" / "architecture" / "overview" / "index.html").exists(), "Missing docs architecture overview page"

    # Canonical URLs must match the address that serves each page.
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from check_canonical_urls import audit_site

    violations, pages = audit_site(SITE_DIR)
    if violations:
        for violation in violations:
            print(f"  CANONICAL: {violation.render()}")
        raise SystemExit(f"Canonical audit failed for {len(violations)} problem(s)")

    print(f"  -> Verification complete! All files, routes and {pages} canonical tags intact.")


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BASEURL
    if not base.startswith("/"):
        base = "/" + base
    build_jekyll_offline(base)
    merge_docusaurus_docs(base)
    verify_site_structure()
