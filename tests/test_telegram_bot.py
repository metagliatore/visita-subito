import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.telegram_bot import TelegramBot


def test_shared_bot_routes_chat_to_isolated_profile():
    mario = TelegramBot("shared-token", "100")
    laura = TelegramBot("shared-token", "200")
    laura._h_help = AsyncMock()
    mario.configure_routes([mario, laura])

    update = MagicMock()
    update.effective_chat.id = 200
    handler = mario._route_handler(mario._h_help)

    asyncio.run(handler(update, MagicMock()))

    laura._h_help.assert_awaited_once()
    assert laura._h_help.await_args.args[0] is update
    assert mario._polling_enabled is True
    assert laura._polling_enabled is False


def test_telegram_esc():
    assert TelegramBot._esc("Mario & Luigi") == "Mario &amp; Luigi"
    assert TelegramBot._esc("<div>Test</div>") == "&lt;div&gt;Test&lt;/div&gt;"
    assert TelegramBot._esc('Visita "Speciale"') == "Visita &quot;Speciale&quot;"
    assert TelegramBot._esc(None) == ""


def test_telegram_autorizzato():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345678", 99999]

    # Authorized user with int
    up1 = MagicMock()
    up1.effective_chat.id = 12345678
    assert bot._autorizzato(up1) is True

    # Authorized user with str
    up2 = MagicMock()
    up2.effective_chat.id = 99999
    assert bot._autorizzato(up2) is True

    # Unauthorized user
    up3 = MagicMock()
    up3.effective_chat.id = 11111
    assert bot._autorizzato(up3) is False

    # None chat
    up4 = MagicMock()
    up4.effective_chat = None
    assert bot._autorizzato(up4) is False


def test_telegram_risveglia_se_needed():
    bot = TelegramBot.__new__(TelegramBot)
    bot.notify = MagicMock()
    ctrl = MagicMock()
    bot.controller = ctrl

    # Not blocked
    ctrl.login_bloccato = False
    assert bot._risveglia_se_needed(MagicMock()) is False
    bot.notify.assert_not_called()

    # Blocked -> wakeup
    ctrl.auth_config = MagicMock()
    ctrl.auth_config.describe.return_value = "CIE (App CieID)"
    ctrl.login_bloccato = True
    assert bot._risveglia_se_needed(MagicMock()) is True
    bot.notify.assert_called_once()
    notify_msg = bot.notify.call_args[0][0]
    assert "CIE (App CieID)" in notify_msg


def test_cal_keyboard_structure():
    # Ottobre 2026
    kb = TelegramBot._cal_keyboard(2026, 10, sel="2026-10-15")
    # Row 0: header with arrows
    assert len(kb.inline_keyboard[0]) == 3
    assert kb.inline_keyboard[0][0].callback_data == "cal:prev"
    assert kb.inline_keyboard[0][2].callback_data == "cal:next"

    # Row 1: weekdays
    assert len(kb.inline_keyboard[1]) == 7
    assert kb.inline_keyboard[1][0].text == "Lu"

    # Verify callback exists for October 15
    has_day_15 = False
    for row in kb.inline_keyboard[2:]:
        for btn in row:
            if btn.callback_data == "cal:day:2026-10-15":
                has_day_15 = True
                assert btn.text == "📍 15"
    assert has_day_15 is True


def test_mostra_calendario():
    bot = TelegramBot.__new__(TelegramBot)
    bot._wizard = {}

    testo, kb = bot._mostra_calendario(chat_id=123, anno=2026, mese=11)
    assert "Seleziona la data" in testo
    assert 123 in bot._wizard
    assert bot._wizard[123]["cal_anno"] == 2026
    assert bot._wizard[123]["cal_mese"] == 11


def test_h_help():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_help(up, MagicMock()))
    up.message.reply_text.assert_awaited_once()


def test_h_status():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.status_text.return_value = "Stato di prova"
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_status(up, MagicMock()))
    up.message.reply_text.assert_awaited_once_with("Stato di prova")


def test_h_poll():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_poll(up, MagicMock()))
    bot.controller.force_poll.assert_called_once()
    up.message.reply_text.assert_awaited_once_with("Avvio polling forzato...")


def test_h_echo_chat():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    up = MagicMock()
    up.effective_chat.id = 12345
    up.effective_chat.type = "private"
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(up, MagicMock()))
    up.message.reply_text.assert_awaited_once()
    args, _ = up.message.reply_text.call_args
    assert "12345" in args[0]


def test_h_appuntamenti_session_invalid():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.get_appuntamenti.return_value = None
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_appuntamenti(up, MagicMock()))
    assert up.message.reply_text.await_count == 2
    second_call_args = up.message.reply_text.await_args_list[1][0]
    assert "sessione SPID scaduta o login fallito" in second_call_args[0]


def test_h_ricette_session_invalid():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.get_ricette.return_value = None
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_ricette(up, MagicMock()))
    assert up.message.reply_text.await_count == 2
    second_call_args = up.message.reply_text.await_args_list[1][0]
    assert "sessione SPID scaduta o login fallito" in second_call_args[0]


