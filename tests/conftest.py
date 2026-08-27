"""Test fixtures: an isolated on-disk SQLite database per test session."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def _isolated_db(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Point the app at a throwaway database before anything imports the engine."""
    db_path = tmp_path_factory.mktemp("db") / "test.db"
    os.environ["SVSUB_DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["SVSUB_CLASS_WEIGHTS_PATH"] = str(
        Path(__file__).resolve().parents[1] / "data" / "class_weights.yaml"
    )

    from spiritvale.config import get_settings

    get_settings.cache_clear()

    from spiritvale.db import init_db, reset_engine

    reset_engine()
    init_db()


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from spiritvale.api.app import create_app

    with TestClient(create_app()) as test_client:
        yield test_client
