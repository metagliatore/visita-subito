"""Tests verifying multi-instance isolation (Docker Compose, frozen binaries, config/.env)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import yaml

from core.config import Config, _load_dotenv, get_base_dir, reload_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_frozen_executable_resolves_base_dir_per_folder(tmp_path, monkeypatch):
    mario_exe = tmp_path / "visita-subito-mario" / "prenotazioni.exe"
    laura_exe = tmp_path / "visita-subito-laura" / "prenotazioni.exe"
    mario_exe.parent.mkdir(parents=True)
    laura_exe.parent.mkdir(parents=True)

    monkeypatch.setattr(sys, "frozen", True, raising=False)

    monkeypatch.setattr(sys, "executable", str(mario_exe))
    mario_base = get_base_dir()

    monkeypatch.setattr(sys, "executable", str(laura_exe))
    laura_base = get_base_dir()

    assert mario_base == mario_exe.resolve().parent
    assert laura_base == laura_exe.resolve().parent
    assert mario_base != laura_base


def test_config_load_keeps_instances_isolated(tmp_path):
    mario_cfg_dir = tmp_path / "mario" / "config"
    laura_cfg_dir = tmp_path / "laura" / "config"
    mario_cfg_dir.mkdir(parents=True)
    laura_cfg_dir.mkdir(parents=True)

    (mario_cfg_dir / "settings.yaml").write_text(
        "auth:\n  method: spid\n  spid:\n    provider: sielte\n",
        encoding="utf-8",
    )
    (mario_cfg_dir / "monitors.yaml").write_text(
        "monitors:\n  - id: mario-visita\n    enabled: true\n",
        encoding="utf-8",
    )

    (laura_cfg_dir / "settings.yaml").write_text(
        "auth:\n  method: cie\n  cie:\n    mode: app\n",
        encoding="utf-8",
    )
    (laura_cfg_dir / "monitors.yaml").write_text(
        "monitors:\n  - id: laura-visita\n    enabled: true\n",
        encoding="utf-8",
    )

    mario_cfg = Config.load(mario_cfg_dir)
    laura_cfg = Config.load(laura_cfg_dir)

    assert mario_cfg.settings["auth"]["method"] == "spid"
    assert laura_cfg.settings["auth"]["method"] == "cie"
    assert [m["id"] for m in mario_cfg.active_monitors] == ["mario-visita"]
    assert [m["id"] for m in laura_cfg.active_monitors] == ["laura-visita"]

    mario_cfg.monitors.append({"id": "extra"})
    assert [m["id"] for m in laura_cfg.monitors] == ["laura-visita"]


def test_dotenv_load_and_reload_support_separate_instance_files(tmp_path):
    mario_env = tmp_path / ".env.mario"
    laura_env = tmp_path / ".env.laura"
    mario_env.write_text(
        "MULTI_INSTANCE_TEST_TOKEN=token-mario\nMULTI_INSTANCE_TEST_CHAT=100\n",
        encoding="utf-8",
    )
    laura_env.write_text(
        "MULTI_INSTANCE_TEST_TOKEN=token-laura\nMULTI_INSTANCE_TEST_CHAT=200\n",
        encoding="utf-8",
    )

    try:
        os.environ.pop("MULTI_INSTANCE_TEST_TOKEN", None)
        os.environ.pop("MULTI_INSTANCE_TEST_CHAT", None)

        _load_dotenv(mario_env)
        assert os.environ["MULTI_INSTANCE_TEST_TOKEN"] == "token-mario"
        assert os.environ["MULTI_INSTANCE_TEST_CHAT"] == "100"

        # _load_dotenv does not overwrite variables already set in the environment
        _load_dotenv(laura_env)
        assert os.environ["MULTI_INSTANCE_TEST_TOKEN"] == "token-mario"

        # reload_dotenv switches cleanly to the other instance's file
        reload_dotenv(laura_env)
        assert os.environ["MULTI_INSTANCE_TEST_TOKEN"] == "token-laura"
        assert os.environ["MULTI_INSTANCE_TEST_CHAT"] == "200"
    finally:
        os.environ.pop("MULTI_INSTANCE_TEST_TOKEN", None)
        os.environ.pop("MULTI_INSTANCE_TEST_CHAT", None)


def test_docker_compose_multi_isolates_services():
    compose_path = REPO_ROOT / "docker-compose.multi.yml"
    assert compose_path.exists()

    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = data.get("services", {})
    assert len(services) >= 2

    container_names = set()
    env_files = set()
    data_mounts = set()
    config_mounts = set()

    for name, svc in services.items():
        cname = svc.get("container_name")
        assert cname, f"Service {name} must define container_name"
        assert cname not in container_names, f"Duplicate container_name: {cname}"
        container_names.add(cname)

        svc_envs = svc.get("env_file", [])
        if isinstance(svc_envs, str):
            svc_envs = [svc_envs]
        assert svc_envs, f"Service {name} must define env_file"
        for env_file in svc_envs:
            assert env_file not in env_files, f"Shared env_file across services: {env_file}"
            env_files.add(env_file)

        mounts = {}
        for vol in svc.get("volumes", []):
            src, dst = vol.split(":", 1)
            mounts[dst.split(":", 1)[0]] = src

        assert "/app/data" in mounts, f"Service {name} must mount /app/data"
        assert "/app/config" in mounts, f"Service {name} must mount /app/config"
        assert mounts["/app/data"] not in data_mounts, f"Shared /app/data mount: {mounts['/app/data']}"
        assert mounts["/app/config"] not in config_mounts, f"Shared /app/config mount: {mounts['/app/config']}"
        data_mounts.add(mounts["/app/data"])
        config_mounts.add(mounts["/app/config"])
