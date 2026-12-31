from unittest.mock import MagicMock, patch
import pytest
from flows.base import Flow
from services.matcher import Slot
from datetime import datetime


class DummyFlow(Flow):
    def load_page(self):
        pass

    def extract_slots(self):
        return []

    def execute(self, slot):
        pass


def test_flow_poll_once_skips_when_done():
    monitor = {"id": "m1", "type": "new", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()
    store.get_action.return_value = "done_pending_choice"

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)

    res = flow.poll_once(manual=False)
    assert res == ""
    # Must not call browser or bot if the appointment is already booked
    bot.notify.assert_not_called()
    bot.notify_buttons.assert_not_called()

    # In case of manual poll, notify status to the user with decision buttons
    res_man = flow.poll_once(manual=True)
    assert res_man == ""
    assert bot.notify_buttons.called or bot.notify.called
    msg = bot.notify_buttons.call_args[0][0] if bot.notify_buttons.called else bot.notify.call_args[0][0]
    assert "risulta già prenotata" in msg


def test_reschedule_flow_poll_once_rearms_when_done():
    monitor = {"id": "reschedule-visita-1", "type": "reschedule", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()
    # Simulate reschedule monitor that is in 'done' state
    store.get_action.return_value = "done"

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow.type = "reschedule"
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    flow.extract_slots = MagicMock(return_value=[])

    res = flow.poll_once(manual=False)
    # Must have reset state to 'idle' and continued with load_page
    store.mark_action.assert_called_with("reschedule-visita-1", "idle", "riarmo monitor reschedule")
    flow.load_page.assert_called_once()
    flow.extract_slots.assert_called_once()


def test_flow_request_approval_and_post_booking_prompt():
    monitor = {"id": "m1", "type": "new", "ricetta": "VISITA CARDIOLOGICA", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 10, 25, 9, 30))

    queue.create.return_value = "req1"
    queue.wait_decision.return_value = {"cancelled": False, "decision": True, "extra": {"azione": "approve"}}
    bot.notify_buttons.return_value = [("chat1", 123)]

    flow.execute = MagicMock()

    res = flow._request_approval(slot)

    assert res == "ok"
    flow.execute.assert_called_once_with(slot)
    # Action state is marked done_pending_choice
    store.mark_action.assert_called_once_with("m1", "done_pending_choice", str(slot))
    # Booking completion is notified
    assert any("prenotato" in str(c) for c in bot.notify.call_args_list)
    # Message with stop/continue buttons is sent
    assert bot.notify_buttons.call_count == 2  # first approval prompt, then post-booking choice
    second_call_buttons = bot.notify_buttons.call_args_list[1][0][1]
    assert any("postbook:stop:m1" in btn[1] for btn in second_call_buttons[0])
    assert any("postbook:continue:m1" in btn[1] for btn in second_call_buttons[0])


def test_flow_request_approval_formats_fascia_in_notification():
    monitor = {
        "id": "m1",
        "type": "new",
        "ricetta": "VISITA CARDIOLOGICA",
        "criteri": {"data_dal": "01/11/2026", "data_a": "30/11/2026", "fascia": "mattina"},
        "nre": "0300A1",
    }
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 11, 15, 10, 30))

    queue.create.return_value = "req_fascia"
    queue.wait_decision.return_value = {"cancelled": False, "decision": False, "extra": {"azione": "deny"}}
    bot.notify_buttons.return_value = [("chat1", 123)]

    flow._request_approval(slot)

    # First notify_buttons call sends the approval prompt
    first_call_args = bot.notify_buttons.call_args_list[0][0]
    prompt_text = first_call_args[0]
    assert "⏰ Fascia: Solo Mattina (07:00 - 13:00)" in prompt_text
    assert "📅 Range richiesto: 01/11/2026 → 30/11/2026" in prompt_text


def test_flow_rejection_adds_to_blacklist():
    monitor = {"id": "m1", "type": "new", "ricetta": "VISITA CARDIOLOGICA", "criteri": {}, "nre": "0300A1"}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 10, 25, 9, 30))

    queue.create.return_value = "req_deny"
    # User rejection
    queue.wait_decision.return_value = {"cancelled": False, "decision": False, "extra": {"azione": "deny"}}
    bot.notify_buttons.return_value = [("chat1", 123)]

    res = flow._request_approval(slot)
    assert "non confermata" in res
    store.add_blacklist_entry.assert_called_once_with("m1", slot, nre="0300A1", data_ricetta="")


