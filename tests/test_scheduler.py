import threading
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from services.operating_hours import OperatingHours
from services.scheduler import Controller


def test_nome_leggibile():
    # Monitor with leftover portal text to clean up
    mon1 = {"ricetta": "VISITA CARDIOLOGICA = 1 --> vedi tutti i dettagli", "type": "new"}
    nome1 = Controller._nome_leggibile(mon1)
    assert "VISITA-CARDIOLOGICA" in nome1
    assert "prenotazione" in nome1
    assert "vedi" not in nome1

    # Reschedule monitor type
    mon2 = {"ricetta": "VISITA DERMATOLOGICA", "type": "reschedule"}
    nome2 = Controller._nome_leggibile(mon2)
    assert "spostamento" in nome2
    assert "VISITA-DERMATOLOGICA" in nome2


def test_status_text_variations(tmp_path):
    # Mock necessary controller parts to verify status formatting
    ctrl = MagicMock()
    ctrl._flows = []
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.store.get_monitors.return_value = []
    ctrl._nome_leggibile = Controller._nome_leggibile

    # Case 1: Login blocked due to too many attempts
    ctrl.login_bloccato = True
    ctrl.login_in_corso = False
    ctrl.sess.session_valid = False
    text = Controller.status_text(ctrl)
    assert "⛔ Bloccata" in text

    # Case 2: Login in progress (push sent)
    ctrl.auth_config = MagicMock()
    ctrl.auth_config.describe.return_value = "SPID (SielteID)"
    ctrl.login_bloccato = False
    ctrl.login_in_corso = True
    ctrl.sess.session_valid = False
    text = Controller.status_text(ctrl)
    assert "🔄 Login in corso (SPID (SielteID))" in text

    # Case 3: Active and authenticated session
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_expired.return_value = False
    text = Controller.status_text(ctrl)
    assert "✅ Attiva e autenticata" in text

    # Case 4: Failed / inactive session
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.sess.session_valid = False
    ctrl.sess.is_expired.return_value = False
    ctrl.sess.needs_login.return_value = False
    text = Controller.status_text(ctrl)
    assert "❌ Non attiva / fallita" in text


def test_controller_retry_and_blocking():
    ctrl = MagicMock()
    ctrl.max_login_retries = 3
    ctrl.login_retries = 2
    ctrl.login_bloccato = False
    ctrl.bot = MagicMock()

    Controller._incrementa_retry(ctrl)
    assert ctrl.login_retries == 3
    assert ctrl.login_bloccato is True
    ctrl.bot.notify.assert_called_once()


def test_controller_risveglia():
    ctrl = MagicMock()
    ctrl.login_bloccato = True
    ctrl.login_retries = 3
    ctrl._avvia_login.return_value = True

    res = Controller.risveglia(ctrl)
    assert res is True
    assert ctrl.login_bloccato is False
    assert ctrl.login_retries == 0
    ctrl._avvia_login.assert_called_once()


def test_controller_force_poll():
    import threading
    ctrl = MagicMock()
    ctrl._force = threading.Event()
    ctrl._poll_manual = False

    Controller.force_poll(ctrl)
    assert ctrl._poll_manual is True
    assert ctrl._force.is_set()


def test_controller_rimuovi_monitor():
    ctrl = MagicMock()
    f1 = MagicMock(); f1.mid = "m1"
    f2 = MagicMock(); f2.mid = "m2"
    ctrl._flows = [f1, f2]
    ctrl.store = MagicMock()

    ok = Controller.rimuovi_monitor(ctrl, "m1")
    assert ok is True
    assert len(ctrl._flows) == 1
    assert ctrl._flows[0].mid == "m2"
    ctrl.store.remove_monitor.assert_called_once_with("m1")


def test_run_poll_session_expired_triggers_relogin():
    ctrl = MagicMock()
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.sess.is_expired.return_value = True
    ctrl.sess.session_valid = True
    ctrl.browser.driver = MagicMock()
    ctrl.sess.is_autenticato.return_value = False
    ctrl.assicura_sessione_attiva.return_value = False
    ctrl.bot = MagicMock()
    ctrl._flows = [MagicMock()]

    Controller._run_poll(ctrl, manual=True)

    assert ctrl.sess.session_valid is False
    ctrl.assicura_sessione_attiva.assert_called_once()
    assert any("impossibile autenticare" in str(c) for c in ctrl.bot.notify.call_args_list)


def test_converti_in_reschedule():
    ctrl = MagicMock()
    ctrl.store.get_prenotazione.return_value = {
        "codice": "PREN999",
        "data_ora": "20/10/2026 11:30",
        "info": {"prestazione": "VISITA UROLOGICA"},
    }
    mon_original = {
        "id": "new-visita-1",
        "type": "new",
        "ricetta": "VISITA UROLOGICA",
        "criteri": {"data_dal": "10/10/2026", "data_a": ""},
    }
    ctrl.store.get_monitors.return_value = [mon_original]
    f_old = MagicMock()
    f_old.mid = "new-visita-1"
    ctrl._flows = [f_old]

    ok = Controller.converti_in_reschedule(ctrl, "new-visita-1")

    assert ok is True
    # The old flow was replaced
    assert f_old not in ctrl._flows
    assert len(ctrl._flows) == 1
    # The store recorded the updated monitor as reschedule
    ctrl.store.add_monitor.assert_called_once()
    saved_mon = ctrl.store.add_monitor.call_args[0][0]
    assert saved_mon["type"] == "reschedule"
    assert saved_mon["codice_appuntamento"] == "PREN999"
    assert saved_mon["data_attuale"] == "20/10/2026 11:30"
    # data_a is tightened to the booked appointment date
    assert saved_mon["criteri"]["data_a"] == "20/10/2026"
    # action_state is reset to idle to continue monitoring
    ctrl.store.mark_action.assert_called_once_with(
        "new-visita-1", "idle", "convertito a reschedule (data 20/10/2026 11:30)"
    )


