"""Where Live In NBO keeps its files.

The "home" folder holds config.yaml, .env, the database and logs. It is, in order:
1. the NBO_HOME environment variable, if set;
2. the nearest folder (current or a parent) that contains config.yaml;
3. the current folder.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def find_home(start: Path | None = None) -> Path:
    env_home = os.environ.get("NBO_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / "config.yaml").is_file():
            return folder
    return here


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def config_file(self) -> Path:
        return self.home / "config.yaml"

    @property
    def env_file(self) -> Path:
        return self.home / ".env"

    @property
    def data_dir(self) -> Path:
        return self.home / "data"

    @property
    def database(self) -> Path:
        return self.data_dir / "nbo.sqlite3"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    def ensure(self) -> None:
        """Create the working folders if they don't exist yet."""
        for folder in (self.data_dir, self.media_dir, self.exports_dir, self.logs_dir):
            folder.mkdir(parents=True, exist_ok=True)


def get_paths(start: Path | None = None) -> Paths:
    return Paths(find_home(start))