def test_postbook_stop_callback():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.rimuovi_monitor.return_value = True

    up = MagicMock()
    up.effective_chat.id = 12345
    up.callback_query.data = "postbook:stop:m1"
    up.callback_query.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    bot.controller.rimuovi_monitor.assert_called_once_with("m1")
    up.callback_query.edit_message_text.assert_called_once()
    msg = up.callback_query.edit_message_text.call_args[0][0]
    assert "interrotto" in msg


def test_postbook_continue_callback():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.converti_in_reschedule.return_value = True
    bot.controller.store.get_prenotazione.return_value = {"data_ora": "15/10/2026 10:00"}

    up = MagicMock()
    up.effective_chat.id = 12345
    up.callback_query.data = "postbook:continue:m1"
    up.callback_query.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    bot.controller.converti_in_reschedule.assert_called_once_with("m1")
    up.callback_query.edit_message_text.assert_called_once()
    msg = up.callback_query.edit_message_text.call_args[0][0]
    assert "anticipo" in msg
    assert "15/10/2026 10:00" in msg


def test_auth_callback_notify_and_otp():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._auth_event = threading.Event()
    bot._auth_choice = None

    up = MagicMock()
    up.effective_chat.id = 12345
    up.callback_query.data = "auth:notify"
    up.callback_query.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))
    assert bot._auth_choice == "notify"
    assert bot._auth_event.is_set()

    # Prova scelta OTP
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    up.callback_query.data = "auth:otp"
    asyncio.run(bot._h_callback(up, MagicMock()))
    assert bot._auth_choice == "otp"
    assert bot._auth_event.is_set()

    # Prova scelta QR
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    up.callback_query.data = "auth:qr"
    asyncio.run(bot._h_callback(up, MagicMock()))
    assert bot._auth_choice == "qr"
    assert bot._auth_event.is_set()

    # Prova Annulla
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    up.callback_query.data = "auth:cancel"
    asyncio.run(bot._h_callback(up, MagicMock()))
    assert bot._auth_choice == "cancel"
    assert bot._auth_event.is_set()


def test_echo_chat_receives_otp():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._pending_otp = True
    bot._otp_event = threading.Event()
    bot._otp_value = None

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.text = "123 456"
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(up, MagicMock()))
    assert bot._otp_value == "123456"
    assert bot._pending_otp is False
    assert bot._otp_event.is_set()
    up.message.reply_text.assert_called_once()
    assert "ricevuto" in up.message.reply_text.call_args[0][0].lower()


def test_echo_chat_direct_otp_during_fallback_prompt():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    bot._received_otp = None

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.text = "987654"
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(up, MagicMock()))
    assert bot._auth_choice == "otp"
    assert bot._received_otp == "987654"
    assert bot._auth_event.is_set()


def test_echo_chat_text_choices_during_fallback():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot._auth_event = threading.Event()
    bot._auth_choice = None

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.text = "invia notifica"
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_echo_chat(up, MagicMock()))
    assert bot._auth_choice == "notify"
    assert bot._auth_event.is_set()

    # Prova testo 'qr'
    bot._auth_event = threading.Event()
    bot._auth_choice = None
    up.message.text = "mostra qr code"
    asyncio.run(bot._h_echo_chat(up, MagicMock()))
    assert bot._auth_choice == "qr"
    assert bot._auth_event.is_set()


def test_ask_auth_fallback_custom_buttons():
    bot = TelegramBot.__new__(TelegramBot)
    bot.token = "fake"
    bot.chat_ids = ["12345"]
    bot._received_otp = None

    def fake_notify(testo, bottoni):
        bot._auth_choice = "qr"
        bot._auth_event.set()
        return [("12345", 10)]

    bot.notify_buttons = MagicMock(side_effect=fake_notify)

    custom_btns = [[("📲 Invia QR Code", "auth:qr")]]
    res = bot.ask_auth_fallback("Prompt CIE", buttons=custom_btns)
    assert res == "qr"
    bot.notify_buttons.assert_called_once_with("Prompt CIE", custom_btns)


def test_login_in_corso_guards():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.login_in_corso = True

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    # /poll should warn and not trigger force_poll
    asyncio.run(bot._h_poll(up, MagicMock()))
    bot.controller.force_poll.assert_not_called()
    assert "in corso" in up.message.reply_text.call_args[0][0]

    # /appuntamenti should warn and not call get_appuntamenti
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_appuntamenti(up, MagicMock()))
    bot.controller.get_appuntamenti.assert_not_called()
    assert "in corso" in up.message.reply_text.call_args[0][0]

    # /ricette should warn and not call get_ricette
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_ricette(up, MagicMock()))
    bot.controller.get_ricette.assert_not_called()
    assert "in corso" in up.message.reply_text.call_args[0][0]


def test_h_pause_and_resume():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()
    ctx = MagicMock()
    ctx.args = []

    # 1. /pause toggle -> from active to paused
    bot.controller.toggle_pause.return_value = True
    asyncio.run(bot._h_pause(up, ctx))
    bot.controller.toggle_pause.assert_called_once()
    assert "messa in pausa" in up.message.reply_text.call_args[0][0]

    # 2. /pause toggle -> from paused to resumed
    bot.controller.toggle_pause.reset_mock()
    bot.controller.toggle_pause.return_value = False
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_pause(up, ctx))
    bot.controller.toggle_pause.assert_called_once()
    assert "riattivata" in up.message.reply_text.call_args[0][0]

    # 3. /resume when paused
    bot.controller.paused = True
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_resume(up, ctx))
    bot.controller.resume.assert_called_once()
    assert "riattivata" in up.message.reply_text.call_args[0][0]

    # 4. /resume when already active
    bot.controller.paused = False
    bot.controller.resume.reset_mock()
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_resume(up, ctx))
    bot.controller.resume.assert_not_called()
    assert "già attivo" in up.message.reply_text.call_args[0][0]