def test_converti_in_reschedule_tightens_existing_data_a():
    ctrl = MagicMock()
    ctrl.store.get_prenotazione.return_value = {
        "codice": "PREN123",
        "data_ora": "15/10/2026 - 09:00",
    }
    # Case 1: existing data_a is later (e.g. 31/12/2026) -> must be tightened to 15/10/2026
    ctrl.store.get_monitors.return_value = [
        {"id": "m1", "type": "new", "criteri": {"data_a": "31/12/2026"}},
    ]
    ctrl._flows = [MagicMock(mid="m1")]
    Controller.converti_in_reschedule(ctrl, "m1")

    saved_mon = ctrl.store.add_monitor.call_args[0][0]
    assert saved_mon["criteri"]["data_a"] == "15/10/2026"

    # Case 2: existing data_a is already earlier (e.g. 01/10/2026) -> must not be widened
    ctrl.store.get_monitors.return_value = [
        {"id": "m2", "type": "new", "criteri": {"data_a": "01/10/2026"}},
    ]
    ctrl._flows = [MagicMock(mid="m2")]
    Controller.converti_in_reschedule(ctrl, "m2")

    saved_mon2 = ctrl.store.add_monitor.call_args[0][0]
    assert saved_mon2["criteri"]["data_a"] == "01/10/2026"


def test_converti_in_reschedule_fails_when_no_booking():
    ctrl = MagicMock()
    ctrl.store.get_prenotazione.return_value = {"codice": "", "data_ora": "", "info": {}}
    ctrl.store.is_prenotato.return_value = False
    ctrl.store.get_monitors.return_value = []
    ctrl.cfg.active_monitors = []

    ok = Controller.converti_in_reschedule(ctrl, "m_ghost")
    assert ok is False
    ctrl.store.add_monitor.assert_not_called()


def test_converti_in_reschedule_succeeds_on_existing_reschedule_monitor():
    ctrl = MagicMock()
    ctrl.store.get_prenotazione.return_value = {"codice": "", "data_ora": "", "info": {}}
    ctrl.store.is_prenotato.return_value = False
    existing_mon = {
        "id": "reschedule-visita-1",
        "type": "reschedule",
        "ricetta": "VISITA UROLOGICA",
        "data_attuale": "15/11/2026 10:00",
        "criteri": {"data_a": "15/11/2026"},
    }
    ctrl.store.get_monitors.return_value = [existing_mon]
    ctrl.cfg.active_monitors = []
    ctrl._flows = [MagicMock(mid="reschedule-visita-1")]

    ok = Controller.converti_in_reschedule(ctrl, "reschedule-visita-1")
    assert ok is True
    ctrl.store.add_monitor.assert_called_once()
    saved_mon = ctrl.store.add_monitor.call_args[0][0]
    assert saved_mon["type"] == "reschedule"
    assert saved_mon["data_attuale"] == "15/11/2026 10:00"
    ctrl.store.mark_action.assert_called_once_with(
        "reschedule-visita-1", "idle", "convertito a reschedule (data 15/11/2026 10:00)"
    )


def test_build_flows_dedup_and_disabled():
    ctrl = MagicMock()
    ctrl.cfg.active_monitors = [
        {"id": "m1", "enabled": True, "type": "new"},
        {"id": "m2", "enabled": True, "type": "new"},
    ]
    # m1 in dynamic store overrides static one
    ctrl.store.get_monitors.return_value = [
        {"id": "m1", "enabled": True, "type": "reschedule"},
    ]
    # m2 is disabled
    ctrl.store.is_disabled.side_effect = lambda mid: mid == "m2"
    ctrl.store.is_prenotato.return_value = False
    ctrl.store.get_action.return_value = "done"

    Controller._build_flows(ctrl)

    # Only m1 must be instantiated (m2 skipped as disabled, m1 not duplicated)
    assert len(ctrl._flows) == 1
    assert ctrl._flows[0].mid == "m1"
    assert ctrl._flows[0].type == "reschedule"
    # m1 was 'done', must have been reset to 'idle'
    ctrl.store.mark_action.assert_called_once_with("m1", "idle", "riarmo all'avvio")


def test_controller_pause_resume_toggle():
    import threading
    ctrl = MagicMock()
    ctrl.paused = False
    ctrl.store = MagicMock()
    ctrl._force = threading.Event()
    ctrl.pause = lambda: Controller.pause(ctrl)
    ctrl.resume = lambda: Controller.resume(ctrl)
    ctrl.toggle_pause = lambda: Controller.toggle_pause(ctrl)

    # Test pause
    assert ctrl.pause() is True
    assert ctrl.paused is True
    ctrl.store.set_preferenza.assert_called_with("polling_paused", True)

    # Test resume
    assert ctrl.resume() is True
    assert ctrl.paused is False
    ctrl.store.set_preferenza.assert_called_with("polling_paused", False)
    assert ctrl._force.is_set()

    # Test toggle: from False to True
    ctrl._force.clear()
    is_paused = ctrl.toggle_pause()
    assert is_paused is True
    assert ctrl.paused is True

    # Test toggle: from True to False
    is_paused = ctrl.toggle_pause()
    assert is_paused is False
    assert ctrl.paused is False
    assert ctrl._force.is_set()


def test_status_text_paused():
    ctrl = MagicMock()
    ctrl._flows = []
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.store.get_monitors.return_value = []
    ctrl._nome_leggibile = Controller._nome_leggibile
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_expired.return_value = False

    ctrl.paused = True
    text = Controller.status_text(ctrl)
    assert "⏸️ IN PAUSA" in text
    assert "/resume" in text


def test_status_text_polling_in_corso():
    ctrl = MagicMock()
    ctrl._flows = []
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.store.get_monitors.return_value = []
    ctrl._nome_leggibile = Controller._nome_leggibile
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.paused = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_expired.return_value = False

    ctrl.polling_in_corso = True
    text = Controller.status_text(ctrl)
    assert "🔄 Controllo disponibilità in corso..." in text


