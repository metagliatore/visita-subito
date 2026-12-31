"""Regression tests for defects in logging, login input and Telegram handling."""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import Config
from services.telegram_bot import TelegramBot


def _bot():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._wizard = {}
    return bot


def test_log_file_does_not_contain_telegram_token(tmp_path, caplog):
    from main import setup_logging

    root = logging.getLogger()
    before = list(root.handlers)
    logfile = tmp_path / "app.log"
    httpx_log = logging.getLogger("httpx")
    previous_level = httpx_log.level
    caplog.set_level(logging.INFO)
    try:
        setup_logging(Config(settings={"logging": {"level": "INFO", "file": str(logfile)}}))
        httpx_log.info("HTTP Request: POST https://api.telegram.org/bot123456:SECRET/getUpdates")
        logging.getLogger("main").info("marker")
        content = logfile.read_text(encoding="utf-8")
    finally:
        httpx_log.setLevel(previous_level)
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()

    assert "marker" in content
    assert "123456:SECRET" not in content


@pytest.mark.parametrize("code", ["123456", "792034", "120012"])
def test_otp_typed_during_fallback_prompt_is_not_read_as_menu_choice(code):
    bot = _bot()
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    bot._received_otp = None
    update = MagicMock()
    update.effective_chat.id = 12345
    update.message.text = code
    update.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(update, MagicMock()))

    assert (bot._auth_choice, bot._received_otp) == ("otp", code)


@pytest.mark.parametrize(("text", "choice"), [("1", "notify"), ("2", "otp")])
def test_numbered_menu_choices_still_work(text, choice):
    bot = _bot()
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    update = MagicMock()
    update.effective_chat.id = 12345
    update.message.text = text
    update.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(update, MagicMock()))

    assert bot._auth_choice == choice


def test_wizard_rejects_end_date_before_start_date():
    bot = _bot()
    bot._wizard = {12345: {"step": "range_a", "data_dal": "20/01/2027"}}
    bot._chiedi_fascia = AsyncMock()
    update = MagicMock()
    update.callback_query.answer = AsyncMock()

    asyncio.run(bot._data_selezionata(update, 12345, date(2027, 1, 10)))

    assert "data_a" not in bot._wizard[12345]
    bot._chiedi_fascia.assert_not_called()
    update.callback_query.answer.assert_awaited_once()


def test_unauthorized_button_press_is_refused_without_crashing():
    bot = _bot()
    update = MagicMock(spec=["callback_query", "effective_chat"])
    update.effective_chat.id = 99999
    update.callback_query.answer = AsyncMock()

    asyncio.run(bot._h_callback(update, MagicMock()))

    update.callback_query.answer.assert_awaited_once_with("Non autorizzato")
