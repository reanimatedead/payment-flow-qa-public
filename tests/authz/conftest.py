"""Fixtures for the authorization tests.

Each pytest-xdist worker (or "master" when not running in parallel) gets its OWN SQLite file
under tmp_path_factory, so workers never touch each other's database. The app receives the
path the same way it does in production: through the HR_DB_PATH environment variable.
Every test still creates its own two companies, so tests inside one worker stay independent.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from hr_app.main import create_app
from hr_app.repo import Repo

from .world import build_world


@pytest.fixture(scope="session")
def hr_db_path(tmp_path_factory) -> str:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    return str(tmp_path_factory.mktemp(f"hr_db_{worker}") / f"hr_authz_{worker}.sqlite")


@pytest.fixture(scope="session")
def app(hr_db_path):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HR_DB_PATH", hr_db_path)
        yield create_app()


@pytest.fixture(scope="session")
def repo(app) -> Repo:
    return app.state.repo


@pytest.fixture(scope="session")
def client(app) -> TestClient:
    return TestClient(app)


@pytest.fixture
def world(repo):
    """Two brand-new tenants for every test."""
    return build_world(repo)