def test_status_text_with_fascia():
    ctrl = MagicMock()
    mock_flow = MagicMock()
    mock_flow.mid = "new-VISITA-CARD-1"
    mock_flow.type = "new"
    mock_flow.criteri = {
        "province": ["MILANO CITTA'"],
        "data_dal": "01/11/2026",
        "data_a": "30/11/2026",
        "fascia": "mattina",
    }
    mock_flow.get_proposta.return_value = None
    mock_flow.ultimo_controllo = None
    mock_flow.prossimo_controllo = None
    mock_flow.monitor = {}

    ctrl._flows = [mock_flow]
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.store.get_monitors.return_value = [{
        "id": "new-VISITA-CARD-1",
        "descrizione": "VISITA CARDIOLOGICA",
        "nre": "0300123",
        "criteri": mock_flow.criteri,
    }]
    ctrl._nome_leggibile = Controller._nome_leggibile
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.paused = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_expired.return_value = False
    ctrl.polling_in_corso = False

    text = Controller.status_text(ctrl)
    assert "⏰ Fascia: Solo Mattina (07:00 - 13:00)" in text


def test_ensure_session_force_login_and_reset_blocchi():
    ctrl = MagicMock()
    ctrl.login_bloccato = True
    ctrl.login_retries = 3
    ctrl._browser_lock = MagicMock()
    ctrl._login_lock = MagicMock()
    ctrl.browser = MagicMock()
    ctrl.browser.start.return_value = MagicMock()
    ctrl.browser.driver = ctrl.browser.start.return_value
    ctrl._avvia_login.return_value = True

    res = Controller.ensure_session(ctrl, force_login=True, reset_blocchi=True)
    assert res == ctrl.browser.driver
    assert ctrl.login_bloccato is False
    assert ctrl.login_retries == 0
    ctrl._avvia_login.assert_called_once()


def test_automatic_login_stops_if_window_closes():
    ctrl = MagicMock()
    ctrl.login_bloccato = False
    ctrl.sess.is_expired.return_value = True
    ctrl._in_operating_hours.side_effect = [True, False]

    assert Controller.ensure_session(ctrl, automatic=True) is None
    ctrl._avvia_login.assert_not_called()


def test_automatic_poll_is_blocked_outside_hours_but_manual_is_allowed():
    ctrl = MagicMock()
    ctrl._in_operating_hours.return_value = False
    ctrl._flows = []
    ctrl.sess.is_expired.return_value = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_autenticato.return_value = True

    Controller._run_poll(ctrl)
    ctrl.sess.is_expired.assert_not_called()
    Controller._run_poll(ctrl, manual=True)
    ctrl.sess.is_expired.assert_called_once()


def test_automatic_poll_stops_between_flows_when_window_closes():
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._in_operating_hours.side_effect = [True, True, False]
    ctrl.sess.is_expired.return_value = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_autenticato.return_value = True
    ctrl._force.is_set.return_value = False
    ctrl.store.get_monitors.return_value = []
    ctrl.store.is_disabled.return_value = False
    first, second = MagicMock(), MagicMock()
    ctrl._flows = [first, second]

    Controller._run_poll(ctrl)

    first.poll_once.assert_called_once_with(manual=False)
    second.poll_once.assert_not_called()


def test_keep_alive_is_blocked_outside_hours():
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._stop.wait.side_effect = [False, True]
    ctrl._in_operating_hours.return_value = False

    Controller._keep_alive_loop(ctrl)

    ctrl.sess.keep_alive.assert_not_called()


def test_keep_alive_rechecks_hours_after_acquiring_browser():
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._stop.wait.side_effect = [False, True]
    ctrl._in_operating_hours.side_effect = [True, False]

    Controller._keep_alive_loop(ctrl)

    ctrl._browser_lock.acquire.assert_called_once()
    ctrl.sess.keep_alive.assert_not_called()
    ctrl._browser_lock.release.assert_called_once()


def test_poll_loop_resumes_at_opening_and_allows_manual_poll(monkeypatch):
    import threading

    monkeypatch.setenv("POLL_INTERVAL_SECONDS", "3600")
    ctrl = Controller.__new__(Controller)
    ctrl.cfg = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._stop = threading.Event()
    ctrl._force = threading.Event()
    ctrl.paused = False
    in_hours = threading.Event()
    called = threading.Event()
    ctrl._in_operating_hours = in_hours.is_set
    ctrl._run_poll = MagicMock(side_effect=lambda **kwargs: called.set())

    thread = threading.Thread(target=ctrl._poll_loop)
    thread.start()
    try:
        assert not called.wait(0.2)
        ctrl.force_poll()
        assert called.wait(2)
        ctrl._run_poll.assert_called_once_with(manual=True)
        called.clear()
        in_hours.set()
        assert called.wait(3)
        assert ctrl._run_poll.call_args_list[-1].kwargs == {"manual": False}
    finally:
        ctrl._stop.set()
        ctrl._force.set()
        thread.join(timeout=3)
    assert not thread.is_alive()


def _drive_poll_loop(monkeypatch, ticks, *, start_open, paused=False):
    """Run _poll_loop synchronously with a fake clock and a 60 s interval.

    Each tick is (clock_seconds, window_open, action). Returns the clock value
    and the manual flag of every check that was executed.
    """
    import threading
    from types import SimpleNamespace

    state = {"now": 0, "open": start_open}
    checks = []
    pending = list(ticks)
    ctrl = Controller.__new__(Controller)

    class ScriptedEvent(threading.Event):
        def wait(self, timeout=None):
            if not pending:
                ctrl._stop.set()
                return True
            state["now"], state["open"], action = pending.pop(0)
            if action:
                action(ctrl)
            return self.is_set()

    monkeypatch.setenv("POLL_INTERVAL_SECONDS", "60")
    monkeypatch.setattr(
        "services.scheduler.time",
        SimpleNamespace(monotonic=lambda: state["now"], time=lambda: state["now"]),
    )
    ctrl.cfg = MagicMock()
    ctrl.cfg.settings = {}
    ctrl.store = MagicMock()
    ctrl._stop = threading.Event()
    ctrl._force = ScriptedEvent()
    ctrl.paused = paused
    ctrl._in_operating_hours = lambda: state["open"]
    ctrl._run_poll = lambda manual: checks.append((state["now"], manual))

    ctrl._poll_loop()
    return checks


