"""Writing private values to the .env file (used by setup and by the Telegram listener)."""

from __future__ import annotations

import os

from dotenv import set_key

from nbo.core.paths import Paths

ENV_HEADER = (
    "# Live In NBO private keys. Created by `nbo setup`.\n"
    "# Never share this file or upload it anywhere.\n"
)


def save_env(paths: Paths, key: str, value: str) -> None:
    """Write one value to .env, creating the file (readable only by you) if needed."""
    env_file = paths.env_file
    if not env_file.exists():
        env_file.parent.mkdir(parents=True, exist_ok=True)
        env_file.write_text(ENV_HEADER, encoding="utf-8")
        if os.name != "nt":
            env_file.chmod(0o600)
    set_key(str(env_file), key, value, quote_mode="always")
    os.environ.pop(key, None)  # let the saved value win when settings are reloaded
