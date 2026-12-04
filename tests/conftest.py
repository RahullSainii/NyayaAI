"""Pytest configuration, test isolation, and minimal async fallback."""

import asyncio
import inspect
import os
import tempfile
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "asyncio: run the test as an asyncio coroutine")
    # Ensure config validation can import without requiring manual env vars, and
    # prevent local .env DATABASE_URL from pointing tests at a remote database.
    os.environ.setdefault("JWT_SECRET", "pytest-test-secret-that-is-long-enough-for-validation")
    os.environ["DATABASE_URL"] = ""


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch):
    """Isolate database, legacy user JSON, and rate limiters per test."""
    from backend import auth, config, db, rate_limit

    with tempfile.TemporaryDirectory(prefix="nyaya_test_", ignore_cleanup_errors=True) as tmp_dir:
        tmp_path = Path(tmp_dir)
        test_db = str(tmp_path / "test_nyayaai.db")
        test_users = str(tmp_path / "users.json")

        monkeypatch.setattr(config, "DATABASE_URL", "")
        monkeypatch.setattr(config, "DATABASE_PATH", test_db)
        monkeypatch.setattr(config, "USERS_FILE", test_users)

        monkeypatch.setattr(db, "DATABASE_URL", "")
        monkeypatch.setattr(db, "DATABASE_PATH", test_db)
        monkeypatch.setattr(db, "_pg_pool", None)

        monkeypatch.setattr(auth, "USERS_FILE", test_users)
        monkeypatch.setattr(auth, "_DB_READY", False)
        monkeypatch.setattr(auth, "_LEGACY_MIGRATED", False)

        rate_limit.reset_all_limiters()
        yield
        rate_limit.reset_all_limiters()


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    if pyfuncitem.config.pluginmanager.hasplugin("asyncio"):
        return None
    test_fn = pyfuncitem.obj
    if inspect.iscoroutinefunction(test_fn):
        funcargs = pyfuncitem.funcargs
        kwargs = {name: funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
        asyncio.run(test_fn(**kwargs))
        return True
    return None