def test_h_pause_with_args():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    # /pause resume
    bot.controller.paused = True
    ctx = MagicMock(args=["resume"])
    asyncio.run(bot._h_pause(up, ctx))
    bot.controller.resume.assert_called_once()
    assert "riattivata" in up.message.reply_text.call_args[0][0]

    # /pause pause
    bot.controller.paused = False
    ctx = MagicMock(args=["pause"])
    up.message.reply_text.reset_mock()
    asyncio.run(bot._h_pause(up, ctx))
    bot.controller.pause.assert_called_once()
    assert "messa in pausa" in up.message.reply_text.call_args[0][0]


def test_h_echo_chat_pause_unpause_hyphen():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.toggle_pause.return_value = True

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.text = "/pause-unpause"
    up.message.reply_text = AsyncMock()
    ctx = MagicMock()

    asyncio.run(bot._h_echo_chat(up, ctx))
    bot.controller.toggle_pause.assert_called_once()
    assert "messa in pausa" in up.message.reply_text.call_args[0][0]


def test_h_blacklist_no_monitors():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.monitors_attivi.return_value = []

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_blacklist(up, MagicMock()))
    up.message.reply_text.assert_awaited_once()
    msg = up.message.reply_text.call_args[0][0]
    assert "Nessun monitoraggio attualmente in corso" in msg


def test_h_blacklist_with_monitors():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = False
    bot.controller.monitors_attivi.return_value = [{"id": "m1", "ricetta": "VISITA CARDIOLOGICA"}]
    bot.controller._nome_leggibile.return_value = "VISITA CARDIOLOGICA [prenotazione]"
    bot.controller.get_blacklist.return_value = []

    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_blacklist(up, MagicMock()))
    up.message.reply_text.assert_awaited_once()
    kb = up.message.reply_text.call_args[1]["reply_markup"]
    assert any("bl:pick:m1" in btn.callback_data for row in kb.inline_keyboard for btn in row)


def test_blacklist_callbacks():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.store = MagicMock()
    bot.controller.store.get_monitors.return_value = [{"id": "m1", "ricetta": "VISITA CARDIOLOGICA"}]
    bot.controller._nome_leggibile.return_value = "VISITA CARDIOLOGICA"

    sample_entry = {
        "id": "e1",
        "date_str": "15/10/2026",
        "time_str": "10:30",
        "azienda": "ASST Niguarda",
        "sede": "Piazza Ospedale Maggiore",
        "comune": "Milano",
        "rejected_at": 1727500000.0,
    }

    # 1. bl:pick:m1 with non-empty blacklist
    bot.controller.get_blacklist.return_value = [sample_entry]
    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "bl:pick:m1"
    q.edit_message_text = AsyncMock()
    q.answer = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))
    q.edit_message_text.assert_awaited_once()
    txt = q.edit_message_text.call_args[0][0]
    assert "15/10/2026 ore 10:30" in txt
    assert "ASST Niguarda" in txt
    kb = q.edit_message_text.call_args[1]["reply_markup"]
    assert any("bl:del:m1:e1" in btn.callback_data for row in kb.inline_keyboard for btn in row)
    assert any("bl:clear_ask:m1" in btn.callback_data for row in kb.inline_keyboard for btn in row)

    # 2. bl:clear_ask:m1
    q.reset_mock()
    q.data = "bl:clear_ask:m1"
    asyncio.run(bot._h_callback(up, MagicMock()))
    q.edit_message_text.assert_awaited_once()
    txt = q.edit_message_text.call_args[0][0]
    assert "Conferma cancellazione" in txt
    kb = q.edit_message_text.call_args[1]["reply_markup"]
    assert any("bl:clear_do:m1" in btn.callback_data for row in kb.inline_keyboard for btn in row)

    # 3. bl:clear_do:m1
    q.reset_mock()
    q.data = "bl:clear_do:m1"
    bot.controller.svuota_blacklist.return_value = 1
    asyncio.run(bot._h_callback(up, MagicMock()))
    bot.controller.svuota_blacklist.assert_called_once_with("m1")
    q.edit_message_text.assert_awaited_once()
    assert "svuotata" in q.edit_message_text.call_args[0][0].lower()

    # 4. bl:del:m1:e1
    q.reset_mock()
    q.data = "bl:del:m1:e1"
    bot.controller.rimuovi_da_blacklist.return_value = sample_entry
    bot.controller.get_blacklist.return_value = []
    asyncio.run(bot._h_callback(up, MagicMock()))
    bot.controller.rimuovi_da_blacklist.assert_called_once_with("m1", "e1")
    q.answer.assert_awaited_once()
    assert "vuota" in q.edit_message_text.call_args[0][0].lower()

    # 5. bl:close
    q.reset_mock()
    q.data = "bl:close"
    asyncio.run(bot._h_callback(up, MagicMock()))
    q.edit_message_text.assert_awaited_once_with("Operazione blacklist terminata 👍")