@pytest.mark.parametrize(("start_open", "expected"), [(True, [(1, False)]), (False, [])])
def test_poll_loop_startup_check_depends_on_window(monkeypatch, start_open, expected):
    checks = _drive_poll_loop(monkeypatch, [(1, start_open, None)], start_open=start_open)
    assert checks == expected


def test_poll_loop_respects_interval_inside_window(monkeypatch):
    ticks = [(1, True, None), (60, True, None), (61, True, None)]
    checks = _drive_poll_loop(monkeypatch, ticks, start_open=True)
    assert checks == [(1, False), (61, False)]


def test_poll_loop_stops_at_closing_and_resumes_at_every_opening(monkeypatch):
    ticks = [
        (1, True, None),
        (100, False, None),
        (500, False, None),
        (501, True, None),
        (502, True, None),
        (600, False, None),
        (900, True, None),
    ]
    checks = _drive_poll_loop(monkeypatch, ticks, start_open=True)
    assert checks == [(1, False), (501, False), (900, False)]


def test_resume_outside_window_waits_for_opening(monkeypatch):
    ticks = [(1, False, Controller.resume), (2, True, None)]
    checks = _drive_poll_loop(monkeypatch, ticks, start_open=False, paused=True)
    assert checks == [(2, False)]


def test_poll_loop_does_not_resume_paused_monitor_at_opening(monkeypatch):
    ticks = [(1, False, None), (2, True, None), (200, True, None)]
    checks = _drive_poll_loop(monkeypatch, ticks, start_open=False, paused=True)
    assert checks == []


@pytest.mark.parametrize("force_login", [False, True])
def test_automatic_session_does_not_touch_browser_outside_hours(force_login):
    ctrl = MagicMock()
    ctrl.login_bloccato = False
    ctrl._in_operating_hours.return_value = False

    assert Controller.ensure_session(ctrl, force_login=force_login, automatic=True) is None
    ctrl.browser.start.assert_not_called()
    ctrl._avvia_login.assert_not_called()


@pytest.mark.parametrize(("automatic", "in_hours"), [(True, True), (False, False)])
def test_login_allowed_inside_hours_or_on_manual_request(automatic, in_hours):
    ctrl = MagicMock()
    ctrl.login_bloccato = False
    ctrl._in_operating_hours.return_value = in_hours
    ctrl._avvia_login.return_value = True

    res = Controller.ensure_session(ctrl, force_login=True, automatic=automatic)

    assert res == ctrl.browser.driver
    ctrl._avvia_login.assert_called_once()


@pytest.mark.parametrize(("open_after_error", "logins"), [(True, 1), (False, 0)])
def test_login_retry_after_browser_error_respects_window(open_after_error, logins):
    ctrl = MagicMock()
    ctrl.login_bloccato = False
    ctrl.browser.start.side_effect = RuntimeError("browser crashed")
    ctrl._in_operating_hours.side_effect = [True, open_after_error]

    Controller.ensure_session(ctrl, automatic=True)

    assert ctrl._avvia_login.call_count == logins


def test_automatic_poll_requests_an_automatic_session():
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._in_operating_hours.return_value = True
    ctrl.sess.is_expired.return_value = True
    ctrl.ensure_session.return_value = None

    Controller._run_poll(ctrl)

    ctrl.ensure_session.assert_called_once_with(automatic=True)


def test_keep_alive_runs_inside_hours():
    ctrl = MagicMock()
    ctrl.cfg.settings = {}
    ctrl._stop.wait.side_effect = [False, True]
    ctrl._in_operating_hours.return_value = True
    ctrl.sess.session_valid = True

    Controller._keep_alive_loop(ctrl)

    ctrl.sess.keep_alive.assert_called_once()


@pytest.mark.parametrize(
    ("active", "paused", "shown", "hidden"),
    [
        (False, False, "fuori orario (08:00–23:00, Europe/Rome)", "IN PAUSA"),
        (False, True, "IN PAUSA", "fuori orario"),
        (True, False, "Prossimo controllo", "fuori orario"),
    ],
)
def test_status_text_reports_operating_window(monkeypatch, active, paused, shown, hidden):
    monkeypatch.setenv("BOT_ACTIVE_START", "08:00")
    monkeypatch.setenv("BOT_ACTIVE_END", "23:00")
    monkeypatch.delenv("BOT_TIMEZONE", raising=False)
    ctrl = MagicMock()
    ctrl.operating_hours = OperatingHours.from_env()
    ctrl.cfg.settings = {}
    ctrl._flows = []
    ctrl.paused = paused
    ctrl.polling_in_corso = False
    ctrl._next_poll_time = 0
    monkeypatch.setattr(OperatingHours, "is_active", lambda self, now=None: active)

    text = Controller.status_text(ctrl)

    assert shown in text
    assert hidden not in text


@pytest.mark.parametrize("window_open", [True, False, None])
def test_in_operating_hours_follows_configuration(window_open):
    ctrl = MagicMock()
    if window_open is None:
        ctrl.operating_hours = None
    else:
        ctrl.operating_hours.is_active.return_value = window_open

    assert Controller._in_operating_hours(ctrl) is (window_open is not False)


def test_controller_rejects_incomplete_window_at_startup(monkeypatch):
    monkeypatch.setenv("BOT_ACTIVE_START", "08:00")
    monkeypatch.delenv("BOT_ACTIVE_END", raising=False)

    with pytest.raises(ValueError, match="BOT_ACTIVE_END"):
        Controller(MagicMock(), MagicMock())


def test_risveglia_sets_poll_manual():
    ctrl = MagicMock()
    ctrl.login_bloccato = True
    ctrl.login_retries = 3
    ctrl.login_in_corso = False
    ctrl._browser_lock = MagicMock()
    ctrl._login_lock = MagicMock()
    ctrl._avvia_login.return_value = True
    ctrl._force = MagicMock()
    ctrl._poll_manual = False

    res = Controller.risveglia(ctrl, manual_poll=True)
    assert res is True
    assert ctrl.login_bloccato is False
    assert ctrl.login_retries == 0
    assert ctrl._poll_manual is True
    ctrl._force.set.assert_called_once()