def test_flow_rejection_deny_day_adds_entire_day_to_blacklist():
    monitor = {"id": "m1", "type": "new", "ricetta": "VISITA CARDIOLOGICA", "criteri": {}, "nre": "0300A1"}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 10, 25, 9, 30))

    queue.create.return_value = "req_deny_day"
    # User rejection of entire day
    queue.wait_decision.return_value = {"cancelled": False, "decision": False, "extra": {"azione": "deny_day"}}
    bot.notify_buttons.return_value = [("chat1", 123)]

    res = flow._request_approval(slot)
    assert "non confermata" in res
    store.add_blacklist_entry.assert_called_once_with("m1", slot, nre="0300A1", data_ricetta="", block_day=True)


def test_flow_poll_once_ignores_blacklisted_entire_days():
    monitor = {"id": "m1", "type": "new", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    # slot1 is on 25/10/2026 at 09:30
    slot1 = Slot(datetime=datetime(2026, 10, 25, 9, 30))
    # slot1b is on same day 25/10/2026 at 15:00
    slot1b = Slot(datetime=datetime(2026, 10, 25, 15, 0))
    # slot2 is on next day 26/10/2026 at 11:00
    slot2 = Slot(datetime=datetime(2026, 10, 26, 11, 0))

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)
    flow.extract_slots = MagicMock(return_value=[slot1, slot1b, slot2])

    store.get_action.return_value = "idle"
    store.seen_slots.return_value = set()
    store.get_blacklist_keys.return_value = set()
    # 25/10/2026 is an entire day in blacklist!
    store.get_blacklist_dates.return_value = {"25/10/2026"}

    queue.create.return_value = "req_next_day"
    queue.wait_decision.return_value = {"cancelled": True, "reason": "timeout"}
    bot.notify_buttons.return_value = [("chat1", 123)]

    flow.poll_once()

    # Must skip slot1 and slot1b, and propose slot2!
    queue.create.assert_called_once()
    payload = queue.create.call_args[0][1]
    assert payload["slot"]["datetime"] == slot2.datetime


def test_flow_poll_once_ignores_blacklisted_slots():
    monitor = {"id": "m1", "type": "new", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    slot1 = Slot(datetime=datetime(2026, 10, 25, 9, 30))
    slot2 = Slot(datetime=datetime(2026, 10, 26, 11, 0))

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)
    flow.extract_slots = MagicMock(return_value=[slot1, slot2])

    store.get_action.return_value = "idle"
    store.seen_slots.return_value = set()
    # slot1 is in blacklist!
    store.get_blacklist_keys.return_value = {slot1.key}

    queue.create.return_value = "req2"
    queue.wait_decision.return_value = {"cancelled": False, "decision": True, "extra": {"azione": "approve"}}
    flow.execute = MagicMock()

    flow.poll_once(manual=False)

    # Only slot2 must be proposed, not slot1!
    queue.create.assert_called_once()
    payload = queue.create.call_args[0][1]
    assert payload["slot"]["datetime"] == slot2.datetime


def test_flow_request_approval_execution_failure_resets_to_idle():
    monitor = {"id": "m1", "type": "new", "ricetta": "TC MASSICCIO FACCIALE", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 10, 25, 9, 30))

    queue.create.return_value = "req_err"
    queue.wait_decision.return_value = {"cancelled": False, "decision": True, "extra": {"azione": "approve"}}
    bot.notify_buttons.return_value = [("chat1", 123)]

    # execute fails because availability is no longer present
    flow.execute = MagicMock(side_effect=RuntimeError("La disponibilità selezionata non è più disponibile"))

    res = flow._request_approval(slot)

    assert res == "errore"
    flow.execute.assert_called_once_with(slot)
    # Action must be reset to idle (and NOT done_pending_choice)
    store.mark_action.assert_called_once()
    args = store.mark_action.call_args[0]
    assert args[0] == "m1"
    assert args[1] == "idle"
    assert "fallita prenotazione" in args[2]

    # Error notification sent to user
    assert any("Prenotazione non riuscita" in str(c) for c in bot.notify.call_args_list)
    # No continue monitoring prompt (second notify_buttons)
    assert bot.notify_buttons.call_count == 1


