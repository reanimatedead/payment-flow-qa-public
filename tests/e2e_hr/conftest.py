"""Fixtures for the HR browser tests.

Like tests/authz, each pytest-xdist worker (or "master") gets its own SQLite file under
tmp_path_factory, handed to the app through the HR_DB_PATH environment variable.
"""
from __future__ import annotations

import os
import socket
import threading
import time

import pytest
import uvicorn

from hr_app.main import create_app


@pytest.fixture(scope="session")
def hr_db_path(tmp_path_factory) -> str:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    return str(tmp_path_factory.mktemp(f"hr_db_{worker}") / f"hr_e2e_{worker}.sqlite")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(hr_db_path):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HR_DB_PATH", hr_db_path)
        app = create_app()
    repo = app.state.repo
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", repo
    srv.should_exit = True
    t.join(5)