def test_aggiungi_monitor_resets_pause_when_paused():
    ctrl = MagicMock()
    ctrl.paused = True
    ctrl.store = MagicMock()
    ctrl._force = MagicMock()
    ctrl._flows = []
    ctrl.resume = lambda: Controller.resume(ctrl)
    ctrl.criteri_default.return_value = {}

    mid = Controller.aggiungi_monitor(ctrl, tipo="new", descrizione="VISITA OCULISTICA")
    assert mid != ""
    assert ctrl.paused is False
    ctrl.store.set_preferenza.assert_called_with("polling_paused", False)
    ctrl._force.set.assert_called_once()


def test_rimuovi_monitor_resets_pause_when_last_monitor_removed():
    ctrl = MagicMock()
    ctrl.paused = True
    ctrl.store = MagicMock()
    ctrl._force = MagicMock()
    f1 = MagicMock(); f1.mid = "m1"
    ctrl._flows = [f1]
    ctrl.resume = lambda: Controller.resume(ctrl)

    ok = Controller.rimuovi_monitor(ctrl, "m1")
    assert ok is True
    assert len(ctrl._flows) == 0
    assert ctrl.paused is False
    ctrl.store.set_preferenza.assert_called_with("polling_paused", False)
    ctrl._force.set.assert_called_once()


def test_converti_in_reschedule_resets_pause_when_paused():
    ctrl = MagicMock()
    ctrl.paused = True
    ctrl.store = MagicMock()
    ctrl._force = MagicMock()
    ctrl.store.get_prenotazione.return_value = {
        "codice": "PREN123",
        "data_ora": "20/11/2026 10:00",
    }
    ctrl.store.is_prenotato.return_value = True
    ctrl.store.get_monitors.return_value = [
        {"id": "m1", "type": "new", "criteri": {}}
    ]
    ctrl._flows = [MagicMock(mid="m1")]
    ctrl.resume = lambda: Controller.resume(ctrl)

    ok = Controller.converti_in_reschedule(ctrl, "m1")
    assert ok is True
    assert ctrl.paused is False
    ctrl.store.set_preferenza.assert_called_with("polling_paused", False)
    ctrl._force.set.assert_called_once()



def test_avvia_login_failure_sends_screenshot_telegram(tmp_path):
    from unittest.mock import patch
    png_file = tmp_path / "login_fallito.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    ctrl = MagicMock()
    ctrl.browser = MagicMock()
    ctrl.sess = MagicMock()
    ctrl.bot = MagicMock()
    ctrl.auth_provider = MagicMock()
    ctrl.auth_config = MagicMock()
    ctrl.auth_config.describe.return_value = "SPID (SielteID, notifica) [automatico]"
    ctrl.auth_provider.login.side_effect = TimeoutError("Timeout nell'attesa approvazione SielteID")

    with patch("core.debug.salva_debug_dump") as mock_dump:
        mock_dump.return_value = {
            "ref": "20261104_193456_login_fallito",
            "png_path": png_file,
            "message": "📸 Screenshot di debug salvato: 20261104_193456_login_fallito.png (cartella: data/debug)",
        }
        ok = Controller._avvia_login(ctrl)

        assert ok is False
        assert ctrl.login_in_corso is False
        assert ctrl.sess.session_valid is False
        ctrl.bot.notify.assert_called_once()
        assert "Login fallito" in ctrl.bot.notify.call_args[0][0]
        assert "Timeout nell'attesa approvazione SielteID" in ctrl.bot.notify.call_args[0][0]

        ctrl.bot.send_photo.assert_called_once()
        assert str(png_file) in ctrl.bot.send_photo.call_args[0][0]
        assert "Screenshot di debug" in ctrl.bot.send_photo.call_args[1]["caption"]
        ctrl.browser.stop.assert_called_once()


def test_avvia_login_failure_fallback_send_file(tmp_path):
    from unittest.mock import patch
    png_file = tmp_path / "login_fallito.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    ctrl = MagicMock()
    ctrl.browser = MagicMock()
    ctrl.sess = MagicMock()
    # bot only has send_file, no send_photo
    bot = MagicMock(spec=["notify", "send_file"])
    ctrl.bot = bot
    ctrl.auth_provider = MagicMock()
    ctrl.auth_config = MagicMock()
    ctrl.auth_config.describe.return_value = "SPID"
    ctrl.auth_provider.login.side_effect = RuntimeError("Errore connessione")

    with patch("core.debug.salva_debug_dump") as mock_dump:
        mock_dump.return_value = {
            "ref": "ref_123",
            "png_path": png_file,
            "message": "msg",
        }
        ok = Controller._avvia_login(ctrl)

        assert ok is False
        bot.send_file.assert_called_once()
        assert str(png_file) in bot.send_file.call_args[0][0]


def test_avvia_login_failure_handles_send_photo_exception(tmp_path):
    from unittest.mock import patch
    png_file = tmp_path / "login_fallito.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    ctrl = MagicMock()
    ctrl.browser = MagicMock()
    ctrl.sess = MagicMock()
    ctrl.bot = MagicMock()
    ctrl.bot.send_photo.side_effect = RuntimeError("Telegram network error")
    ctrl.auth_provider = MagicMock()
    ctrl.auth_config = MagicMock()
    ctrl.auth_provider.login.side_effect = TimeoutError("Timeout")

    with patch("core.debug.salva_debug_dump") as mock_dump:
        mock_dump.return_value = {
            "ref": "ref_fail",
            "png_path": png_file,
            "message": "msg",
        }
        ok = Controller._avvia_login(ctrl)
        assert ok is False
        ctrl.browser.stop.assert_called_once()


def test_avvia_login_failure_no_dump():
    from unittest.mock import patch
    ctrl = MagicMock()
    ctrl.browser = MagicMock()
    ctrl.sess = MagicMock()
    ctrl.bot = MagicMock()
    ctrl.auth_provider = MagicMock()
    ctrl.auth_config = MagicMock()
    ctrl.auth_provider.login.side_effect = RuntimeError("Fatal browser startup error")

    with patch("core.debug.salva_debug_dump") as mock_dump:
        mock_dump.return_value = None
        ok = Controller._avvia_login(ctrl)
        assert ok is False
        ctrl.bot.send_photo.assert_not_called()
        ctrl.bot.notify.assert_called_once()


