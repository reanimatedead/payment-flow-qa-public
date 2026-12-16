"""Every response carries the same security headers: /api, /ui and its files, /health, and 404s.

ZAP (run 49123520563) reported on /ui: no CSP (10038), no anti-clickjacking header (10020), no
nosniff (10021), no Permissions-Policy (10063), COEP/CORP missing (90004), and cacheable content
(10049) on /ui and on 404 responses.
"""
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import hr_app
from hr_app.main import SECURITY_HEADERS, create_app
from hr_app.repo import Repo

EXPECTED = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "cross-origin-resource-policy": "same-origin",
    "cross-origin-embedder-policy": "require-corp",
    "cross-origin-opener-policy": "same-origin",  # ZAP 90004, run 49610232364
}


@pytest.fixture
def client():
    return TestClient(create_app(Repo(":memory:")))


def assert_security_headers(r):
    for name, value in EXPECTED.items():
        assert r.headers.get(name) == value, (r.request.url, name)
    csp = r.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp, r.request.url
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    policy = r.headers.get("permissions-policy", "")
    for feature in ("camera=()", "microphone=()", "geolocation=()"):
        assert feature in policy, (r.request.url, feature)


@pytest.mark.parametrize(
    "path, status",
    [
        ("/api/employees", 401),  # API (no token)
        ("/ui", 200),
        ("/ui/app.js", 200),
        ("/ui/app.css", 200),
        ("/health", 200),
        ("/openapi.json", 200),
        ("/no-such-page", 404),
        ("/robots.txt", 404),
    ],
)
def test_headers_on_every_kind_of_response(client, path, status):
    r = client.get(path)
    assert r.status_code == status
    assert_security_headers(r)


def test_logged_in_api_response_has_them_too(client):
    repo = client.app.state.repo
    _, token = repo.create_user(repo.create_tenant("架空の会社"), "人事 架空", "hr")
    r = client.get("/api/employees", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert_security_headers(r)


def test_one_definition_of_the_headers():
    """The middleware sends exactly SECURITY_HEADERS; no second place sets cache headers."""
    assert {k.lower(): v for k, v in SECURITY_HEADERS.items()}.items() >= EXPECTED.items()
    source = (Path(hr_app.__file__).parent / "main.py").read_text(encoding="utf-8")
    assert source.count('"Cache-Control"') == 1


def test_ui_files_have_the_right_content_type(client):
    assert client.get("/ui/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/ui/app.css").headers["content-type"].startswith("text/css")


class _InlineFinder(HTMLParser):
    """Lists what the CSP would block. A real parser, not a regex: case, line breaks and
    attribute order do not hide anything (CodeQL py/bad-tag-filter, 2026-12-16)."""

    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        names = {name for name, _ in attrs}
        if tag == "script" and "src" not in names:
            self.found.append("inline <script>")
        if tag == "style":
            self.found.append("inline <style>")
        for name in names:
            if name.startswith("on"):
                self.found.append(f"inline event handler {name}")
            if name == "style":
                self.found.append("inline style attribute")


def _inline_parts(html):
    finder = _InlineFinder()
    finder.feed(html)
    return finder.found


@pytest.mark.parametrize(
    "bad",
    [
        "<SCRIPT>alert(1)</SCRIPT>",
        "<script\n>alert(1)</script>",
        '<script type="module">x</script>',
        "<Style>p{}</Style>",
        '<button ONCLICK="x()">a</button>',
        '<div STYLE="color:red">a</div>',
    ],
)
def test_inline_finder_catches_what_the_csp_blocks(bad):
    assert _inline_parts(bad), bad


def test_ui_page_has_nothing_inline_that_the_csp_would_block(client):
    html = client.get("/ui").text
    assert '<script src="/ui/app.js"></script>' in html
    assert '<link rel="stylesheet" href="/ui/app.css">' in html
    assert _inline_parts(html) == []


def test_swagger_pages_are_off(client):
    # They load scripts from a CDN, which the CSP blocks; /openapi.json stays for the API scan.
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_screen_files_are_not_in_the_api_description(client):
    """The ZAP API scan reads /openapi.json and expects JSON from every path in it. /ui and its files
    were listed there, so ZAP reported "Unexpected Content-Type" (100001) for HTML/CSS/JS. They are
    the screen, not the API, so they are left out of the description."""
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if p.startswith("/ui")]
    assert "/api/employees" in paths


@pytest.mark.parametrize("path", ["/health", "/ui", "/no-such-page"])
def test_no_hsts_over_plain_http(client, path):
    """RFC 6797 §7.2: a server MUST NOT send Strict-Transport-Security over plain HTTP.
    The TestClient speaks http://; the HTTPS side is tests/e2e_hr/test_tls.py."""
    assert "strict-transport-security" not in client.get(path).headers
