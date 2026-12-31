"""Regression tests for defects found while reviewing the booking logic."""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.config import Config
from flows.new_booking import NewBookingFlow
from flows.reschedule import RescheduleFlow
from services.appuntamento import AppuntamentoInfo
from services.approval import ApprovalQueue
from services.deadline import (
    calculate_reschedule_deadline,
    check_autobook_eligibility,
    check_reschedule_deadline,
)
from services.matcher import Slot, match_slot
from services.scheduler import Controller
from services.telegram_bot import TelegramBot
from state.store import Store


def _bot():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._wizard = {}
    return bot


def _reschedule_flow(monitor, store=None):
    if store is None:
        store = MagicMock()
        store.get_prenotazione.return_value = {}
    return RescheduleFlow(monitor, MagicMock(), MagicMock(), MagicMock(), store)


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


def test_san_francesco_is_a_holiday_from_2026():
    deadline = calculate_reschedule_deadline(datetime(2027, 10, 7, 10, 0))
    assert deadline == datetime(2027, 10, 1, 10, 0)


def test_deadline_uses_italian_time_on_a_utc_server(monkeypatch):
    class UtcServerClock(datetime):
        @classmethod
        def now(cls, tz=None):
            utc = datetime.fromisoformat("2027-01-11T09:30:00+00:00")
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

    monkeypatch.setattr("services.deadline.datetime", UtcServerClock)

    # The deadline is 11/01 at 10:00 Italian time, when it is already 10:30
    assert check_reschedule_deadline("14/01/2027 10:00")[0] is True


def test_autobook_refuses_slot_whose_cancellation_deadline_has_passed():
    eligible, _, reason = check_autobook_eligibility(
        datetime(2027, 1, 5, 10, 0), min_days=5, now=datetime(2026, 12, 31, 2, 0), min_working_days=3
    )
    assert eligible is False
    assert "30/12/2026" in reason


@pytest.mark.parametrize(("min_working_days", "autobooked"), [(3, False), (2, True), (0, True)])
def test_autobook_respects_monitor_reschedule_min_working_days(min_working_days, autobooked):
    flow = NewBookingFlow(
        {
            "id": "n",
            "type": "new",
            "criteri": {
                "auto_book": True,
                "auto_book_min_days": 5,
                "reschedule_min_working_days": min_working_days,
            },
        },
        MagicMock(), MagicMock(), MagicMock(), MagicMock(),
    )
    flow._esegui_autobook = MagicMock(return_value="auto")
    flow._request_approval = MagicMock(return_value="manual")
    slot = Slot(datetime=datetime(2027, 1, 5, 10, 0))

    with patch("services.deadline.get_now", return_value=datetime(2026, 12, 31, 2, 0)):
        result = flow._gestisci_slot_trovato(slot)

    assert result == ("auto" if autobooked else "manual")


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


def _card(text):
    button, card = MagicMock(), MagicMock()
    card.text = text
    button.find_element.return_value = card
    return button


def test_reschedule_prefers_nre_over_a_shared_keyword():
    other = _card("ECOGRAFIA TIROIDE - NRE: 0300A0000000001")
    wanted = _card("ECOGRAFIA ADDOME - NRE: 0300A0000000002")
    flow = _reschedule_flow(
        {"id": "r", "ricetta": "ECOGRAFIA ADDOME COMPLETO", "nre": "0300A0000000002"}
    )
    flow._find = MagicMock(return_value=[other, wanted])
    flow._is_autenticato = MagicMock(return_value=True)
    flow._click_el = MagicMock(side_effect=RuntimeError("stop after selection"))

    with patch("flows.reschedule.time.sleep"), pytest.raises(RuntimeError, match="stop after"):
        flow.load_page()

    flow._click_el.assert_called_once_with(wanted)


@pytest.mark.parametrize(
    ("card", "confirmed"),
    [
        ("VISITA CARDIOLOGICA 04/06/2099 - 15:00", False),
        ("VISITA CARDIOLOGICA 04/06/2099 - 09:00", True),
        ("VISITA CARDIOLOGICA 04/06/2099 - 9:00", True),
        # The portal glues the time to the following label
        ("Data e ora:04/06/2099 - 15:00Azienda:ASST VISITA CARDIOLOGICA", False),
        ("Data e ora:04/06/2099 - 09:00Azienda:ASST VISITA CARDIOLOGICA", True),
        ("04/06/2099 - 09:00Presentarsi alle 08:45 VISITA CARDIOLOGICA", True),
    ],
)
def test_booking_confirmation_requires_the_same_time(card, confirmed):
    flow = _reschedule_flow({"id": "r", "ricetta": "VISITA CARDIOLOGICA"})
    flow._is_autenticato = MagicMock(return_value=True)
    flow.browser.driver.execute_script.side_effect = (
        lambda script, *args: [card] if "querySelectorAll" in script else None
    )
    flow.browser.driver.page_source = ""
    slot = Slot(datetime=datetime(2099, 6, 4, 9, 0))
    clock = iter(range(0, 1000))

    with patch("flows.base.time.sleep"), patch("flows.base.time.time", lambda: next(clock)):
        assert flow._verifica_riscontro_miei_appuntamenti(slot, timeout_s=10) is confirmed