def test_cattura_screenshot_browser_alive_idle(tmp_path, monkeypatch):
    monkeypatch.setenv("DEBUG_DUMP_DIR", str(tmp_path))
    ctrl = MagicMock()
    mock_driver = MagicMock()
    mock_driver.save_screenshot.side_effect = lambda p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n")
    mock_driver.current_url = "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata"
    mock_driver.title = "Fascicolo Sanitario"
    mock_driver.page_source = "<html><body>Home</body></html>"
    ctrl.browser.driver = mock_driver
    ctrl.browser.is_alive.return_value = True
    ctrl._browser_lock = threading.RLock()
    ctrl.login_in_corso = False
    ctrl.polling_in_corso = False
    ctrl.paused = False
    ctrl.sess.session_valid = True
    ctrl._flows = []

    res = Controller.cattura_screenshot(ctrl, tag="test", prefix="tg")
    assert res["ok"] is True
    assert res["in_corso"] is False
    assert res["url"] == "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata"
    assert res["title"] == "Fascicolo Sanitario"
    assert "Sessione attiva" in res["stato"]
    assert Path(res["png_path"]).exists()
    mock_driver.save_screenshot.assert_called_once_with(res["png_path"])


def test_cattura_screenshot_browser_alive_busy_priority(tmp_path, monkeypatch):
    monkeypatch.setenv("DEBUG_DUMP_DIR", str(tmp_path))
    ctrl = MagicMock()
    mock_driver = MagicMock()
    mock_driver.save_screenshot.side_effect = lambda p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n")
    mock_driver.current_url = "https://www.fascicolosanitario.regione.lombardia.it/prenotazione/scelta"
    mock_driver.title = "Scelta Slot"
    mock_driver.page_source = "<html><body>Slots</body></html>"
    ctrl.browser.driver = mock_driver
    ctrl.browser.is_alive.return_value = True

    # Simulate _browser_lock already acquired by another thread
    busy_lock = threading.Lock()
    busy_lock.acquire()
    ctrl._browser_lock = busy_lock
    ctrl.login_in_corso = False
    ctrl.polling_in_corso = True
    flow_mock = MagicMock(mid="mon_oculistica")
    ctrl._flows = [flow_mock]
    ctrl.store.get_action.return_value = "polling"

    res = Controller.cattura_screenshot(ctrl, tag="test_busy", prefix="tg")
    assert res["ok"] is True
    assert res["in_corso"] is True
    assert "Ricerca disponibilità in corso" in res["stato"]
    assert "mon_oculistica" in res["stato"]
    assert Path(res["png_path"]).exists()
    mock_driver.save_screenshot.assert_called_once()
    busy_lock.release()


def test_cattura_screenshot_browser_not_alive_starts_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("DEBUG_DUMP_DIR", str(tmp_path))
    ctrl = MagicMock()
    ctrl.browser.driver = None
    mock_driver = MagicMock()
    mock_driver.save_screenshot.side_effect = lambda p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n")
    mock_driver.current_url = "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata"
    mock_driver.title = "Login Fascicolo"
    ctrl.browser.start.return_value = mock_driver
    ctrl._browser_lock = threading.RLock()
    ctrl.sess.session_valid = False
    ctrl.cfg.settings = {}

    res = Controller.cattura_screenshot(ctrl, tag="test_start", prefix="tg")
    assert res["ok"] is True
    assert res["in_corso"] is False
    ctrl.browser.start.assert_called_once()
    mock_driver.get.assert_called_with("https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata")
    mock_driver.save_screenshot.assert_called_once()


def test_cattura_screenshot_failure_handling(tmp_path, monkeypatch):
    monkeypatch.setenv("DEBUG_DUMP_DIR", str(tmp_path))
    ctrl = MagicMock()
    mock_driver = MagicMock()
    mock_driver.save_screenshot.side_effect = RuntimeError("Render crash")
    ctrl.browser.driver = mock_driver
    ctrl.browser.is_alive.return_value = True
    ctrl._browser_lock = threading.RLock()
    ctrl.login_in_corso = False
    ctrl.polling_in_corso = False
    ctrl._flows = []

    res = Controller.cattura_screenshot(ctrl, tag="test_err", prefix="tg")
    assert res["ok"] is False
    assert "Impossibile salvare lo screenshot" in res["error"]


def test_browser_screenshot_wrapper():
    from core.browser import Browser, BrowserSettings
    b = Browser(BrowserSettings())
    assert b.screenshot("any.png") is False

    mock_driver = MagicMock()
    b.driver = mock_driver
    assert b.screenshot("any.png") is True
    mock_driver.save_screenshot.assert_called_once_with("any.png")

    mock_driver.save_screenshot.side_effect = Exception("failed")
    assert b.screenshot("any.png") is False


