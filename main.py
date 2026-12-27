#!/usr/bin/env python3
"""Entrypoint: launches the monitor in poller and/or Telegram bot or CLI terminal mode.

Usage:
    python main.py            # poller + UI (Telegram bot or CLI interactive shell)
    python main.py --nobot    # poller only (runs UI in another process)
    python main.py --wizard   # rerun configuration wizard

Config via env (especially for Docker):
    CONTROL_INTERFACE, TG_TOKEN, TG_CHAT_ID, SOUND_ALERT
"""
from __future__ import annotations

import logging
import os
import sys
import threading

from core.config import Config, section, env_token, get_base_dir
from services.scheduler import Controller


def setup_logging(cfg: Config) -> None:
    lconf = cfg.settings.get("logging", {})
    level = getattr(logging, lconf.get("level", "INFO").upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler()],
    )
    # Optional file logging
    logfile = lconf.get("file")
    if logfile:
        from pathlib import Path
        try:
            Path(logfile).parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(logfile, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
            logging.getLogger().addHandler(fh)
        except Exception as e:
            logging.warning("Impossibile aprire il file di log %s: %s", logfile, e)


def main(argv: list[str] | None = None) -> int:
    try:
        os.chdir(get_base_dir())
    except Exception:
        pass

    argv = argv if argv is not None else sys.argv[1:]
    run_bot = "--nobot" not in argv
    force_wizard = any(arg in argv for arg in ("--wizard", "--setup", "-w"))

    # Avvia la configurazione guidata se il file .env non esiste o se è forzata via argomenti
    from core.wizard import check_or_run_wizard
    user_config = get_base_dir() / "config" / "users.yaml"
    wizard_ok = user_config.exists() and not force_wizard
    if not wizard_ok:
        wizard_ok = check_or_run_wizard(force=force_wizard)
    if not wizard_ok:
        target_env = get_base_dir() / ".env"
        if force_wizard or not target_env.exists() or target_env.stat().st_size == 0:
            return 1

    cfg = Config.load()

    setup_logging(cfg)
    log = logging.getLogger("main")

    from services.updater import check_and_log_startup_banner
    check_and_log_startup_banner(cfg, log)

    from core.config import configs_for_users
    try:
        user_configs = configs_for_users(cfg) if isinstance(getattr(cfg, "users", None), list) else []
    except ValueError as error:
        log.error("Configurazione multi-utente non valida: %s", error)
        return 1
    if user_configs:
        from services.telegram_bot import TelegramBot

        controllers = []
        profile_bots = {}
        for user_id, user_cfg, data_dir in user_configs:
            tg_cfg = user_cfg.settings["telegram"]
            bot = TelegramBot(
                token=tg_cfg["token"],
                chat_id=tg_cfg["chat_id"],
                chat_id_secondary=tg_cfg.get("chat_id_secondary", ""),
            )
            profile_bots.setdefault(tg_cfg["token"], []).append(bot)
            controllers.append(Controller(user_cfg, bot, data_dir=data_dir))

        for bots in profile_bots.values():
            bots[0].configure_routes(bots)

        log.info("Avvio di %d profili utente isolati", len(controllers))
        threads = [
            threading.Thread(
                target=controller.run,
                kwargs={"run_bot": run_bot},
                name=f"user-{user_id}",
                daemon=True,
            )
            for (user_id, _, _), controller in zip(user_configs, controllers)
        ]
        for thread in threads:
            thread.start()
        try:
            for thread in threads:
                thread.join()
        except KeyboardInterrupt:
            log.info("Arresto richiesto; chiusura dei profili in corso")
        return 0

    # Detect interface mode: Telegram vs CLI Terminal
    ctrl_interface = os.environ.get("CONTROL_INTERFACE", "").strip().lower()
    tg = section(cfg, "telegram")
    tg_token = env_token("TG_TOKEN", tg.get("token", ""))
    tg_chat_id = env_token("TG_CHAT_ID", tg.get("chat_id", ""))

    if ctrl_interface == "cli" or not (tg_token and tg_chat_id):
        log.info("Avvio in modalita Terminale / CLI (senza Telegram)")
        from services.cli_ui import CliUI
        from services.sound import is_sound_enabled
        ui = CliUI(sound_alert=is_sound_enabled())
    else:
        log.info("Avvio con interfaccia Telegram Bot")
        from services.telegram_bot import TelegramBot
        ui = TelegramBot(
            token=tg_token,
            chat_id=tg_chat_id,
            chat_id_secondary=env_token("TG_CHAT_ID_SECONDARY", tg.get("chat_id_secondary", "")),
        )

    ctl = Controller(cfg, ui)
    ctl.run(run_bot=run_bot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
