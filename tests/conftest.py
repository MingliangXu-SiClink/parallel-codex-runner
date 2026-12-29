"""Run the suite and its child processes with disposable application data."""
import os
import tempfile
from pathlib import Path

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # Do this before test collection. Several modules resolve paths at import
    # time and child workers must see the same private home as their parent.
    directory = tempfile.TemporaryDirectory(prefix="pcr-test-home-")
    config.add_cleanup(directory.cleanup)
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    home = Path(directory.name).resolve()
    for key in ("HOME", "USERPROFILE", "CFFIXED_USER_HOME"):
        env.setenv(key, str(home))
    for key, folder in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local")):
        if os.name == "nt":
            env.setenv(key, str(home / "AppData" / folder))
    for key in tuple(os.environ):
        if key in {"PCR_RECOVERY_COMPAT_PYTHON", "PCR_RETRY_WORKER_PYTHON"}:
            continue
        if key.startswith(("PCR_", "PCRD_", "CODEX_", "OPENAI_")) or key in {
            "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        }:
            env.delenv(key)