def test_telegram_notify_in_running_event_loop():
    bot = TelegramBot.__new__(TelegramBot)
    bot._send = AsyncMock()

    async def run_in_loop():
        bot.notify("test message")
        await asyncio.sleep(0.01)

    asyncio.run(run_in_loop())
    bot._send.assert_awaited_once_with("test message")


def test_h_status_when_login_bloccato():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = True
    bot.controller.status_text.return_value = "Stato mock"
    bot.notify = MagicMock()
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_status(up, MagicMock()))
    assert bot.controller.login_bloccato is False
    up.message.reply_text.assert_awaited_once()
    reply_msg = up.message.reply_text.call_args[0][0]
    assert "Login sbloccato e riavviato" in reply_msg
    assert "Stato mock" in reply_msg


def test_h_poll_when_login_bloccato():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_bloccato = True
    bot.notify = MagicMock()
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_poll(up, MagicMock()))
    assert bot.controller.login_bloccato is False
    up.message.reply_text.assert_awaited_once()
    assert "Tentativi di login sbloccati" in up.message.reply_text.call_args[0][0]


def test_h_ricette_status_icon_prenotabile_vs_prenotata():
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_in_corso = False
    bot.controller.get_ricette.return_value = [
        {
            "codice": "REC1",
            "prestazioni": ["VISITA DERMATOLOGICA"],
            "stato": "Accettata",
            "categoria": "specialistica",
            "prenotabile": True,
            "data_ricetta": "2026-09-01",
            "link_download": "http://dl/1",
        },
        {
            "codice": "REC2",
            "prestazioni": ["VISITA CARDIOLOGICA"],
            "stato": "Accettata /Prenotata",
            "categoria": "specialistica",
            "prenotabile": False,
            "data_ricetta": "2026-08-01",
            "link_download": None,
        },
        {
            "codice": "REC3",
            "prestazioni": ["PARACETAMOLO 1000"],
            "stato": "Prescritta",
            "categoria": "farmaceutica",
            "prenotabile": False,
            "data_ricetta": "2026-07-01",
            "link_download": None,
        },
    ]
    bot._risveglia_se_needed = MagicMock(return_value=False)
    bot._wizard = {}
    up = MagicMock()
    up.effective_chat.id = 12345
    up.message.reply_text = AsyncMock()

    asyncio.run(bot._h_ricette(up, MagicMock()))

    # Verify calls
    assert up.message.reply_text.call_count >= 2
    # The message containing the ricette list
    msg_list = up.message.reply_text.call_args_list[1][0][0]
    # REC1 is 'Accettata' but prenotabile=True -> must be "Da prenotare", NOT "Già prenotata"!
    assert "🅿️ Da prenotare" in msg_list
    # REC2 is 'Accettata /Prenotata' and prenotabile=False -> "Già prenotata"
    assert "✅ Già prenotata" in msg_list
    # REC3 is farmaceutica -> "Farmaco"
    assert "💊 Farmaco" in msg_list


def test_scarica_ricetta_fse_dettaglio_sends_pdf_document(tmp_path):
    pdf_file = tmp_path / "ricetta_0300A-4577571201.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\nFAKE_PDF")

    bot = TelegramBot.__new__(TelegramBot)
    bot.controller = MagicMock()
    bot.controller.download_ricetta.return_value = pdf_file

    up = MagicMock()
    q = up.callback_query
    q.edit_message_text = AsyncMock()
    q.message.reply_document = AsyncMock()
    q.answer = AsyncMock()

    ric = {
        "codice": "0300A-4577571201",
        "prestazioni": ["VISITA ORTOPEDICA"],
        "link_download": (
            "https://www.fascicolosanitario.regione.lombardia.it"
            "/web/areaprivata/documenti/dettaglio/0300A4577571201"
            "?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1"
        ),
    }
    asyncio.run(bot._scarica_ricetta(up, ric))

    bot.controller.download_ricetta.assert_called_once_with(ric)
    q.message.reply_document.assert_awaited_once()
    assert "Ricetta scaricata e inviata" in q.edit_message_text.call_args_list[-1][0][0]


def test_h_anticipa_with_arg():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot("dummy", "123")
    ctrl = MagicMock()
    ctrl.converti_in_reschedule.return_value = True
    ctrl.store.get_prenotazione.return_value = {"data_ora": "25/10/2026 10:00"}
    bot.controller = ctrl

    up = MagicMock()
    up.effective_chat.id = 123
    up.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.args = ["m-1"]

    asyncio.run(bot._h_anticipa(up, ctx))

    ctrl.converti_in_reschedule.assert_called_once_with("m-1")
    ctrl.force_poll.assert_called_once()
    up.message.reply_text.assert_called_once()
    assert "Ricerca anticipo attivata" in up.message.reply_text.call_args[0][0]