@pytest.mark.parametrize(("sent", "blacklisted"), [([], False), ([("12345", 1)], False)])
def test_timed_out_proposal_is_never_blacklisted(tmp_path, sent, blacklisted):
    store = Store(tmp_path / "state.json")
    bot = MagicMock()
    bot.notify_buttons.return_value = sent
    queue = ApprovalQueue(tmp_path / "approval.json", timeout_seconds=0)
    flow = NewBookingFlow({"id": "n", "type": "new", "criteri": {}}, MagicMock(), queue, bot, store)

    flow._request_approval(Slot(datetime=datetime(2099, 6, 4, 9, 0)))

    assert bool(store.get_blacklist("n")) is blacklisted


def test_poll_promotion_targets_the_booked_appointment(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("n", "PREN-123", "10/01/2099 09:00")
    store.mark_action("n", "done_pending_choice")
    flow = NewBookingFlow(
        {"id": "n", "type": "new", "ricetta": "VISITA", "criteri": {}},
        MagicMock(), MagicMock(), MagicMock(), store,
    )
    flow._is_autenticato = MagicMock(return_value=True)

    with patch.object(RescheduleFlow, "poll_once"):
        flow.poll_once(manual=True)

    assert store.get_monitors()[0]["codice_appuntamento"] == "PREN-123"


def _later_slot_accepted(flow):
    return match_slot(Slot(datetime=datetime(2099, 2, 15, 9, 0)), flow.criteri)[0]


def test_after_rescheduling_only_earlier_dates_are_accepted(tmp_path):
    store = Store(tmp_path / "state.json")
    monitor = {
        "id": "r",
        "type": "reschedule",
        "ricetta": "VISITA",
        "data_attuale": "20/03/2099 10:00",
        "criteri": {},
    }
    flow = _reschedule_flow(dict(monitor), store)
    assert _later_slot_accepted(flow)
    info = AppuntamentoInfo(data_ora="10/01/2099 - 09:00", prestazione="VISITA")

    flow._invia_riepilogo_dopo_modifica(Slot(datetime=datetime(2099, 1, 10, 9, 0)), info=info)

    assert not _later_slot_accepted(flow)
    # Same result after a restart, when the configuration still has the old date
    assert not _later_slot_accepted(_reschedule_flow(dict(monitor), store))


def test_booked_new_monitor_keeps_its_date_limit_after_restart(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("n", "COD", "10/01/2099 09:00")

    flow = _reschedule_flow({"id": "n", "type": "new", "ricetta": "VISITA", "criteri": {}}, store)

    assert not _later_slot_accepted(flow)


def test_past_booking_does_not_override_the_configured_date(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("r", "OLD", "10/01/2020 09:00")

    flow = _reschedule_flow({"id": "r", "ricetta": "VISITA", "data_attuale": "20/03/2099 10:00"}, store)

    assert flow.criteri["data_attuale"] == "20/03/2099 10:00"


def _run_manual_poll(store, flows):
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl.store = store
    ctrl.sess.is_expired.return_value = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_autenticato.return_value = True
    ctrl._force.is_set.return_value = False
    ctrl._flows = flows
    Controller._run_poll(ctrl, manual=True)
    return ctrl._flows


def test_scheduler_never_turns_a_booked_monitor_back_into_a_new_booking():
    store = MagicMock()
    store.get_monitors.return_value = [{"id": "n", "type": "new", "ricetta": "VISITA"}]
    store.is_disabled.return_value = False
    store.get_prenotazione.return_value = {}
    booked = RescheduleFlow(
        {"id": "n", "type": "new", "ricetta": "VISITA"}, MagicMock(), MagicMock(), MagicMock(), store
    )
    booked.poll_once = MagicMock()

    assert _run_manual_poll(store, [booked]) == [booked]


def test_scheduler_rebuilds_a_promoted_flow_as_reschedule_flow():
    stored = {"id": "n", "type": "reschedule", "ricetta": "VISITA"}
    store = MagicMock()
    store.get_monitors.return_value = [stored]
    store.is_disabled.return_value = False
    store.get_prenotazione.return_value = {}
    promoted = NewBookingFlow(dict(stored, type="new"), MagicMock(), MagicMock(), MagicMock(), store)
    promoted.type = "reschedule"

    with patch.object(RescheduleFlow, "poll_once") as poll:
        flows = _run_manual_poll(store, [promoted])

    assert isinstance(flows[0], RescheduleFlow)
    poll.assert_called_once_with(manual=True)


@pytest.mark.parametrize(
    ("cards", "page_source", "confirmed"),
    [
        # Old appointment with same booking code must not confirm the new slot
        (["VISITA CARDIOLOGICA 20/03/2099 - 10:00 Codice: COD-123"], "cod-123", False),
        (["VISITA CARDIOLOGICA 04/06/2099 - 15:00 Codice: COD-123"], "cod-123", False),
        # Raw page_source match without a matching card must not confirm
        ([], "<div>COD-123</div>", False),
        # Card with matching date, time and booking code confirms
        (["VISITA CARDIOLOGICA 04/06/2099 - 09:00 Codice: COD-123"], "cod-123", True),
    ],
)
def test_booking_confirmation_with_code_still_requires_date_and_time(cards, page_source, confirmed):
    flow = _reschedule_flow({"id": "r", "ricetta": "VISITA CARDIOLOGICA", "codice_appuntamento": "COD-123"})
    flow._is_autenticato = MagicMock(return_value=True)
    flow.browser.driver.execute_script.side_effect = (
        lambda script, *args: cards if "querySelectorAll" in script else None
    )
    flow.browser.driver.page_source = page_source
    slot = Slot(datetime=datetime(2099, 6, 4, 9, 0))
    clock = iter(range(0, 1000))

    with patch("flows.base.time.sleep"), patch("flows.base.time.time", lambda: next(clock)):
        assert flow._verifica_riscontro_miei_appuntamenti(slot, codice="COD-123", timeout_s=10) is confirmed


def test_reschedule_keeps_previous_code_when_new_code_is_empty(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("r", "COD-OLD", "20/03/2099 10:00")
    flow = _reschedule_flow(
        {"id": "r", "type": "reschedule", "ricetta": "VISITA", "codice_appuntamento": "COD-OLD", "data_attuale": "20/03/2099 10:00"},
        store,
    )
    info = AppuntamentoInfo(data_ora="10/01/2099 - 09:00", prestazione="VISITA", codice="")

    flow._invia_riepilogo_dopo_modifica(Slot(datetime=datetime(2099, 1, 10, 9, 0)), info=info)

    assert store.get_prenotazione("r")["codice"] == "COD-OLD"
    assert flow.monitor["codice_appuntamento"] == "COD-OLD"


def test_reschedule_updates_monitor_code_when_portal_returns_new_code(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("r", "COD-OLD", "20/03/2099 10:00")
    flow = _reschedule_flow(
        {"id": "r", "type": "reschedule", "ricetta": "VISITA", "codice_appuntamento": "COD-OLD", "data_attuale": "20/03/2099 10:00"},
        store,
    )
    info = AppuntamentoInfo(data_ora="10/01/2099 - 09:00", prestazione="VISITA", codice="COD-NEW")

    flow._invia_riepilogo_dopo_modifica(Slot(datetime=datetime(2099, 1, 10, 9, 0)), info=info)

    assert store.get_prenotazione("r")["codice"] == "COD-NEW"
    assert flow.monitor["codice_appuntamento"] == "COD-NEW"


def test_matcher_reads_glued_time_in_data_attuale():
    ok, _ = match_slot(
        Slot(datetime=datetime(2099, 6, 4, 15, 0)),
        {"data_attuale": "04/06/2099 - 09:00Azienda:ASST"},
    )
    assert ok is False


def test_deadline_reads_glued_time_in_data_attuale():
    from services.deadline import parse_appuntamento_datetime

    assert parse_appuntamento_datetime("04/06/2099 - 09:00Azienda:ASST") == datetime(2099, 6, 4, 9, 0)
    assert check_reschedule_deadline(
        "14/01/2027 - 10:00Azienda:ASST", now=datetime(2027, 1, 11, 10, 30)
    )[0] is True


def test_same_day_booking_without_time_is_kept_by_reschedule(tmp_path):
    store = Store(tmp_path / "state.json")
    store.record_prenotazione("r", "COD", "15/06/2099")

    with patch("flows.reschedule.get_now", return_value=datetime(2099, 6, 15, 10, 0)):
        flow = _reschedule_flow({"id": "r", "ricetta": "VISITA", "data_attuale": "20/07/2099 10:00"}, store)

    assert flow.criteri["data_attuale"] == "15/06/2099"


def test_data_dal_effettiva_uses_italian_date_on_a_utc_server(monkeypatch):
    from flows.base import Flow

    class UtcServerClock(datetime):
        @classmethod
        def now(cls, tz=None):
            utc = datetime.fromisoformat("2027-01-10T23:30:00+00:00")
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

    monkeypatch.setattr("services.deadline.datetime", UtcServerClock)

    assert Flow._data_dal_effettiva({}) == "11/01/2027"
    assert Flow._data_dal_effettiva({"data_dal": "10/01/2027"}) == "11/01/2027"