def test_get_appuntamenti_switches_to_appuntamenti_tab(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    ctrl = MagicMock()
    ctrl._browser_lock = threading.RLock()
    ctrl.assicura_sessione_attiva.return_value = True
    ctrl.sess.is_autenticato.return_value = True

    mock_driver = MagicMock()
    mock_driver.page_source = """
    <ul class="lista-appuntamenti">
      <li app-unificato class="ng-scope">
        <div class="appuntamento-prenotato-field-title"><span>Data e ora</span></div>
        <div class="appuntamento-prenotato-field-value"><span>10/07/2027 - 09:15</span></div>
        <div class="appuntamento-prenotato-field-title"><span>Azienda</span></div>
        <div class="appuntamento-prenotato-field-value"><span>ASST FATEBENEFRATELLI SACCO</span></div>
        <ul valori="appuntamentoUnificatoCtrl.prestazioni"><li>VISITA OCULISTICA</li></ul>
        <ul valori="appuntamentoUnificatoCtrl.codici_prenotazione"><li>APP-998877</li></ul>
      </li>
    </ul>
    """
    ctrl.browser.start.return_value = mock_driver

    res = Controller.get_appuntamenti(ctrl)
    assert len(res) == 1
    assert res[0]["codice"] == "APP-998877"
    assert res[0]["prestazione"] == "VISITA OCULISTICA"
    assert res[0]["data_ora"] == "10/07/2027 - 09:15"
    scripts = [c[0][0] for c in mock_driver.execute_script.call_args_list if c[0]]
    assert any("typeTabAppuntamenti" in s for s in scripts)


def test_new_monitor_with_data_a_does_not_invent_data_attuale():
    ctrl = MagicMock()
    ctrl.paused = False
    ctrl.store.get_monitors.return_value = []
    ctrl.criteri_default.return_value = {"province": ["MILANO CITTA'"]}

    mid = Controller.aggiungi_monitor(
        ctrl,
        tipo="new",
        descrizione="VISITA ORTOPEDICA",
        nre="0300A-4577571201",
        criteri={"data_dal": "10/12/2026", "data_a": "31/12/2026"},
    )
    assert mid.startswith("new-VISITA-ORTOPEDICA-")
    saved = ctrl.store.add_monitor.call_args[0][0]
    assert "data_attuale" not in saved
    assert "data_attuale" not in saved["criteri"]
    ctrl.store.record_prenotazione.assert_not_called()

    # Even if an old persisted new monitor had a stale data_attuale, status_text must ignore it
    ctrl._flows = [MagicMock(mid=mid, type="new", search_strategy="first_match", criteri=saved["criteri"])]
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.polling_in_corso = False
    ctrl.sess.session_valid = True
    ctrl.sess.is_expired.return_value = False
    ctrl._nome_leggibile = Controller._nome_leggibile
    ctrl.store.get_monitors.return_value = [{**saved, "data_attuale": "31/12/2026"}]

    status = Controller.status_text(ctrl)
    assert "Appuntamento attuale" not in status
    assert "Range: da 10/12/2026 a 31/12/2026" in status


def test_download_ricetta_fse_ui_captures_pdf_blob(tmp_path, monkeypatch):
    import base64
    monkeypatch.setattr("time.sleep", lambda _s: None)

    ctrl = MagicMock()
    ctrl._browser_lock = threading.RLock()
    ctrl.assicura_sessione_attiva.return_value = True

    mock_driver = MagicMock()
    mock_driver.current_url = (
        "https://www.fascicolosanitario.regione.lombardia.it"
        "/web/areaprivata/documenti/dettaglio/0300A4577571201"
        "?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1"
    )
    fake_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"
    b64_pdf = "data:application/pdf;base64," + base64.b64encode(fake_pdf).decode("ascii")
    # 1) wait UI ready -> "ready", 2) hook + click Scarica -> True, 3) confirm modal -> True, 4) captured blob -> b64_pdf
    mock_driver.execute_script.side_effect = ["ready", True, True, b64_pdf]
    ctrl.browser.start.return_value = mock_driver

    ric = {
        "codice": "0300A-4577571201",
        "prestazioni": ["VISITA ORTOPEDICA"],
        "link_download": mock_driver.current_url,
    }
    out = Controller.download_ricetta(ctrl, ric, out_dir=str(tmp_path))
    assert out is not None
    assert out.exists()
    assert out.suffix == ".pdf"
    assert out.read_bytes() == fake_pdf
    mock_driver.get.assert_called_once_with(mock_driver.current_url)
    # Confirm modal primary button selector is invoked
    confirm_js = mock_driver.execute_script.call_args_list[2][0][0]
    assert "app-documenti-download-confirm-dialog" in confirm_js


def test_download_ricetta_fse_falls_back_to_stampa_promemoria_api(tmp_path, monkeypatch):
    import base64
    monkeypatch.setattr("time.sleep", lambda _s: None)

    ctrl = MagicMock()
    ctrl._browser_lock = threading.RLock()
    ctrl.assicura_sessione_attiva.return_value = True

    mock_driver = MagicMock()
    mock_driver.current_url = (
        "https://www.fascicolosanitario.regione.lombardia.it"
        "/web/areaprivata/documenti/dettaglio/0300A4656584026"
        "?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1"
    )
    # UI reports unavailable ('err') -> skips click flow and uses /api/consulta/stampa/promemoria
    mock_driver.execute_script.return_value = "err"
    fake_pdf = b"%PDF-1.7\nAPI_PDF_CONTENT\n%%EOF"
    mock_driver.execute_async_script.return_value = base64.b64encode(fake_pdf).decode("ascii")
    ctrl.browser.start.return_value = mock_driver

    ric = {
        "codice": "0300A-4656584026",
        "prestazioni": ["VISITA OCULISTICA"],
    }
    out = Controller.download_ricetta(ctrl, ric, out_dir=str(tmp_path))
    assert out is not None
    assert out.suffix == ".pdf"
    assert out.read_bytes() == fake_pdf
    expected_url = (
        "https://www.fascicolosanitario.regione.lombardia.it"
        "/web/areaprivata/documenti/dettaglio/0300A4656584026"
        "?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1"
    )
    mock_driver.get.assert_called_once_with(expected_url)
    assert mock_driver.execute_async_script.call_args[0][1] == "/api/consulta/stampa/promemoria"
    assert mock_driver.execute_async_script.call_args[0][2] == "0300A4656584026"


def test_controller_monitors_attivi():
    ctrl = MagicMock()
    m1 = {"id": "m1", "type": "new"}
    m2 = {"id": "m2", "type": "reschedule"}
    ctrl.store.get_monitors.return_value = [m1, m2]
    ctrl.store.is_disabled.side_effect = lambda mid: mid == "m2"

    attivi = Controller.monitors_attivi(ctrl)
    assert attivi == [m1]


def test_controller_blacklist_delegations():
    ctrl = MagicMock()
    ctrl.store.get_blacklist.return_value = [{"id": "b1"}]
    ctrl.store.get_blacklist_dates.return_value = {"15/10/2026"}
    ctrl.store.remove_blacklist_entry.return_value = {"id": "b1"}
    ctrl.store.clear_blacklist.return_value = 1

    assert Controller.get_blacklist(ctrl, "m1") == [{"id": "b1"}]
    assert Controller.get_blacklist_dates(ctrl, "m1") == {"15/10/2026"}
    assert Controller.rimuovi_da_blacklist(ctrl, "m1", "b1") == {"id": "b1"}
    assert Controller.svuota_blacklist(ctrl, "m1") == 1


def test_controller_default_preferences_and_setters():
    ctrl = MagicMock()
    ctrl.store.get_preferenze.return_value = {
        "provincia_default": "BERGAMO",
        "data_dal": "10/11/2026",
    }
    ctrl.lista_province = lambda: ["MILANO CITTA'", "BERGAMO", "BRESCIA"]

    # 1. criteri_default
    crit = Controller.criteri_default(ctrl)
    assert crit["province"] == ["BERGAMO"]
    assert crit["data_dal"] == "10/11/2026"

    # 2. set_provincia_default
    assert Controller.set_provincia_default(ctrl, "BRESCIA") is True
    ctrl.store.set_preferenza.assert_called_with("provincia_default", "BRESCIA")
    assert Controller.set_provincia_default(ctrl, "PROVINCIA_FANTASMA") is False

    # 3. set_data_dal_default
    assert Controller.set_data_dal_default(ctrl, "25/12/2026") is True
    ctrl.store.set_preferenza.assert_called_with("data_dal", "25/12/2026")
    assert Controller.set_data_dal_default(ctrl, "2026-12-25") is False
    assert Controller.set_data_dal_default(ctrl, "") is False


def test_controller_aggiungi_monitor_validation_and_creation():
    ctrl = MagicMock()
    ctrl.paused = False
    ctrl.store.get_monitors.return_value = []
    ctrl.criteri_default.return_value = {"province": ["MILANO CITTA'"]}

    # Invalid tipo
    mid_invalid = Controller.aggiungi_monitor(ctrl, tipo="invalid_type", descrizione="VISITA")
    assert mid_invalid == ""

    # Valid tipo
    mid_valid = Controller.aggiungi_monitor(
        ctrl,
        tipo="new",
        descrizione="VISITA OCULISTICA",
        nre="0300A123",
        criteri={"data_dal": "01/12/2026"},
    )
    assert mid_valid.startswith("new-VISITA-OCULISTICA-")
    ctrl.store.add_monitor.assert_called_once()
    saved = ctrl.store.add_monitor.call_args[0][0]
    assert saved["id"] == mid_valid
    assert saved["nre"] == "0300A123"
    assert saved["criteri"]["data_dal"] == "01/12/2026"


def test_controller_decide_request():
    ctrl = MagicMock()
    Controller.decide_request(ctrl, "req_123", approved=True, extra={"k": "v"})
    ctrl.queue.decide.assert_called_once_with("req_123", True, {"k": "v"})


def test_status_text_extended_branches():
    import time
    ctrl = MagicMock()
    ctrl._flows = []
    ctrl.cfg.settings = {"session": {"max_idle_seconds": 3600}}
    ctrl.store.get_monitors.return_value = []
    ctrl._nome_leggibile = Controller._nome_leggibile
    ctrl.login_bloccato = False
    ctrl.login_in_corso = False
    ctrl.paused = False
    ctrl.polling_in_corso = False
    ctrl.sess.session_valid = False
    ctrl.sess.is_expired.return_value = False
    ctrl.sess.needs_login.return_value = True

    # 1. Needs login session state and next poll countdown
    ctrl._next_poll_time = time.time() + 45
    text_needs_login = Controller.status_text(ctrl)
    assert "⚠️ Mai loggato" in text_needs_login
    assert "⏱ Prossimo controllo tra: " in text_needs_login

    # 2. Countdown expired (negative remaining clamped to 0)
    ctrl._next_poll_time = time.time() - 10
    text_expired_countdown = Controller.status_text(ctrl)
    assert "⏱ Prossimo controllo tra: 0 s" in text_expired_countdown

    # 3. Flow with multi-province and search strategy, single province string, auto_book and custom hours
    mock_flow = MagicMock()
    mock_flow.mid = "new-cardio-multi"
    mock_flow.type = "new"
    mock_flow.search_strategy = "best_match"
    mock_flow.criteri = {
        "province": ["MILANO CITTA'", "MONZA E DELLA BRIANZA"],
        "ora_min": "09:00",
        "ora_max": "18:00",
        "auto_book": True,
    }
    ctrl._flows = [mock_flow]
    ctrl.store.get_monitors.return_value = [{
        "id": "new-cardio-multi",
        "ricetta": "VISITA CARDIOLOGICA",
        "nre": "0300NRE99",
        "criteri": mock_flow.criteri,
    }]
    ctrl.sess.session_valid = True

    text_multi = Controller.status_text(ctrl)
    assert "MILANO CITTA', MONZA E DELLA BRIANZA" in text_multi
    assert "miglior data tra tutte le province" in text_multi
    assert "Orario: da 09:00 a 18:00" in text_multi
    assert "⚡ Auto-booking: abilitato per questo monitor" in text_multi

    # 4. Reschedule monitor with deadline warning (past deadline)
    mock_resched = MagicMock()
    mock_resched.mid = "reschedule-visita"
    mock_resched.type = "reschedule"
    mock_resched.criteri = {
        "province": "BRESCIA",
        "auto_book": False,
    }
    ctrl._flows = [mock_resched]
    # Existing appointment yesterday (deadline expired)
    ctrl.store.get_monitors.return_value = [{
        "id": "reschedule-visita",
        "ricetta": "VISITA DERMATOLOGICA",
        "data_attuale": "02/11/2026 10:00",
        "criteri": mock_resched.criteri,
    }]
    with patch("services.deadline.check_reschedule_deadline", return_value=(True, None, None, "scaduto")):
        text_resched = Controller.status_text(ctrl)
        assert "📌 Appuntamento attuale: 02/11/2026 10:00" in text_resched
        assert "Provincia: BRESCIA" in text_resched
        assert "⚡ Auto-booking: disabilitato per questo monitor" in text_resched



