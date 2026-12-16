"""The app over a real TLS connection (README "known gaps": HTTPS was untested).

A throwaway self-signed certificate for 127.0.0.1 is made with openssl; the client trusts only
that certificate, so the test fails if TLS does not actually verify. Production TLS (a real
certificate, a load balancer) is still outside this repository.
"""
from __future__ import annotations

import http.client
import shutil
import ssl
import subprocess
import threading
import time

import pytest
import uvicorn

from hr_app.main import SECURITY_HEADERS, create_app

from .conftest import _free_port

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")


@pytest.fixture(scope="module")
def tls_server(tmp_path_factory, hr_db_path):
    d = tmp_path_factory.mktemp("tls")
    key, cert = d / "key.pem", d / "cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
         "-addext", "subjectAltName=IP:127.0.0.1"],
        check=True, capture_output=True,
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HR_DB_PATH", hr_db_path)
        app = create_app()
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                        ssl_keyfile=str(key), ssl_certfile=str(cert)))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    yield port, str(cert)
    srv.should_exit = True
    t.join(5)


def _get(port, cafile, path):
    ctx = ssl.create_default_context(cafile=cafile)  # verifies the chain and the host name (IP SAN)
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=10)
    conn.request("GET", path)
    r = conn.getresponse()
    r.read()
    return r


@pytest.mark.parametrize("path", ["/health", "/ui", "/no-such-page"])
def test_every_response_over_tls_carries_hsts_and_the_other_headers(tls_server, path):
    port, cafile = tls_server
    r = _get(port, cafile, path)
    for name, value in SECURITY_HEADERS.items():
        assert r.getheader(name) == value, (path, name)
    # Written out here, not imported from the app: a typo in the app must make this fail.
    assert r.getheader("Strict-Transport-Security") == "max-age=31536000; includeSubDomains"


def test_tls_is_really_verified_not_just_encrypted(tls_server):
    port, _ = tls_server
    with pytest.raises(ssl.SSLCertVerificationError):
        _get(port, None, "/health")  # system trust store does not know the throwaway cert


def test_plain_http_to_the_tls_port_gets_no_page(tls_server):
    port, _ = tls_server
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/health")
        status = conn.getresponse().status
    except (ConnectionError, http.client.HTTPException, OSError):
        status = None
    assert status != 200