def test_attendi_conferma_prenotazione_success():
    flow = DummyFlow({"id": "m1"}, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    flow._is_autenticato = MagicMock(return_value=True)

    # Simulate success HTML with booking code
    mock_driver = MagicMock()
    mock_driver.page_source = (
        '<div class="success-feedback-title">Prenotazione effettuata con successo!</div>'
        '<div class="appuntamento-field-title"><span>Codice prenotazione</span></div>'
        '<div class="appuntamento-field-value"><span>260076159770</span></div>'
    )
    # 1st call for err_msg (no error), 2nd call for has_success_el (True)
    mock_driver.execute_script.side_effect = ["", True]
    flow.browser.driver = mock_driver

    ok, cod, err = flow._attendi_conferma_prenotazione(timeout_s=2)
    assert ok is True
    assert cod == "260076159770"
    assert err == ""


def test_attendi_conferma_prenotazione_portal_error():
    flow = DummyFlow({"id": "m1"}, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    flow._is_autenticato = MagicMock(return_value=True)

    mock_driver = MagicMock()
    mock_driver.page_source = "<html><body>Errore</body></html>"
    # JS finds an error modal with message
    mock_driver.execute_script.return_value = "Attenzione: la disponibilità non è più disponibile"
    flow.browser.driver = mock_driver

    ok, cod, err = flow._attendi_conferma_prenotazione(timeout_s=2)
    assert ok is False
    assert cod == ""
    assert "non è più disponibile" in err


def test_verifica_riscontro_miei_appuntamenti_success():
    monitor = {"id": "m1", "ricetta": "TC MASSICCIO FACCIALE SENZA CONTRASTO"}
    flow = DummyFlow(monitor, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    flow._is_autenticato = MagicMock(return_value=True)
    slot = Slot(datetime=datetime(2027, 6, 4, 14, 20))

    mock_driver = MagicMock()
    mock_driver.page_source = "<html>TC MASSICCIO FACCIALE 04/06/2027</html>"
    # Cards JS returns a list of card texts
    mock_driver.execute_script.side_effect = [
        True,  # opened Gestisci
        None,  # switch tab
        None,  # dismiss modal
        ["TC MASSICCIO FACCIALE SENZA CONTRASTO Data e ora 04/06/2027 - 14:20 Codice 260076159770"],
    ]
    flow.browser.driver = mock_driver

    res = flow._verifica_riscontro_miei_appuntamenti(slot, codice="260076159770", timeout_s=2)
    assert res is True


def test_verifica_riscontro_miei_appuntamenti_not_found():
    monitor = {"id": "m1", "ricetta": "TC MASSICCIO FACCIALE"}
    flow = DummyFlow(monitor, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    flow._is_autenticato = MagicMock(return_value=True)
    slot = Slot(datetime=datetime(2027, 6, 4, 14, 20))

    mock_driver = MagicMock()
    mock_driver.page_source = "<html>Nessun appuntamento trovato</html>"
    mock_driver.execute_script.return_value = []
    flow.browser.driver = mock_driver

    res = flow._verifica_riscontro_miei_appuntamenti(slot, codice="999999", timeout_s=2)
    assert res is False


def test_new_booking_flow_execute_aborts_when_both_confirmation_and_fallback_fail():
    from flows.new_booking import NewBookingFlow
    flow = NewBookingFlow({"id": "m1", "ricetta": "TC MASSICCIO"}, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    slot = Slot(datetime=datetime(2026, 11, 20, 10, 0))

    btn_mock = MagicMock()
    container_mock = MagicMock()
    container_mock.text = "20/11/2026 10:00"
    btn_mock.find_element.return_value = container_mock

    chk_mock = MagicMock()
    chk_mock.is_selected.return_value = True

    conf_mock = MagicMock()
    conf_mock.get_attribute.return_value = None  # abilitato

    def _mock_find(sel, mult=False):
        if mult:
            return [btn_mock]
        if "checkbox" in str(sel):
            return chk_mock
        return conf_mock

    flow._find = MagicMock(side_effect=_mock_find)
    flow._click_el = MagicMock()
    flow.browser.driver.page_source = "<html>Modal</html>"

    flow._attendi_conferma_prenotazione = MagicMock(return_value=(False, "", "Disponibilità non più valida"))
    flow._verifica_riscontro_miei_appuntamenti = MagicMock(return_value=False)

    with pytest.raises(RuntimeError) as exc_info:
        flow.execute(slot)

    assert "Disponibilità non più valida" in str(exc_info.value)
    flow.store.record_prenotazione.assert_not_called()
    flow._verifica_riscontro_miei_appuntamenti.assert_called_once()


def test_new_booking_flow_execute_succeeds_with_advisory_when_riscontro_delayed():
    from flows.new_booking import NewBookingFlow
    bot_mock = MagicMock()
    store_mock = MagicMock()
    flow = NewBookingFlow({"id": "m1", "ricetta": "TC MASSICCIO"}, MagicMock(), MagicMock(), bot_mock, store_mock)
    slot = Slot(datetime=datetime(2026, 11, 20, 10, 0))

    btn_mock = MagicMock()
    container_mock = MagicMock()
    container_mock.text = "20/11/2026 10:00"
    btn_mock.find_element.return_value = container_mock

    chk_mock = MagicMock()
    chk_mock.is_selected.return_value = True

    conf_mock = MagicMock()
    conf_mock.get_attribute.return_value = None  # abilitato

    def _mock_find(sel, mult=False):
        if mult:
            return [btn_mock]
        if "checkbox" in str(sel):
            return chk_mock
        return conf_mock

    flow._find = MagicMock(side_effect=_mock_find)
    flow._click_el = MagicMock()
    flow.browser.driver.page_source = "<html>Modal</html>"
    flow._invia_riepilogo = MagicMock()

    # Portal confirmed successfully, but 'I miei appuntamenti' took longer to replicate
    flow._attendi_conferma_prenotazione = MagicMock(return_value=(True, "COD123", ""))
    flow._verifica_riscontro_miei_appuntamenti = MagicMock(return_value=False)

    # Must NOT raise RuntimeError, but proceed to persist and notify advisory
    flow.execute(slot)

    store_mock.record_prenotazione.assert_called_once()
    assert any("potrebbe richiedere qualche minuto" in str(c) for c in bot_mock.notify.call_args_list)


def test_reschedule_flow_execute_aborts_when_both_confirmation_and_fallback_fail():
    from flows.reschedule import RescheduleFlow
    flow = RescheduleFlow({"id": "res-1", "ricetta": "TC MASSICCIO"}, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    slot = Slot(datetime=datetime(2026, 11, 20, 10, 0))

    chk_mock = MagicMock()
    chk_mock.is_selected.return_value = True

    conf_mock = MagicMock()
    conf_mock.get_attribute.return_value = None  # abilitato

    flow._trova_bottone_slot = MagicMock(return_value=MagicMock())
    flow._click_el = MagicMock()
    flow._find = MagicMock(side_effect=lambda sel, mult=False: chk_mock if "checkbox" in str(sel) else conf_mock)
    flow.browser.driver.page_source = "<html>Modal</html>"

    flow._attendi_conferma_prenotazione = MagicMock(return_value=(False, "", "Errore portale"))
    flow._verifica_riscontro_miei_appuntamenti = MagicMock(return_value=False)

    with pytest.raises(RuntimeError) as exc_info:
        flow.execute(slot)

    assert "Riprogrammazione non riuscita dal portale" in str(exc_info.value)
    flow.store.record_prenotazione.assert_not_called()
    flow._verifica_riscontro_miei_appuntamenti.assert_called_once()


def test_reschedule_flow_execute_succeeds_with_advisory_when_riscontro_delayed():
    from flows.reschedule import RescheduleFlow
    bot_mock = MagicMock()
    store_mock = MagicMock()
    flow = RescheduleFlow({"id": "res-1", "ricetta": "TC MASSICCIO"}, MagicMock(), MagicMock(), bot_mock, store_mock)
    slot = Slot(datetime=datetime(2026, 11, 20, 10, 0))

    chk_mock = MagicMock()
    chk_mock.is_selected.return_value = True

    conf_mock = MagicMock()
    conf_mock.get_attribute.return_value = None  # abilitato

    flow._trova_bottone_slot = MagicMock(return_value=MagicMock())
    flow._click_el = MagicMock()
    flow._find = MagicMock(side_effect=lambda sel, mult=False: chk_mock if "checkbox" in str(sel) else conf_mock)
    flow.browser.driver.page_source = "<html>Modal</html>"
    flow._invia_riepilogo_dopo_modifica = MagicMock()

    # Portal confirmed successfully, but 'I miei appuntamenti' took longer to replicate
    flow._attendi_conferma_prenotazione = MagicMock(return_value=(True, "COD123", ""))
    flow._verifica_riscontro_miei_appuntamenti = MagicMock(return_value=False)

    # Must NOT raise RuntimeError, but proceed to persist and notify advisory
    flow.execute(slot)

    flow._invia_riepilogo_dopo_modifica.assert_called_once()
    assert any("potrebbe richiedere qualche minuto" in str(c) for c in bot_mock.notify.call_args_list)


def test_flow_data_dal_effettiva_supports_iso_and_date_objects():
    from flows.base import Flow
    import datetime as _dt
    oggi = _dt.date.today()

    # Formato italiano futuro
    futuro = (oggi + _dt.timedelta(days=30)).strftime("%d/%m/%Y")
    assert Flow._data_dal_effettiva({"data_dal": futuro}) == futuro

    # Formato ISO futuro
    futuro_iso = (oggi + _dt.timedelta(days=30)).strftime("%Y-%m-%d")
    assert Flow._data_dal_effettiva({"data_dal": futuro_iso}) == futuro

    # Oggetto date futuro
    futuro_date = oggi + _dt.timedelta(days=30)
    assert Flow._data_dal_effettiva({"data_dal": futuro_date}) == futuro

    # Data passata -> fallback a oggi
    passato = (oggi - _dt.timedelta(days=10)).strftime("%d/%m/%Y")
    assert Flow._data_dal_effettiva({"data_dal": passato}) == oggi.strftime("%d/%m/%Y")

    # Stringa vuota o None -> fallback a oggi
    assert Flow._data_dal_effettiva({}) == oggi.strftime("%d/%m/%Y")


def test_flow_request_approval_timeout_edits_message_without_blacklisting():
    monitor = {"id": "m1", "type": "new", "ricetta": "VISITA CARDIOLOGICA", "criteri": {}}
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 10, 25, 9, 30))

    queue.create.return_value = "req_timeout"
    # Timeout decision
    queue.wait_decision.return_value = {"cancelled": True, "reason": "timeout"}
    inviati_mock = [("chat1", 123)]
    bot.notify_buttons.return_value = inviati_mock

    res = flow._request_approval(slot)
    assert "non confermata" in res
    # Must edit the message on Telegram indicating expiration
    bot.edit_message.assert_called_once()
    msg_edited = bot.edit_message.call_args[0][0]
    assert "Proposta scaduta" in msg_edited
    # Must NOT add slot to blacklist because timeout simply expired
    store.add_blacklist_entry.assert_not_called()


def test_flow_notifica_poll_vuoto_formatting():
    bot = MagicMock()
    slot = Slot(datetime=datetime(2026, 11, 20, 10, 0))

    # Case 1: both from and to present
    flow1 = DummyFlow({"id": "m1", "criteri": {"data_dal": "01/10/2026", "data_a": "31/10/2026"}}, MagicMock(), MagicMock(), bot, MagicMock())
    flow1._notifica_poll_vuoto([slot])
    assert "da 01/10/2026 a 31/10/2026" in bot.notify.call_args[0][0]

    # Case 2: only data_dal
    bot.notify.reset_mock()
    flow2 = DummyFlow({"id": "m2", "criteri": {"data_dal": "01/10/2026"}}, MagicMock(), MagicMock(), bot, MagicMock())
    flow2._notifica_poll_vuoto([slot])
    assert "a partire da 01/10/2026" in bot.notify.call_args[0][0]

    # Case 3: only data_a
    bot.notify.reset_mock()
    flow3 = DummyFlow({"id": "m3", "criteri": {"data_a": "31/10/2026"}}, MagicMock(), MagicMock(), bot, MagicMock())
    flow3._notifica_poll_vuoto([slot])
    assert "fino a 31/10/2026" in bot.notify.call_args[0][0]

    # Case 4: no date criteria
    bot.notify.reset_mock()
    flow4 = DummyFlow({"id": "m4", "criteri": {}}, MagicMock(), MagicMock(), bot, MagicMock())
    flow4._notifica_poll_vuoto([slot])
    assert "nel range richiesto" in bot.notify.call_args[0][0]


def test_reschedule_flow_card_selection_safe_and_keyword_matching():
    from flows.reschedule import RescheduleFlow

    # Mock 2 card appuntamento: Card 1 = Cardiologia, Card 2 = Urologia
    b1 = MagicMock()
    c1 = MagicMock()
    c1.text = "VISITA CARDIOLOGICA - Data 10/11/2026 - Codice COD-CARDIO-1"
    b1.find_element.return_value = c1

    b2 = MagicMock()
    c2 = MagicMock()
    c2.text = "VISITA UROLOGICA (PRIMA VISITA) - Data 20/11/2026 - NRE: 0300A1234567890"
    b2.find_element.return_value = c2

    flow = RescheduleFlow(
        {"id": "res-uro", "ricetta": "VISITA UROLOGICA (PRIMA VISITA)", "nre": "0300A-1234567890"},
        MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )
    flow._find = MagicMock(return_value=[b1, b2])
    flow._is_autenticato = MagicMock(return_value=True)
    flow._click_el = MagicMock()
    flow._gestisci_completa_dati = MagicMock()
    flow._compila_dove_quando_e_cerca = MagicMock()

    # Navigate and select
    with patch("selenium.webdriver.support.ui.WebDriverWait.until", return_value=MagicMock()):
        flow.load_page()

    # MUST have selected b2 (Urology), NOT b1
    flow._click_el.assert_any_call(b2)
    assert not any(call[0][0] == b1 for call in flow._click_el.call_args_list)


def test_reschedule_flow_card_selection_aborts_when_no_match():
    from flows.reschedule import RescheduleFlow

    b1 = MagicMock()
    c1 = MagicMock()
    c1.text = "VISITA CARDIOLOGICA"
    b1.find_element.return_value = c1

    b2 = MagicMock()
    c2 = MagicMock()
    c2.text = "VISITA DERMATOLOGICA"
    b2.find_element.return_value = c2

    # Monitor searches for OCULISTICA
    flow = RescheduleFlow(
        {"id": "res-ocu", "ricetta": "VISITA OCULISTICA"},
        MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )
    flow._find = MagicMock(return_value=[b1, b2])
    flow._is_autenticato = MagicMock(return_value=True)
    flow._click_el = MagicMock()

    with pytest.raises(RuntimeError) as exc_info:
        flow.load_page()

    assert "Nessuna card appuntamento corrisponde ai criteri" in str(exc_info.value)
    flow._click_el.assert_not_called()


def test_new_booking_flow_apri_ricetta_normalizes_nre():
    from flows.new_booking import NewBookingFlow

    driver_mock = MagicMock()
    driver_mock.current_url = "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata"
    driver_mock.window_handles = ["w1"]
    driver_mock.current_window_handle = "w1"
    driver_mock.execute_script.return_value = True

    flow = NewBookingFlow(
        {"id": "new-1", "ricetta": "VISITA DERMATOLOGICA", "nre": "0300A-1112223334"},
        MagicMock(driver=driver_mock), MagicMock(), MagicMock(), MagicMock()
    )
    flow._vai_a_lista_ricette = MagicMock(return_value=True)
    flow._applica_filtro_specialistiche = MagicMock()

    res = flow._apri_ricetta_e_prenota()
    assert res is True
    flow._vai_a_lista_ricette.assert_called_once()

    # Verify that the first execute_script passed mode='nre' and clean NRE (without hyphen)
    args = driver_mock.execute_script.call_args_list[0][0]
    script_str, mode_arg, nre_arg = args[0], args[1], args[2]
    assert "clean" in script_str
    assert mode_arg == "nre"
    assert nre_arg == "0300a1112223334"


def test_new_booking_flow_attiva_prenotazione_handles_direct_modal():
    from flows.new_booking import NewBookingFlow

    flow = NewBookingFlow(
        {"id": "new-1", "ricetta": "VISITA ORTOPEDICA"},
        MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )
    flow._click_by = MagicMock(return_value=False)
    flow._gestisci_modale_completa = MagicMock()
    flow._chiudi_modale_info = MagicMock()

    flow._attiva_prenotazione()
    flow._gestisci_modale_completa.assert_called_once_with(no=True)
    flow._chiudi_modale_info.assert_called_once()


def test_new_booking_flow_set_ng_does_not_chain_trigger_handler():
    from flows.new_booking import NewBookingFlow

    driver_mock = MagicMock()
    driver_mock.execute_script.return_value = "01/12/2026"
    flow = NewBookingFlow(
        {"id": "new-1", "ricetta": "VISITA ORTOPEDICA"},
        MagicMock(driver=driver_mock), MagicMock(), MagicMock(), MagicMock()
    )

    res = flow._set_ng("quando", "01/12/2026")
    assert res == "01/12/2026"
    js_script = driver_mock.execute_script.call_args[0][0]
    assert ".triggerHandler('input').triggerHandler('change')" not in js_script
    assert driver_mock.execute_script.call_args[0][1] == "quando"
    assert driver_mock.execute_script.call_args[0][2] == "01/12/2026"


def test_reschedule_flow_poll_once_unblocks_done_or_pending_choice():
    from flows.reschedule import RescheduleFlow
    store = MagicMock()
    # Simulate reschedule monitor with action_state 'done' (previously blocked)
    store.get_action.return_value = "done"
    store.get_prenotazione.return_value = {"data_ora": "25/10/2027 10:00"}

    flow = RescheduleFlow(
        {"id": "res-1", "ricetta": "VISITA UROLOGICA", "type": "reschedule"},
        MagicMock(), MagicMock(), MagicMock(), store
    )
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    flow._cambia_provincia_e_ricerca = MagicMock(return_value={"stato": "risultati", "provincia": ""})
    flow.check_availability = MagicMock(return_value=[])
    flow.extract_slots = MagicMock(return_value=[])

    # Run poll_once both automatic and manual
    with patch("services.deadline.get_now", return_value=datetime(2026, 11, 1, 10, 0)):
        flow.poll_once(manual=False)

    # Verify it was reset to idle to allow continued monitoring
    store.mark_action.assert_called_with("res-1", "idle", "riarmo monitor reschedule")
    flow.load_page.assert_called_once()


def test_new_booking_flow_poll_once_manual_auto_promotes_done_pending_choice():
    from flows.new_booking import NewBookingFlow
    store = MagicMock()
    store.get_action.return_value = "done_pending_choice"
    store.get_prenotazione.return_value = {"data_ora": "25/10/2027 10:00"}
    bot = MagicMock()

    flow = NewBookingFlow(
        {"id": "new-1", "ricetta": "VISITA DERMATOLOGICA", "type": "new", "criteri": {}},
        MagicMock(), MagicMock(), bot, store
    )
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    flow._cambia_provincia_e_ricerca = MagicMock(return_value={"stato": "risultati", "provincia": ""})
    flow.check_availability = MagicMock(return_value=[])
    flow.extract_slots = MagicMock(return_value=[])

    # A manual poll on monitor waiting choice must automatically promote to reschedule
    with patch("services.deadline.get_now", return_value=datetime(2026, 11, 1, 10, 0)), \
         patch("flows.reschedule.RescheduleFlow.poll_once", return_value="ok") as reschedule_poll:
        flow.poll_once(manual=True)

    # The search must run with the reschedule flow, never with the new booking one
    reschedule_poll.assert_called_once_with(manual=True)
    flow.load_page.assert_not_called()
    assert store.add_monitor.call_args[0][0]["type"] == "reschedule"

    assert flow.type == "reschedule"
    assert flow.monitor["type"] == "reschedule"
    assert flow.criteri["data_attuale"] == "25/10/2027 10:00"
    store.mark_action.assert_called_with("new-1", "idle", "promosso a reschedule da /poll manuale")
    bot.notify.assert_called()
    assert any("anticipare" in call[0][0] for call in bot.notify.call_args_list)


def test_flow_search_strategy_first_match_stops_at_first_province(tmp_path):
    monitor = {
        "id": "mon-multi-1",
        "type": "new",
        "criteri": {
            "province": ["MILANO CITTA'", "MILANO PROVINCIA", "MONZA E DELLA BRIANZA"],
            "search_strategy": "first_match",
        }
    }
    browser = MagicMock()
    queue = MagicMock()
    queue.create.return_value = "req-1"
    queue.wait_decision.return_value = {"cancelled": True, "decision": False}
    bot = MagicMock()
    store = MagicMock()
    store.get_action.return_value = "idle"
    store.seen_slots.return_value = set()
    store.get_blacklist_keys.return_value = set()

    slot_p1 = Slot(datetime=datetime(2026, 11, 3, 9, 50), extra={"provincia": "MILANO CITTA'"})

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    flow._cambia_provincia_e_ricerca = MagicMock()
    # First province already has a valid slot
    flow.extract_slots_current_province = MagicMock(return_value=[slot_p1])

    res = flow.poll_once(manual=False)

    flow.load_page.assert_called_once()
    # first_match must not switch province if the first already has a valid slot
    flow._cambia_provincia_e_ricerca.assert_not_called()
    queue.create.assert_called_once()
    assert queue.create.call_args[0][1]["slot"]["datetime"] == slot_p1.datetime


def test_flow_search_strategy_first_match_advances_when_no_match():
    monitor = {
        "id": "mon-multi-2",
        "type": "new",
        "criteri": {
            "province": ["MILANO CITTA'", "MILANO PROVINCIA", "MONZA E DELLA BRIANZA"],
            "search_strategy": "first_match",
        }
    }
    browser = MagicMock()
    queue = MagicMock()
    queue.create.return_value = "req-2"
    queue.wait_decision.return_value = {"cancelled": True, "decision": False}
    bot = MagicMock()
    store = MagicMock()
    store.get_action.return_value = "idle"
    store.seen_slots.return_value = set()
    store.get_blacklist_keys.return_value = set()

    slot_p2 = Slot(datetime=datetime(2026, 11, 4, 10, 0), extra={"provincia": "MILANO PROVINCIA"})

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    flow._cambia_provincia_e_ricerca = MagicMock(return_value={"stato": "risultati", "provincia": "MILANO PROVINCIA"})
    # First province has no slot; second does
    flow.extract_slots_current_province = MagicMock(side_effect=[[], [slot_p2]])

    flow.poll_once(manual=False)

    # Switched province to MILANO PROVINCIA but NOT to MONZA
    flow._cambia_provincia_e_ricerca.assert_called_once_with("MILANO PROVINCIA")
    queue.create.assert_called_once()
    assert queue.create.call_args[0][1]["slot"]["datetime"] == slot_p2.datetime


def test_flow_search_strategy_best_match_scans_all_provinces():
    monitor = {
        "id": "mon-multi-3",
        "type": "new",
        "criteri": {
            "province": ["MILANO CITTA'", "MILANO PROVINCIA"],
            "search_strategy": "best_match",
        }
    }
    browser = MagicMock()
    queue = MagicMock()
    queue.create.return_value = "req-3"
    queue.wait_decision.return_value = {"cancelled": True, "decision": False}
    bot = MagicMock()
    store = MagicMock()
    store.get_action.return_value = "idle"
    store.seen_slots.return_value = set()
    store.get_blacklist_keys.return_value = set()

    slot_late = Slot(datetime=datetime(2026, 11, 10, 9, 0), extra={"provincia": "MILANO CITTA'"})
    slot_early = Slot(datetime=datetime(2026, 11, 2, 9, 0), extra={"provincia": "MILANO PROVINCIA"})

    flow = DummyFlow(monitor, browser, queue, bot, store)
    flow._is_autenticato = MagicMock(return_value=True)
    flow.load_page = MagicMock()
    # In best_match use extract_slots() aggregating all
    flow.extract_slots = MagicMock(return_value=[slot_late, slot_early])

    flow.poll_once(manual=False)

    flow.extract_slots.assert_called_once()
    # Must have picked the nearest date (02/11/2026 instead of 10/11/2026)
    assert queue.create.call_args[0][1]["slot"]["datetime"] == slot_early.datetime


def test_flow_salva_debug_dump_sends_photo_on_error(tmp_path):
    png_file = tmp_path / "error.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    monitor = {"id": "m-dump", "criteri": {}}
    bot = MagicMock()
    flow = DummyFlow(monitor, MagicMock(), MagicMock(), bot, MagicMock())

    with patch("core.debug.salva_debug_dump") as mock_dump:
        mock_dump.return_value = {
            "ref": "20261015_m-dump_errore_prenotazione",
            "png_path": png_file,
            "message": "Screenshot salvato",
        }
        res = flow._salva_debug_dump("errore_prenotazione", invia_telegram=True)
        assert res is not None
        bot.send_photo.assert_called_once()
        assert str(png_file) in bot.send_photo.call_args[0][0]
        assert "Screenshot di debug" in bot.send_photo.call_args[1]["caption"]


def test_flow_request_approval_execution_error_sends_screenshot(tmp_path):
    png_file = tmp_path / "exec_err.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    monitor = {"id": "m-fail", "ricetta": "VISITA UROLOGICA", "criteri": {}}
    queue = MagicMock()
    queue.create.return_value = "req-fail"
    queue.wait_decision.return_value = {"cancelled": False, "decision": True, "extra": {"azione": "approve"}}
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, MagicMock(), queue, bot, store)
    flow.execute = MagicMock(side_effect=RuntimeError("Slot non trovato sulla provincia della UI"))

    slot = Slot(datetime=datetime(2026, 11, 3, 9, 50), extra={"provincia": "MILANO CITTA'"})

    with patch.object(flow, "_salva_debug_dump") as mock_salva:
        mock_salva.return_value = {
            "ref": "dump-fail-ref",
            "png_path": png_file,
            "message": "📸 Screenshot salvato: dump-fail-ref.png",
        }
        res = flow._request_approval(slot)
        assert res == "errore"
        mock_salva.assert_called_once_with("errore_prenotazione", invia_telegram=True)
        bot.notify.assert_called()
        assert any("Prenotazione non riuscita" in call[0][0] for call in bot.notify.call_args_list)


def test_flow_request_approval_displays_old_appointment_and_anticipo():
    monitor = {
        "id": "reschedule-visita",
        "type": "reschedule",
        "data_attuale": "20/12/2026 14:00",
        "criteri": {},
    }
    browser = MagicMock()
    queue = MagicMock()
    bot = MagicMock()
    store = MagicMock()

    flow = DummyFlow(monitor, browser, queue, bot, store)
    slot = Slot(datetime=datetime(2026, 11, 15, 9, 30))

    queue.create.return_value = "req-resched"
    queue.wait_decision.return_value = {"cancelled": False, "decision": True, "extra": {"azione": "approve"}}
    bot.notify_buttons.return_value = [("chat1", 123)]
    flow.execute = MagicMock()

    res = flow._request_approval(slot)
    assert res == "ok"

    # Check proposal message
    proposal_msg = bot.notify_buttons.call_args_list[0][0][0]
    assert "Nuova data proposta: 15/11/2026 ore 09:30" in proposal_msg
    assert "📌 Appuntamento attuale da sostituire: 20/12/2026 14:00" in proposal_msg
    assert "35 giorni di anticipo" in proposal_msg

    # Check booking confirmation message
    booking_msg = bot.notify.call_args_list[0][0][0]
    assert "in sostituzione di quello del 20/12/2026 14:00" in booking_msg


def test_new_flow_ignores_stale_data_attuale_in_proposal():
    monitor = {
        "id": "new-visita",
        "type": "new",
        "data_attuale": "31/12/2026",
        "criteri": {"data_dal": "10/12/2026", "data_a": "31/12/2026", "data_attuale": "31/12/2026"},
    }
    flow = DummyFlow(monitor, MagicMock(), MagicMock(), MagicMock(), MagicMock())
    slot = Slot(datetime=datetime(2026, 12, 15, 9, 30))

    flow.queue.create.return_value = "req-new"
    flow.queue.wait_decision.return_value = {"cancelled": True, "reason": "user"}

    res = flow._request_approval(slot)
    assert "non confermata" in res
    proposal_msg = flow.bot.notify_buttons.call_args_list[0][0][0]
    assert "📅 Data: 15/12/2026 ore 09:30" in proposal_msg
    assert "Appuntamento attuale" not in proposal_msg
    assert "da sostituire" not in proposal_msg







