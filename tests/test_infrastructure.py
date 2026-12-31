"""Behaviour of the browser wrapper, sound alerts, persistence, Telegram sending and approvals."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import telegram

from core.browser import Browser, BrowserSettings, find_chrome_executable
from flows.new_booking import NewBookingFlow
from services.approval import ApprovalQueue
from services.matcher import Slot
from services.sound import play_alert_sound
from services.telegram_bot import TelegramBot
from state.store import Store

SLOT = Slot(datetime=datetime(2099, 6, 4, 9, 0))


# ---- browser ----
def _browser(**settings):
    return Browser(BrowserSettings(**settings))


def test_browser_reuses_a_live_driver_and_replaces_a_dead_one():
    with patch("core.browser.webdriver.Chrome", side_effect=lambda **kw: MagicMock()) as chrome:
        browser = _browser()
        first = browser.start()
        assert browser.start() is first

        type(first).current_window_handle = property(MagicMock(side_effect=RuntimeError("gone")))
        second = browser.start()

    assert second is not first
    first.quit.assert_called_once()
    assert chrome.call_count == 2


def test_browser_retries_without_an_invalid_binary_path():
    recovered = MagicMock()
    with patch("core.browser.webdriver.Chrome", side_effect=[RuntimeError("bad path"), recovered]) as chrome, \
         patch("core.browser.find_chrome_executable", return_value=None):
        assert _browser(binary_path="C:/missing/chrome.exe").start() is recovered

    assert chrome.call_args.kwargs["options"].binary_location == ""


def test_browser_reports_an_actionable_error_when_nothing_starts():
    with patch("core.browser.webdriver.Chrome", side_effect=RuntimeError("boom")), \
         patch("core.browser.webdriver.Edge", side_effect=RuntimeError("boom")), \
         patch("core.browser.find_chromedriver_executable", return_value=None), \
         patch("core.browser.find_edge_executable", return_value=None), \
         pytest.raises(RuntimeError, match="CHROME_BIN"):
        _browser().start()


def test_browser_stop_forgets_the_driver_even_if_quit_fails():
    browser = _browser()
    browser.driver = MagicMock()
    browser.driver.quit.side_effect = OSError("already dead")

    browser.stop()

    assert browser.driver is None
    assert browser.screenshot("x.png") is False


def test_browser_screenshot_reports_failures():
    browser = _browser()
    browser.driver = MagicMock()
    assert browser.screenshot("ok.png") is True

    browser.driver.save_screenshot.side_effect = OSError("disk full")
    assert browser.screenshot("ko.png") is False


def test_configured_chrome_path_wins(tmp_path):
    exe = tmp_path / ("chrome.exe" if sys.platform == "win32" else "chrome")
    exe.write_bytes(b"")
    exe.chmod(0o755)

    assert find_chrome_executable(str(exe)) == str(exe.resolve())


# ---- sound ----
def test_no_sound_when_disabled():
    assert play_alert_sound("alert", enabled=False) is False


@pytest.mark.parametrize("kind", ["alert", "success", "error", "other"])
def test_windows_sound_for_every_kind(monkeypatch, kind):
    winsound = MagicMock()
    monkeypatch.setitem(sys.modules, "winsound", winsound)
    monkeypatch.setattr("services.sound.sys.platform", "win32")
    monkeypatch.setattr("services.sound.time.sleep", lambda s: None)

    assert play_alert_sound(kind, enabled=True) is True
    assert winsound.Beep.called or winsound.MessageBeep.called


@pytest.mark.parametrize(("player", "command"), [("paplay", "paplay"), (None, None)])
def test_linux_sound_uses_a_player_or_the_terminal_bell(monkeypatch, tmp_path, capsys, player, command):
    sound = tmp_path / "beep.oga"
    sound.write_bytes(b"x")
    popen = MagicMock()
    monkeypatch.setenv("SOUND_ALERT_FILE", str(sound))
    monkeypatch.setattr("services.sound.sys.platform", "linux")
    monkeypatch.setattr("services.sound.shutil.which", lambda name: name if name == player else None)
    monkeypatch.setattr("services.sound.subprocess.Popen", popen)
    monkeypatch.setattr("services.sound.time.sleep", lambda s: None)

    assert play_alert_sound("alert", enabled=True) is True

    if command:
        assert popen.call_args[0][0] == [command, str(sound)]
    else:
        popen.assert_not_called()
        assert "\a" in capsys.readouterr().out


# ---- approval queue ----
@pytest.mark.parametrize("approved", [True, False])
def test_approval_returns_the_user_decision(tmp_path, approved):
    queue = ApprovalQueue(tmp_path / "a.json", timeout_seconds=30)
    req_id = queue.create("m", {})
    assert req_id in queue.get_pending()

    queue.decide(req_id, approved, {"azione": "x"})

    decision = queue.wait_decision(req_id)
    assert (decision["decision"], decision["extra"]) == (approved, {"azione": "x"})
    assert queue.get_pending() == {}


def test_approval_cancelled_elsewhere_stops_waiting(tmp_path):
    queue = ApprovalQueue(tmp_path / "a.json", timeout_seconds=30)
    req_id = queue.create("m", {})
    queue.cancel(req_id)

    assert queue.wait_decision(req_id) == {"cancelled": True}


def test_approval_survives_a_corrupted_file(tmp_path):
    path = tmp_path / "a.json"
    path.write_text("{not json", encoding="utf-8")
    queue = ApprovalQueue(path, timeout_seconds=0)

    assert queue.get_pending() == {}
    assert queue.decide("unknown", True) is False


# ---- store ----
def test_removing_a_blocked_day_makes_its_slots_eligible_again(tmp_path):
    store = Store(tmp_path / "s.json")
    entry = store.add_blacklist_entry("m", SLOT, block_day=True)
    store.record_slots("m", ["20990604T1100", "20990605T0900"])

    assert store.remove_blacklist_entry("m", entry["id"])["id"] == entry["id"]

    assert store.seen_slots("m") == {"20990605T0900"}
    assert store.remove_blacklist_entry("m", "unknown") is None


def test_clearing_the_blacklist_persists(tmp_path):
    path = tmp_path / "s.json"
    store = Store(path)
    store.add_blacklist_entry("m", SLOT)

    assert store.clear_blacklist("m") == 1
    assert Store(path).get_blacklist("m") == []
    assert SLOT.key not in Store(path).seen_slots("m")


@pytest.mark.parametrize("content", ["{broken", "[1, 2]"])
def test_store_starts_empty_on_unreadable_state(tmp_path, content):
    path = tmp_path / "s.json"
    path.write_text(content, encoding="utf-8")

    assert Store(path).get_monitors() == []


# ---- Telegram sending ----
def _sending_bot(app_bot):
    bot = TelegramBot.__new__(TelegramBot)
    bot.token = "t"
    bot.chat_ids = ["1"]
    app = MagicMock()
    app.bot = app_bot
    app.__aenter__ = AsyncMock(return_value=app)
    app.__aexit__ = AsyncMock(return_value=False)
    builder = MagicMock()
    builder.build.return_value = app
    bot._create_application_builder = lambda: builder
    return bot


@pytest.mark.parametrize("method", ["send_file", "send_photo"])
def test_telegram_never_receives_the_local_path_as_file_name(tmp_path, method):
    path = tmp_path / "evento.ics"
    path.write_bytes(b"x")
    app_bot = MagicMock()
    app_bot.send_document = AsyncMock()
    app_bot.send_photo = AsyncMock(side_effect=ValueError("not an image"))

    getattr(_sending_bot(app_bot), method)(str(path), caption="c")

    assert app_bot.send_document.call_args.kwargs["filename"] == "evento.ics"


@pytest.mark.parametrize(
    ("errors", "attempts", "sent"),
    [
        ([telegram.error.TimedOut(), None], 2, 1),
        ([telegram.error.TimedOut()] * 3, 3, 0),
        ([ValueError("bad request")], 1, 0),
    ],
)
def test_telegram_retries_only_network_errors(monkeypatch, errors, attempts, sent):
    monkeypatch.setattr("services.telegram_bot.asyncio.sleep", AsyncMock())
    app_bot = MagicMock()
    app_bot.send_message = AsyncMock(
        side_effect=[e if e else MagicMock(message_id=7) for e in errors]
    )

    result = _sending_bot(app_bot).notify_buttons("hi", [[("ok", "cb")]])

    assert app_bot.send_message.await_count == attempts
    assert len(result) == sent


def test_telegram_not_configured_sends_nothing():
    bot = TelegramBot.__new__(TelegramBot)
    bot.token = ""
    bot.chat_ids = []
    bot._create_application_builder = MagicMock()

    bot.notify("x")
    bot.send_file("x.ics")
    bot.send_photo("x.png")
    bot.edit_message("x", [("1", 2)])

    assert bot.notify_buttons("x", []) == []
    bot._create_application_builder.assert_not_called()


# ---- approval outcomes ----
def _approval_flow(tmp_path, decision, extra=None):
    queue = MagicMock()
    queue.create.return_value = "req"
    queue.wait_decision.return_value = {"decision": decision, "extra": extra or {}}
    store = Store(tmp_path / "s.json")
    flow = NewBookingFlow(
        {"id": "n", "type": "new", "criteri": {}}, MagicMock(), queue, MagicMock(), store
    )
    flow.execute = MagicMock()
    flow._chiedi_post_prenotazione = MagicMock()
    flow._invia_messaggio_donazione = MagicMock()
    flow._salva_debug_dump = MagicMock(return_value=None)
    return flow, store


def test_approved_slot_is_booked(tmp_path):
    flow, store = _approval_flow(tmp_path, True)

    assert flow._request_approval(SLOT) == "ok"

    flow.execute.assert_called_once_with(SLOT)
    assert store.get_action("n") == "done_pending_choice"


def test_failed_booking_keeps_the_monitor_searching(tmp_path):
    flow, store = _approval_flow(tmp_path, True)
    flow.execute.side_effect = RuntimeError("portal error")

    flow._request_approval(SLOT)

    assert store.get_action("n") == "idle"
    flow._chiedi_post_prenotazione.assert_not_called()


@pytest.mark.parametrize(("action", "dates"), [("deny", set()), ("deny_day", {"04/06/2099"})])
def test_rejected_slot_is_never_booked_and_is_blacklisted(tmp_path, action, dates):
    flow, store = _approval_flow(tmp_path, False, {"azione": action})

    flow._request_approval(SLOT)

    flow.execute.assert_not_called()
    assert store.get_blacklist_dates("n") == dates
    assert len(store.get_blacklist("n")) == 1