def test_h_anticipa_single_monitor():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot("dummy", "123")
    ctrl = MagicMock()
    ctrl.monitors_attivi.return_value = [{"id": "single-1", "ricetta": "VISITA DERMA"}]
    ctrl.converti_in_reschedule.return_value = True
    ctrl.store.get_prenotazione.return_value = {"data_ora": "20/11/2026 15:30"}
    bot.controller = ctrl

    up = MagicMock()
    up.effective_chat.id = 123
    up.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.args = []

    asyncio.run(bot._h_anticipa(up, ctx))

    ctrl.converti_in_reschedule.assert_called_once_with("single-1")
    ctrl.force_poll.assert_called_once()
    up.message.reply_text.assert_called_once()
    assert "Ricerca anticipo attivata" in up.message.reply_text.call_args[0][0]


def test_h_anticipa_multiple_monitors():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot("dummy", "123")
    ctrl = MagicMock()
    ctrl.monitors_attivi.return_value = [
        {"id": "m-1", "ricetta": "VISITA 1", "type": "new"},
        {"id": "m-2", "ricetta": "VISITA 2", "type": "reschedule"},
    ]
    bot.controller = ctrl

    up = MagicMock()
    up.effective_chat.id = 123
    up.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.args = []

    asyncio.run(bot._h_anticipa(up, ctx))

    ctrl.converti_in_reschedule.assert_not_called()
    up.message.reply_text.assert_called_once()
    assert "Scegli per quale visita cercare un" in up.message.reply_text.call_args[0][0]
    kb = up.message.reply_text.call_args[1]["reply_markup"].inline_keyboard
    assert any("anticipa:pick:m-1" in b.callback_data for row in kb for b in row)


def test_anticipa_callback():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot("dummy", "123")
    ctrl = MagicMock()
    ctrl.converti_in_reschedule.return_value = True
    ctrl.store.get_prenotazione.return_value = {"data_ora": "12/12/2026 09:00"}
    bot.controller = ctrl

    up = MagicMock()
    up.effective_chat.id = 123
    q = MagicMock()
    q.data = "anticipa:pick:chosen-1"
    q.edit_message_text = AsyncMock()
    up.callback_query = q

    ctx = MagicMock()
    asyncio.run(bot._h_callback(up, ctx))

    ctrl.converti_in_reschedule.assert_called_once_with("chosen-1")
    ctrl.force_poll.assert_called_once()
    q.edit_message_text.assert_called_once()
    assert "Ricerca anticipo attivata" in q.edit_message_text.call_args[0][0]


def test_telegram_send_photo(tmp_path):
    from services.telegram_bot import TelegramBot
    test_file = tmp_path / "test.png"
    test_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    bot = TelegramBot("dummy", "123")
    with patch("telegram.ext.Application.builder") as mock_builder:
        mock_app = MagicMock()
        mock_builder.return_value.token.return_value.build.return_value = mock_app
        mock_builder.return_value.token.return_value.request.return_value.build.return_value = mock_app
        mock_app.__aenter__.return_value = mock_app
        mock_app.__aexit__.return_value = None
        mock_app.bot.send_photo = AsyncMock()

        bot.send_photo(str(test_file), caption="screenshot caption")
        mock_app.bot.send_photo.assert_awaited_once()
        assert mock_app.bot.send_photo.call_args[1]["caption"] == "screenshot caption"


def test_telegram_send_photo_fallback_to_document(tmp_path):
    from services.telegram_bot import TelegramBot
    test_file = tmp_path / "test.png"
    test_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    bot = TelegramBot("dummy", "123")
    with patch("telegram.ext.Application.builder") as mock_builder:
        mock_app = MagicMock()
        mock_builder.return_value.token.return_value.build.return_value = mock_app
        mock_builder.return_value.token.return_value.request.return_value.build.return_value = mock_app
        mock_app.__aenter__.return_value = mock_app
        mock_app.__aexit__.return_value = None
        mock_app.bot.send_photo = AsyncMock(side_effect=Exception("send_photo failed"))
        mock_app.bot.send_document = AsyncMock()

        bot.send_photo(str(test_file), caption="fallback caption")
        mock_app.bot.send_photo.assert_awaited_once()
        mock_app.bot.send_document.assert_awaited_once()
        assert mock_app.bot.send_document.call_args[1]["caption"] == "fallback caption"


def test_telegram_send_photo_with_buttons(tmp_path):
    from services.telegram_bot import TelegramBot
    test_file = tmp_path / "test.png"
    test_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    bot = TelegramBot("dummy", "123")
    with patch("telegram.ext.Application.builder") as mock_builder:
        mock_app = MagicMock()
        mock_builder.return_value.token.return_value.build.return_value = mock_app
        mock_builder.return_value.token.return_value.request.return_value.build.return_value = mock_app
        mock_app.__aenter__.return_value = mock_app
        mock_app.__aexit__.return_value = None
        mock_app.bot.send_photo = AsyncMock()

        buttons = [[("Apri in App", "https://ios.idserver.servizicie.interno.gov.it/idp/login/app?opId=1")]]
        bot.send_photo(str(test_file), caption="QR caption", buttons=buttons)
        mock_app.bot.send_photo.assert_awaited_once()
        call_kw = mock_app.bot.send_photo.call_args[1]
        assert call_kw["caption"] == "QR caption"
        kb = call_kw["reply_markup"].inline_keyboard
        assert kb[0][0].text == "Apri in App"
        assert kb[0][0].url == "https://ios.idserver.servizicie.interno.gov.it/idp/login/app?opId=1"


