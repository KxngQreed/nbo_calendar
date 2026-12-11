from __future__ import annotations

from pathlib import Path

import pytest

from nbo.core.paths import Paths
from nbo.core.settings import SECRET_HELP, Settings, write_default_config
from nbo.storage.db import Store


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """Every test gets its own empty home folder and no secrets from the real environment."""
    monkeypatch.setenv("NBO_HOME", str(tmp_path))
    for name in SECRET_HELP:
        monkeypatch.delenv(name.upper(), raising=False)
    return Paths(tmp_path)


@pytest.fixture
def paths(isolated_home: Paths) -> Paths:
    write_default_config(isolated_home.config_file)
    isolated_home.ensure()
    return isolated_home


@pytest.fixture
def settings(paths: Paths) -> Settings:
    return Settings.load(paths)


@pytest.fixture
def store(paths: Paths) -> Store:
    return Store(paths.database)
