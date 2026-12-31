"""Global pytest fixtures and test environment configuration."""

from __future__ import annotations

import pytest

from core.config import ENV_FILE


def _dotenv_keys() -> list[str]:
    if not ENV_FILE.exists():
        return []
    return [
        line.split("=", 1)[0].strip()
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.strip().startswith("#")
    ]


@pytest.fixture(autouse=True)
def isolate_tests_from_local_install(monkeypatch, tmp_path_factory):
    """Keep tests away from the developer's real .env values and runtime files."""
    for key in _dotenv_keys():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("DEBUG_DUMP_DIR", raising=False)

    workdir = tmp_path_factory.mktemp("workdir")
    (workdir / "data").mkdir()
    monkeypatch.chdir(workdir)
    # This one builds an absolute path inside the project
    monkeypatch.setattr(
        "flows.new_booking.NewBookingFlow._data_dir", lambda self: workdir / "data"
    )


@pytest.fixture(autouse=True)
def silence_sound_alerts_in_tests(monkeypatch):
    """Disable sound alerts globally during all test runs to ensure quiet execution."""
    monkeypatch.setenv("SOUND_ALERT", "false")