def test_h_appuntamenti_renders_calendar_buttons():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot.controller.login_in_corso = False
    bot._wizard = {}
    bot._appuntamenti_cache = {}

    # Case 1: single appointment -> single calendar button
    bot.controller.get_appuntamenti.return_value = [{
        "prestazione": "VISITA UROLOGICA",
        "data_ora": "20/11/2026 14:10",
        "codice": "COD-1",
        "azienda": "ASST OSPEDALE",
        "presentarsi_in": "Piano 1",
        "indirizzo": "Via Roma 1",
    }]
    up1 = MagicMock()
    up1.effective_chat.id = 12345
    up1.message.reply_text = AsyncMock()

    asyncio.run(bot._h_appuntamenti(up1, MagicMock()))
    # Must have sent loading text and result message with keyboard
    assert up1.message.reply_text.await_count == 2
    last_call = up1.message.reply_text.await_args_list[-1]
    rm = last_call.kwargs.get("reply_markup")
    assert rm is not None
    assert len(rm.inline_keyboard) == 1
    assert rm.inline_keyboard[0][0].callback_data == "app:ics:0"
    assert "Genera evento calendario" in rm.inline_keyboard[0][0].text

    # Case 2: multiple appointments -> button per appointment + all button
    bot.controller.get_appuntamenti.return_value = [
        {"prestazione": "VISITA UROLOGICA", "data_ora": "20/11/2026 14:10"},
        {"prestazione": "VISITA CARDIOLOGICA", "data_ora": "02/02/2027 09:00"},
    ]
    up2 = MagicMock()
    up2.effective_chat.id = 12345
    up2.message.reply_text = AsyncMock()

    asyncio.run(bot._h_appuntamenti(up2, MagicMock()))
    last_call2 = up2.message.reply_text.await_args_list[-1]
    rm2 = last_call2.kwargs.get("reply_markup")
    assert rm2 is not None
    assert len(rm2.inline_keyboard) == 3
    assert rm2.inline_keyboard[0][0].callback_data == "app:ics:0"
    assert rm2.inline_keyboard[1][0].callback_data == "app:ics:1"
    assert rm2.inline_keyboard[2][0].callback_data == "app:ics:all"


