import os
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
import main


def test_main_wizard_aborted(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path)
    with patch("core.wizard.check_or_run_wizard", return_value=False):
        # .env file does not exist
        ret = main.main(["--wizard"])
        assert ret == 1


def test_main_missing_env_non_tty(tmp_path, monkeypatch):
    monkeypatch.setattr("core.config.get_base_dir", lambda: tmp_path)
    monkeypatch.setattr("core.wizard.get_base_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path)
    monkeypatch.setattr("core.wizard.is_env_configured", lambda: False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    for k in (
        "TG_TOKEN",
        "TG_CHAT_ID",
        "CONTROL_INTERFACE",
        "AUTH_METHOD",
        "SPID_USERNAME",
        "SIELTE_USERNAME",
        "CIE_USERNAME",
        "CIE_MODE",
        "SPID_PROVIDER",
        "CONTAINER",
        "DOCKER",
    ):
        monkeypatch.delenv(k, raising=False)
    ret = main.main([])
    assert ret == 1


def test_main_runs_telegram_mode(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("CONTROL_INTERFACE=telegram\nTG_TOKEN=123:ABC\nTG_CHAT_ID=456\n", encoding="utf-8")
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path)
    monkeypatch.setenv("CONTROL_INTERFACE", "telegram")
    monkeypatch.setenv("TG_TOKEN", "123:ABC")
    monkeypatch.setenv("TG_CHAT_ID", "456")

    mock_cfg = MagicMock()
    mock_cfg.settings = {}

    with patch("core.wizard.check_or_run_wizard", return_value=True), \
         patch("core.config.Config.load", return_value=mock_cfg), \
         patch("main.Controller") as mock_ctl_cls:
        mock_ctl = MagicMock()
        mock_ctl_cls.return_value = mock_ctl

        ret = main.main(["--nobot"])
        assert ret == 0
        assert mock_ctl_cls.called
        from services.telegram_bot import TelegramBot
        ui_arg = mock_ctl_cls.call_args[0][1]
        assert isinstance(ui_arg, TelegramBot)
        mock_ctl.run.assert_called_once_with(run_bot=False)


def test_main_runs_cli_mode(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("CONTROL_INTERFACE=cli\nSOUND_ALERT=true\n", encoding="utf-8")
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path)
    monkeypatch.setenv("CONTROL_INTERFACE", "cli")
    monkeypatch.setenv("SOUND_ALERT", "true")
    monkeypatch.delenv("TG_TOKEN", raising=False)
    monkeypatch.delenv("TG_CHAT_ID", raising=False)

    mock_cfg = MagicMock()
    mock_cfg.settings = {}

    with patch("core.wizard.check_or_run_wizard", return_value=True), \
         patch("core.config.Config.load", return_value=mock_cfg), \
         patch("main.Controller") as mock_ctl_cls:
        mock_ctl = MagicMock()
        mock_ctl_cls.return_value = mock_ctl

        ret = main.main(["--nobot"])
        assert ret == 0
        assert mock_ctl_cls.called
        from services.cli_ui import CliUI
        ui_arg = mock_ctl_cls.call_args[0][1]
        assert isinstance(ui_arg, CliUI)
        assert ui_arg.sound_alert is True
        mock_ctl.run.assert_called_once_with(run_bot=False)


def test_main_starts_profiles_with_one_shared_telegram_poller(tmp_path, monkeypatch):
    from core.config import Config

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "users.yaml").write_text("users: []\n", encoding="utf-8")
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path)
    cfg = Config(users=[
        {"id": "mario", "auth": {"method": "spid"}, "telegram": {"token": "shared", "chat_id": "100"}},
        {"id": "laura", "auth": {"method": "cie"}, "telegram": {"token": "shared", "chat_id": "200"}},
    ])

    with patch("main.setup_logging"), \
         patch("core.wizard.check_or_run_wizard", return_value=True), \
         patch("core.config.Config.load", return_value=cfg), \
         patch("services.updater.check_and_log_startup_banner"), \
         patch("main.Controller") as controller_class:
        controllers = [MagicMock(), MagicMock()]
        controller_class.side_effect = controllers

        assert main.main(["--nobot"]) == 0

    assert controller_class.call_count == 2
    first_bot = controller_class.call_args_list[0].args[1]
    second_bot = controller_class.call_args_list[1].args[1]
    assert first_bot._polling_enabled is True
    assert second_bot._polling_enabled is False
    assert first_bot._chat_routes["100"] is first_bot
    assert first_bot._chat_routes["200"] is second_bot
    controllers[0].run.assert_called_once_with(run_bot=False)
    controllers[1].run.assert_called_once_with(run_bot=False)


def test_pyinstaller_spec_includes_all_local_modules():
    import ast
    root = Path(__file__).resolve().parent.parent
    spec_src = (root / "prenotazioni.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_src)
    hidden = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "hiddenimports":
                    if isinstance(node.value, ast.List):
                        for elt in node.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                hidden.add(elt.value)

    missing = []
    for pkg in ("core", "flows", "services", "state"):
        assert pkg in hidden, f"Package {pkg} missing from prenotazioni.spec hiddenimports"
        for py_file in sorted((root / pkg).glob("*.py")):
            if py_file.name == "__init__.py":
                continue
            mod = f"{pkg}.{py_file.stem}"
            if mod not in hidden:
                missing.append(mod)
    assert not missing, f"Local modules missing from prenotazioni.spec hiddenimports: {missing}"