def test_h_callback_app_ics_generates_and_sends_document(tmp_path):
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot._wizard = {}
    bot._appuntamenti_cache = {
        12345: [{
            "prestazione": "VISITA DERMATOLOGICA",
            "data_ora": "15/12/2026 10:30",
            "codice": "COD-DERM-123",
            "azienda": "ASST NIGUARDA",
            "presentarsi_in": "Padiglione 2",
            "indirizzo": "Piazza Ospedale",
            "comune": "Milano",
            "cap": "20100",
        }]
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "app:ics:0"
    q.answer = AsyncMock()
    q.message.reply_document = AsyncMock()

    with patch("services.calendar.write_ics") as mock_write:
        dummy_ics = tmp_path / "appuntamento_test.ics"
        dummy_ics.write_text("BEGIN:VCALENDAR\nEND:VCALENDAR", encoding="utf-8")
        mock_write.return_value = dummy_ics

        asyncio.run(bot._h_callback(up, MagicMock()))

        q.answer.assert_awaited()
        q.message.reply_document.assert_awaited_once()
        call_kwargs = q.message.reply_document.call_args[1]
        assert "VISITA DERMATOLOGICA" in call_kwargs["caption"]
        assert "15/12/2026" in call_kwargs["caption"]
        assert "10:30" in call_kwargs["caption"]
        assert call_kwargs["filename"] == "appuntamento_test.ics"


def test_h_callback_app_ics_all_sends_all_documents(tmp_path):
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot._wizard = {}
    bot._appuntamenti_cache = {
        12345: [
            {"prestazione": "VISITA UROLOGICA", "data_ora": "20/11/2026 - 14:10"},
            {"prestazione": "VISITA OCULISTICA", "data_ora": "10/01/2027 - 09:00"},
        ]
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "app:ics:all"
    q.answer = AsyncMock()
    q.message.reply_document = AsyncMock()

    with patch("services.calendar.write_ics") as mock_write:
        dummy_ics = tmp_path / "app_all.ics"
        dummy_ics.write_text("BEGIN:VCALENDAR\nEND:VCALENDAR", encoding="utf-8")
        mock_write.return_value = dummy_ics

        asyncio.run(bot._h_callback(up, MagicMock()))

        q.answer.assert_awaited()
        assert q.message.reply_document.await_count == 2


def test_data_selezionata_range_a_prompts_fascia():
    from datetime import date
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    bot.controller = MagicMock()
    bot._wizard = {
        12345: {
            "step": "range_a",
            "target": {"prestazione": "VISITA CARDIOLOGICA", "codice": "NRE123"},
            "province": ["MILANO CITTA'"],
            "data_dal": "01/11/2026",
        }
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.edit_message_text = AsyncMock()

    asyncio.run(bot._data_selezionata(up, 12345, date(2026, 11, 30)))

    assert bot._wizard[12345]["step"] == "fascia"
    assert bot._wizard[12345]["data_a"] == "30/11/2026"
    q.edit_message_text.assert_awaited_once()
    args, kwargs = q.edit_message_text.call_args
    assert "Preferenza fascia oraria" in args[0]
    rm = kwargs.get("reply_markup")
    assert rm is not None
    cb_data = [btn[0].callback_data for btn in rm.inline_keyboard]
    assert "mon:fascia:mattina" in cb_data
    assert "mon:fascia:pomeriggio" in cb_data
    assert "mon:fascia:sera" in cb_data
    assert "mon:fascia:pranzo" in cb_data
    assert "mon:fascia:qualsiasi" in cb_data
    assert "mon:annulla" in cb_data


def test_callback_mon_fascia_creates_monitor():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    mock_ctl.aggiungi_monitor.return_value = "reschedule-VISITA-CARD-1"
    bot.controller = mock_ctl
    bot._wizard = {
        12345: {
            "step": "fascia",
            "tipo": "reschedule",
            "target": {"prestazione": "VISITA CARDIOLOGICA", "codice": "NRE123", "data_ora": "20/12/2026 10:00"},
            "province": ["MILANO CITTA'"],
            "data_dal": "01/11/2026",
            "data_a": "30/11/2026",
        }
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "mon:fascia:pomeriggio"
    q.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    mock_ctl.aggiungi_monitor.assert_called_once_with(
        "reschedule",
        "VISITA CARDIOLOGICA",
        nre="NRE123",
        criteri={
            "province": ["MILANO CITTA'"],
            "data_dal": "01/11/2026",
            "data_a": "30/11/2026",
            "fascia": "pomeriggio",
        },
        data_ricetta="",
        data_attuale="20/12/2026 10:00",
    )
    q.edit_message_text.assert_awaited_once()
    msg = q.edit_message_text.call_args[0][0]
    assert "Monitor creato!" in msg
    assert "Range: 01/11/2026 → 30/11/2026" in msg
    assert "Solo Pomeriggio (13:00 - 19:00)" in msg
    assert 12345 not in bot._wizard


def test_callback_mon_fascia_qualsiasi_creates_monitor_empty_fascia():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    mock_ctl.aggiungi_monitor.return_value = "new-VISITA-CARD-1"
    bot.controller = mock_ctl
    bot._wizard = {
        12345: {
            "step": "fascia",
            "tipo": "new",
            "target": {"prestazioni": ["VISITA CARDIOLOGICA"], "codice": "NRE123"},
            "province": ["MILANO CITTA'"],
            "data_dal": "01/11/2026",
            "data_a": "30/11/2026",
        }
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "mon:fascia:qualsiasi"
    q.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    mock_ctl.aggiungi_monitor.assert_called_once_with(
        "new",
        "VISITA CARDIOLOGICA",
        nre="NRE123",
        criteri={
            "province": ["MILANO CITTA'"],
            "data_dal": "01/11/2026",
            "data_a": "30/11/2026",
            "fascia": "",
        },
        data_ricetta="",
        data_attuale="",
    )
    q.edit_message_text.assert_awaited_once()
    msg = q.edit_message_text.call_args[0][0]
    assert "Monitor creato!" in msg
    assert "Fascia:" not in msg
    assert 12345 not in bot._wizard


def test_h_callback_decide_deny_day():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "decide:deny_day:req_123"
    q.edit_message_text = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    mock_ctl.decide_request.assert_called_once_with("req_123", False, extra={"azione": "deny_day"})
    q.edit_message_text.assert_awaited_once()
    msg = q.edit_message_text.call_args[0][0]
    assert "Giorno rifiutato" in msg
    assert "intera giornata è stata aggiunta alla blacklist" in msg


def test_h_screenshot_success(tmp_path):
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    png_file = tmp_path / "shot.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    mock_ctl.cattura_screenshot.return_value = {
        "ok": True,
        "png_path": str(png_file),
        "url": "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata",
        "title": "Portale Fascicolo",
        "stato": "Sessione attiva (idle)",
        "timestamp": "12/11/2026 12:00:00",
        "in_corso": False,
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()
    status_msg.delete = AsyncMock()
    up.effective_message.reply_text = AsyncMock(return_value=status_msg)
    up.effective_message.reply_photo = AsyncMock()

    ctx = MagicMock()
    asyncio.run(bot._h_screenshot(up, ctx))

    up.effective_message.reply_text.assert_awaited_once()
    up.effective_message.reply_photo.assert_awaited_once()
    call_kw = up.effective_message.reply_photo.call_args[1]
    assert "Screenshot del Portale" in call_kw["caption"]
    assert "Portale Fascicolo" in call_kw["caption"]
    assert "Sessione attiva" in call_kw["caption"]
    status_msg.delete.assert_awaited_once()


def test_h_screenshot_fallback_to_document(tmp_path):
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    png_file = tmp_path / "shot2.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    mock_ctl.cattura_screenshot.return_value = {
        "ok": True,
        "png_path": str(png_file),
        "url": "https://example.com",
        "title": "Title",
        "stato": "Ricerca in corso",
        "timestamp": "12/11/2026 12:00:00",
        "in_corso": True,
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()
    status_msg.delete = AsyncMock()
    up.effective_message.reply_text = AsyncMock(return_value=status_msg)
    up.effective_message.reply_photo = AsyncMock(side_effect=Exception("Telegram photo format error"))
    up.effective_message.reply_document = AsyncMock()

    ctx = MagicMock()
    asyncio.run(bot._h_screenshot(up, ctx))

    up.effective_message.reply_photo.assert_awaited_once()
    up.effective_message.reply_document.assert_awaited_once()
    call_kw = up.effective_message.reply_document.call_args[1]
    assert "Catturato con priorità" in call_kw["caption"]
    status_msg.delete.assert_awaited_once()


def test_h_screenshot_error():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    mock_ctl.cattura_screenshot.return_value = {
        "ok": False,
        "error": "Driver crash details",
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()
    up.effective_message.reply_text = AsyncMock(return_value=status_msg)

    ctx = MagicMock()
    asyncio.run(bot._h_screenshot(up, ctx))

    status_msg.edit_text.assert_awaited_once()
    assert "Driver crash details" in status_msg.edit_text.call_args[0][0]


def test_h_screenshot_unauthorized():
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    up = MagicMock()
    up.effective_chat.id = 99999  # Unauthorized chat
    up.message.reply_text = AsyncMock()

    ctx = MagicMock()
    asyncio.run(bot._h_screenshot(up, ctx))

    mock_ctl.cattura_screenshot.assert_not_called()


def test_h_callback_screenshot(tmp_path):
    from services.telegram_bot import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    png_file = tmp_path / "shot3.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    mock_ctl.cattura_screenshot.return_value = {
        "ok": True,
        "png_path": str(png_file),
        "url": "https://example.com",
        "title": "Title",
        "stato": "Sessione attiva",
        "timestamp": "12/11/2026 12:00:00",
        "in_corso": False,
    }

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "screenshot"
    q.answer = AsyncMock()
    status_msg = MagicMock()
    status_msg.delete = AsyncMock()
    up.effective_message.reply_text = AsyncMock(return_value=status_msg)
    up.effective_message.reply_photo = AsyncMock()

    ctx = MagicMock()
    asyncio.run(bot._h_callback(up, ctx))

    q.answer.assert_awaited_once()
    up.effective_message.reply_photo.assert_awaited_once()


def test_h_callback_decide_deny_retries_on_transient_connect_error():
    import telegram.error
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "decide:deny:req_456"
    # First attempt raises NetworkError(httpx.ConnectError), second succeeds
    q.edit_message_text = AsyncMock(side_effect=[
        telegram.error.NetworkError("httpx.ConnectError: [Errno 111] Connection refused"),
        None,
    ])
    q.answer = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    mock_ctl.decide_request.assert_called_once_with("req_456", False, extra={"azione": "deny"})
    assert q.edit_message_text.await_count == 2
    # Verify that the final successful call was the intended user message, NOT "Errore: httpx.ConnectError:"
    last_call_text = q.edit_message_text.call_args[0][0]
    assert "Richiesta rifiutata" in last_call_text
    assert "Errore: httpx" not in last_call_text


def test_h_callback_decide_deny_permanent_network_error_never_shows_error_text():
    import telegram.error
    bot = TelegramBot.__new__(TelegramBot)
    bot.chat_ids = ["12345"]
    mock_ctl = MagicMock()
    bot.controller = mock_ctl

    up = MagicMock()
    up.effective_chat.id = 12345
    q = up.callback_query
    q.data = "decide:deny:req_789"
    q.edit_message_text = AsyncMock(
        side_effect=telegram.error.NetworkError("httpx.ConnectError: [Errno 111] Connection refused")
    )
    q.answer = AsyncMock()

    asyncio.run(bot._h_callback(up, MagicMock()))

    mock_ctl.decide_request.assert_called_once_with("req_789", False, extra={"azione": "deny"})
    # It must never edit the message to display raw technical connect error
    for call in q.edit_message_text.call_args_list:
        call_text = call[0][0]
        assert "Errore: httpx" not in call_text


def test_safe_edit_message_text_retries_and_handles_bad_request():
    import telegram.error
    bot = TelegramBot.__new__(TelegramBot)
    q = MagicMock()

    # 1. Successful on 2nd retry after NetworkError
    q.edit_message_text = AsyncMock(side_effect=[
        telegram.error.NetworkError("httpx.ConnectError"),
        "success"
    ])
    res = asyncio.run(bot._safe_edit_message_text(q, "test", retry_delay=0.01))
    assert res == "success"
    assert q.edit_message_text.await_count == 2

    # 2. BadRequest ("Message is not modified") is treated as harmless
    q.edit_message_text = AsyncMock(
        side_effect=telegram.error.BadRequest("Message is not modified: specified new message content and reply markup are exactly the same")
    )
    res = asyncio.run(bot._safe_edit_message_text(q, "test", retry_delay=0.01))
    assert res is None

    # 3. Permanent NetworkError exhausts retries gracefully without unhandled exception
    q.edit_message_text = AsyncMock(
        side_effect=telegram.error.NetworkError("httpx.ConnectError")
    )
    res = asyncio.run(bot._safe_edit_message_text(q, "test", max_retries=2, retry_delay=0.01))
    assert res is None
    assert q.edit_message_text.await_count == 2


def test_create_application_builder_configures_timeouts():
    bot = TelegramBot("123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", "12345")
    builder = bot._create_application_builder()
    app = builder.build()
    req = app.bot.request
    assert req._client_kwargs["limits"].max_connections >= 8
    assert req._client_kwargs["timeout"].connect >= 10.0
    assert req._client_kwargs["timeout"].read >= 10.0
