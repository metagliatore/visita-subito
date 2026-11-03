"""Orchestrator: keeps session alive and polls booking flows.

Can run as 2 separate processes (bot and poller) or in simplified single-process
mode with the bot running in a thread.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from core.browser import Browser, BrowserSettings
from core.config import Config, env_token
from core import selectors
from core.session import SessionManager
from flows.base import Flow
from flows.new_booking import NewBookingFlow
from flows.reschedule import RescheduleFlow
from services.approval import ApprovalQueue
from services.operating_hours import OperatingHours
from services.ricette import apri_tab_ricette, parse_ricette
from services.telegram_bot import TelegramBot
from state.store import Store

log = logging.getLogger(__name__)

FLOW_TYPES = {"new": NewBookingFlow, "reschedule": RescheduleFlow}


def _decode_pdf_payload(raw_val) -> bytes | None:
    """Decode a base64 / data-URL string and verify it holds a PDF payload."""
    import base64

    if not isinstance(raw_val, str) or not raw_val.strip():
        return None
    payload = raw_val.strip()
    if "," in payload and payload.lower().startswith("data:"):
        payload = payload.split(",", 1)[1]
    try:
        decoded = base64.b64decode(payload, validate=False)
    except Exception:  # noqa: BLE001
        return None
    idx = decoded[:64].find(b"%PDF")
    if idx == -1:
        return None
    return decoded[idx:]


class Controller:
    def __init__(self, cfg: Config, bot):
        self.cfg = cfg
        self.operating_hours = OperatingHours.from_env()
        self.bot = bot
        self.ui = bot
        bot.controller = self

        br = cfg.settings.get("browser", {})
        self.browser = Browser(BrowserSettings(
            binary_path=env_token("CHROME_BIN", br.get("binary_path", "")),
            headless=br.get("headless", True),
            window_size=tuple(br.get("window_size", [1280, 900])),
            timeouts=cfg.settings.get("timeouts", {}),
        ))

        s = cfg.settings.get("session", {})
        self.sess = SessionManager(self.browser, Path_like(s.get("cookie_files", "data/cookies")))
        # login notifications (Telegram alerts) pass through the bot
        self.sess.on_notify = lambda msg: self.bot.notify(msg)
        self.sess.on_auth_fallback = lambda: self.bot.ask_auth_fallback()
        self.sess.on_otp_prompt = lambda prompt="": self.bot.ask_otp(prompt)

        a = cfg.settings.get("approval", {})
        # decision wait timeout on TG: override via env APPROVAL_TIMEOUT_SECONDS
        import os as _os
        try:
            timeout_seconds = int(_os.environ.get(
                "APPROVAL_TIMEOUT_SECONDS", a.get("timeout_seconds", 600)))
        except Exception:  # noqa: BLE001
            timeout_seconds = a.get("timeout_seconds", 600)
        self.queue = ApprovalQueue(
            Path_like("data/approval.json"),
            timeout_seconds=timeout_seconds,
            discard_on_timeout=a.get("discard_on_timeout", True),
        )
        self.store = Store(Path_like("data/state.json"))

        self._flows = []
        self._stop = threading.Event()
        self._force = threading.Event()
        self._login_lock = threading.Lock()
        self._browser_lock = threading.RLock()
        from core.auth import AuthConfig, get_auth_provider
        self.auth_config = AuthConfig.from_settings_and_env(cfg.settings)
        self.auth_provider = get_auth_provider(self.auth_config)
        self._build_flows()
        # --- login retries ---
        self.login_retries = 0
        self.login_bloccato = False
        self.login_in_corso = False
        self.polling_in_corso = False
        try:
            self.max_login_retries = int(os.environ.get("MAX_LOGIN_RETRIES", "3"))
        except Exception:  # noqa: BLE001
            self.max_login_retries = 3
        # --- polling pause state ---
        self.paused = bool(self.store.get_preferenze().get("polling_paused", False))

    def _build_flows(self):
        self._flows = []
        # Deduplication: monitors in dynamic store take precedence over static config
        monitors_dict = {m["id"]: m for m in self.cfg.active_monitors if m.get("enabled", True)}
        for m in self.store.get_monitors():
            monitors_dict[m["id"]] = m

        for m in monitors_dict.values():
            if self.store.is_disabled(m["id"]):
                continue
            # if prescription has already been booked or is of type reschedule, use RescheduleFlow
            is_reschedule = self.store.is_prenotato(m["id"]) or m.get("type") == "reschedule"
            if is_reschedule:
                cls = RescheduleFlow
                # If an active reschedule monitor stayed in 'done' state, rearm to 'idle'
                if self.store.get_action(m["id"]) == "done":
                    log.info("[%s] Riarmo monitor reschedule all'avvio: stato da done a idle", m["id"])
                    self.store.mark_action(m["id"], "idle", "riarmo all'avvio")
            else:
                cls = FLOW_TYPES.get(m.get("type", "new"), NewBookingFlow)
            self._flows.append(cls(m, self.browser, self.queue, self.bot, self.store))

        if not self._flows and getattr(self, "paused", False) is True:
            log.info("Nessun monitor configurato all'avvio: reset automatico della pausa")
            self.resume()

    # ---- Bot API ----
    def assicura_sessione_attiva(self, force_login: bool = False, reset_blocchi: bool = True) -> bool:
        """Ensure authenticated session before commands that touch the portal.

        Returns True if authenticated (or after new login).
        """
        driver = self.ensure_session(force_login=force_login, reset_blocchi=reset_blocchi)
        return driver is not None and self.sess.session_valid

    def get_appuntamenti(self) -> list | None:
        """Read existing appointments from 'I miei appuntamenti' section.

        Returns a list of dicts with all card fields:
          codice, prestazione, data_ora, azienda, presentarsi_in, comune
        or None if login fails.
        """
        import re
        import time
        from selenium.webdriver.common.by import By
        if not self.assicura_sessione_attiva():
            return None
        lock = getattr(self, "_browser_lock", None) or threading.RLock()
        lock.acquire()
        try:
            driver = self.browser.start()
            # ALWAYS navigate to prenotaonline/riservata (SPA home state)
            driver.get("https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata")
            time.sleep(4)
            if not self.sess.is_autenticato(driver):
                log.warning("get_appuntamenti: sessione non valida o reindirizzata al login")
                self.sess.session_valid = False
                return None
            # Click Gestisci Prenotazioni -> 'I miei appuntamenti'
            try:
                el = driver.find_element(By.CSS_SELECTOR, "a[ng-click*='clickGestisciAppuntamenti']")
                driver.execute_script("arguments[0].click();", el)
                time.sleep(3)
            except Exception as e:  # noqa: BLE001
                log.warning("get_appuntamenti: click Gestisci: %s", e)
            # Close optional info modal and switch to 'I miei appuntamenti' tab
            try:
                driver.execute_script(
                    "var b=document.querySelector('button[ng-click*=messaggiCtrl]');if(b)b.click();"
                    "var tab=document.querySelector(\"a[ng-click*='typeTabAppuntamenti']\")||"
                    "document.querySelector(\"a[aria_controls='i_tuoi_appuntamenti']\");"
                    "if(tab&&tab.parentElement&&!tab.parentElement.classList.contains('active'))tab.click();"
                )
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3)
            self._dump_pagina_per_debug("appuntamenti", driver)
            html = driver.page_source

            CARD_START = re.compile(r"<li[^>]*app-unificato[^>]*>", re.I)
            FIELD_PAIR = re.compile(
                r"<div[^>]*appuntamento-prenotato-field-title[^>]*>\s*<span>([^<]*)</span>\s*</div>\s*"
                r"<div[^>]*appuntamento-prenotato-field-value[^>]*>\s*<span[^>]*>([^<]*)</span>",
                re.S)
            LI_VAL = re.compile(r"<li[^>]*>([^<]+)</li>", re.I)

            def _valori(card, attr):
                m = re.search(r"<ul[^>]*valori=\"%s\"[^>]*>(.*?)</ul>" % re.escape(attr),
                              card, re.S)
                if not m:
                    return []
                out = []
                for lm in LI_VAL.finditer(m.group(1)):
                    v = lm.group(1).strip()
                    if not v:
                        continue
                    low = v.lower()
                    if "vedi tutte" in low or "chiudi" in low:
                        continue
                    out.append(v)
                return out

            def _campi(card):
                campi = {}
                for m in FIELD_PAIR.finditer(card):
                    label = re.sub(r"[\s:]+$", "", m.group(1)).strip()
                    val = m.group(2).strip()
                    if label and val:
                        campi[label] = val
                return campi

            starts = [m.start() for m in CARD_START.finditer(html)]
            out = []
            for idx, s in enumerate(starts):
                e = starts[idx + 1] if idx + 1 < len(starts) else min(len(html), s + 80000)
                card = html[s:e]
                campi = _campi(card)
                pres = _valori(card, "appuntamentoUnificatoCtrl.prestazioni")
                cod = _valori(card, "appuntamentoUnificatoCtrl.codici_prenotazione")
                prestazione = ", ".join(pres)[:80]
                entry = {
                    "prestazione": prestazione,
                    "data_ora": campi.get("Data e ora", ""),
                    "codice": cod[0] if cod else "",
                    "azienda": campi.get("Azienda", ""),
                    "presentarsi_in": campi.get("Presentarsi in", ""),
                    "comune": campi.get("Comune", ""),
                    "indirizzo": campi.get("Indirizzo", ""),
                    "cap": campi.get("CAP", ""),
                }
                if not (entry["codice"] or entry["data_ora"] or prestazione):
                    continue  # card vuota/placeholder non renderizzata
                out.append(entry)
            return out
        finally:
            lock.release()

    def _dump_pagina_per_debug(self, name, driver):
        """Save a dump of current page for debugging."""
        from core.debug import salva_debug_dump
        return salva_debug_dump(driver, tag=name)

    def cattura_screenshot(self, tag: str = "richiesta_utente", prefix: str = "tg") -> dict:
        """Cattura uno screenshot istantaneo del portale con priorità, senza interrompere i flussi in corso.

        Se il browser è attivo, esegue l'acquisizione con priorità:
          - Prova ad acquisire il lock per brevissimo tempo (0.5s);
          - Se il lock è occupato da un flusso in corso (ricerca/polling/login),
            esegue la cattura direttamente dal driver (operazione read-only a livello di framebuffer),
            garantendo la priorità della risposta e preservando inalterato lo stato della pagina e del flusso.
        Se il browser non è ancora avviato, acquisisce il lock, lo avvia navigando al portale ed effettua lo scatto.

        Returns:
            dict con chiavi:
              - 'ok': bool
              - 'png_path': str
              - 'html_path': Optional[str]
              - 'url': str
              - 'title': str
              - 'stato': str
              - 'timestamp': str
              - 'in_corso': bool
              - 'error': Optional[str]
        """
        from datetime import datetime
        from core.debug import get_debug_dir

        dump_dir = get_debug_dir()
        ts_file = datetime.now().strftime("%Y%m%d_%H%M%S")
        ts_readable = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        ref_id = f"{ts_file}_{prefix}_{tag}"
        png_file = dump_dir / f"{ref_id}.png"

        driver = getattr(self.browser, "driver", None)
        is_alive = False
        if driver is not None:
            try:
                is_alive = self.browser.is_alive()
            except Exception:
                is_alive = False

        # Caso 1: Browser non avviato o non responsivo
        if not is_alive:
            lock = getattr(self, "_browser_lock", None) or threading.RLock()
            acquired = False
            try:
                acquired = lock.acquire(timeout=10.0)
            except Exception:
                acquired = False

            if not acquired:
                return {"ok": False, "error": "Browser non avviato e lock occupato"}

            try:
                driver = self.browser.start()
                max_idle = self.cfg.settings.get("session", {}).get("max_idle_seconds", 21600)
                if getattr(self.sess, "session_valid", False) and not self.sess.needs_login() and not self.sess.is_expired(max_idle):
                    driver.get("https://www.fascicolosanitario.regione.lombardia.it")
                    time.sleep(1.5)
                    self.sess.load_cookies(driver)
                    driver.get("https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata")
                else:
                    driver.get("https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata")
                time.sleep(3)

                driver.save_screenshot(str(png_file))
                url = getattr(driver, "current_url", "") or ""
                title = getattr(driver, "title", "") or ""

                html_path = None
                try:
                    html_file = dump_dir / f"{ref_id}.html"
                    src = getattr(driver, "page_source", "")
                    if src:
                        html_file.write_text(str(src), encoding="utf-8")
                        html_path = str(html_file)
                except Exception:
                    pass

                return {
                    "ok": True,
                    "png_path": str(png_file),
                    "html_path": html_path,
                    "url": url,
                    "title": title,
                    "stato": "Browser avviato su richiesta (idle)",
                    "timestamp": ts_readable,
                    "in_corso": False,
                }
            except Exception as e:
                log.warning("cattura_screenshot fallita all'avvio browser: %s", e)
                return {"ok": False, "error": f"Errore avvio browser o screenshot: {e}"}
            finally:
                if acquired:
                    lock.release()

        # Caso 2: Browser attivo
        stato_parts = []
        in_corso = False
        if getattr(self, "login_in_corso", False):
            stato_parts.append("Autenticazione in corso")
            in_corso = True
        elif getattr(self, "polling_in_corso", False):
            stato_parts.append("Ricerca disponibilità in corso")
            in_corso = True
        elif getattr(self, "paused", False):
            stato_parts.append("Monitoraggio in pausa")
        elif getattr(self.sess, "session_valid", False):
            stato_parts.append("Sessione attiva (idle)")
        else:
            stato_parts.append("In attesa")

        active_mids = [
            f.mid for f in getattr(self, "_flows", [])
            if hasattr(self, "store") and hasattr(self.store, "get_action") and self.store.get_action(f.mid) in ("polling", "executing")
        ]
        if active_mids:
            stato_parts.append(f"Monitor: {', '.join(active_mids)}")

        stato = " · ".join(stato_parts)

        lock = getattr(self, "_browser_lock", None) or threading.RLock()
        acquired = False
        try:
            acquired = lock.acquire(timeout=0.5)
        except Exception:
            acquired = False

        try:
            successo = False
            last_err = None
            for attempt in range(2):
                try:
                    driver.save_screenshot(str(png_file))
                    successo = True
                    break
                except Exception as e_shot:
                    last_err = e_shot
                    log.debug("cattura_screenshot tentativo %d fallito: %s", attempt + 1, e_shot)
                    time.sleep(0.3)

            if not successo:
                log.warning("cattura_screenshot fallita: %s", last_err)
                return {"ok": False, "error": f"Impossibile salvare lo screenshot: {last_err}"}

            try:
                url = getattr(driver, "current_url", "") or ""
            except Exception:
                url = ""
            try:
                title = getattr(driver, "title", "") or ""
            except Exception:
                title = ""

            html_path = None
            try:
                html_file = dump_dir / f"{ref_id}.html"
                src = getattr(driver, "page_source", "")
                if src:
                    html_file.write_text(str(src), encoding="utf-8")
                    html_path = str(html_file)
            except Exception as e_html:
                log.debug("Salvataggio HTML dump per screenshot fallito: %s", e_html)

            log.info("Screenshot del portale acquisito: %s (url=%s, priorità=%s)", png_file, url, not acquired)
            return {
                "ok": True,
                "png_path": str(png_file),
                "html_path": html_path,
                "url": url,
                "title": title,
                "stato": stato,
                "timestamp": ts_readable,
                "in_corso": in_corso,
            }
        finally:
            if acquired:
                lock.release()

    def _open_ricette_tab_with_relogin(self):
        """Open PrenotaOnline 'Le mie ricette' tab, retrying login once if redirected.

        Caller must hold `_browser_lock` (or call after `assicura_sessione_attiva`).
        Returns active webdriver on success, or None if login/auth fails.
        """
        driver = self.browser.start()
        ok = apri_tab_ricette(driver, is_auth_fn=self.sess.is_autenticato)
        if not ok:
            log.warning("ricette: sessione non valida o reindirizzata al login, tento re-login")
            self.sess.session_valid = False
            if not self.assicura_sessione_attiva(force_login=True):
                return None
            driver = self.browser.start()
            if not apri_tab_ricette(driver, is_auth_fn=self.sess.is_autenticato):
                log.warning("ricette: sessione ancora non valida dopo re-login")
                self.sess.session_valid = False
                return None
        return driver

    def get_ricette(self) -> list | None:
        """Read Prescriptions tab in PrenotaOnline and return classified cards.

        Shows active/bookable prescriptions and non-automatable prescriptions,
        or None if login fails.
        """
        if not self.assicura_sessione_attiva():
            return None
        lock = getattr(self, "_browser_lock", None) or threading.RLock()
        lock.acquire()
        try:
            driver = self._open_ricette_tab_with_relogin()
            if driver is None:
                return None
            try:
                from pathlib import Path
                Path("data/study").mkdir(parents=True, exist_ok=True)
                with open("data/study/ricette_live.html", "w", encoding="utf-8") as f:
                    f.write(driver.page_source)
            except Exception:  # noqa: BLE001
                pass
            html = driver.page_source
            return parse_ricette(html)
        finally:
            lock.release()

    def download_ricetta(self, ricetta: dict, out_dir: str = "data/ricette"):
        """Download official prescription PDF from FSE document detail page.

        Follows `/web/areaprivata/documenti/dettaglio/<codice>?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1`,
        triggers the UI download (capturing the Blob or Chrome `.pdf` file),
        and falls back to `/api/consulta/stampa/promemoria` on the FSE origin.
        Returns the saved Path on success, or None if unavailable/failed.
        """
        import re as _re
        import shutil
        from pathlib import Path

        if not self.assicura_sessione_attiva():
            return None

        codice = (ricetta.get("codice") or ricetta.get("nre") or "").strip()
        link_dl = (ricetta.get("link_download") or "").strip()
        if not codice and link_dl:
            m_id = _re.search(r"dettaglio[:/]([A-Za-z0-9_\-]+)", link_dl)
            if m_id:
                codice = m_id.group(1)

        cod_clean = _re.sub(r"[^A-Za-z0-9]", "", codice)
        safe_cod = _re.sub(r"[^A-Za-z0-9_\-]", "_", codice or cod_clean or "ricetta").strip("_") or "ricetta"
        if not cod_clean:
            log.warning("download_ricetta: codice ricetta mancante")
            return None

        def _is_fse_auth(drv) -> bool:
            url = (getattr(drv, "current_url", "") or "").split("?")[0].lower()
            if not url or "about:blank" in url:
                return False
            if any(k in url for k in ("idpcwrapper", "identity.", "/login", "/sso", "/public/")):
                return False
            return "/web/areaprivata/" in url

        if link_dl.startswith("https://www.fascicolosanitario.regione.lombardia.it/web/areaprivata/documenti/dettaglio/"):
            detail_url = link_dl
        else:
            detail_url = selectors.FSE_DOCUMENTI["dettaglio_url_template"].format(codice=cod_clean)

        lock = getattr(self, "_browser_lock", None) or threading.RLock()
        lock.acquire()
        dl_tmp = None
        try:
            driver = self.browser.start()
            driver.get(detail_url)
            for _ in range(10):
                if _is_fse_auth(driver):
                    break
                cur = (getattr(driver, "current_url", "") or "").lower()
                if any(k in cur for k in ("idpcwrapper", "identity.", "/login", "/sso", "/public/")):
                    break
                time.sleep(0.5)

            if not _is_fse_auth(driver):
                log.info("download_ricetta: sessione FSE non autenticata su /web/areaprivata (%s), tento re-login...", getattr(driver, "current_url", ""))
                if not self.assicura_sessione_attiva(force_login=True):
                    return None
                driver = self.browser.start()
                driver.get(detail_url)
                for _ in range(10):
                    if _is_fse_auth(driver):
                        break
                    time.sleep(0.5)

            if not _is_fse_auth(driver):
                log.warning("download_ricetta: impossibile aprire dettaglio FSE per %s (%s)", codice, getattr(driver, "current_url", ""))
                return None

            dl_tmp = Path(out_dir) / f".tmp_dl_{safe_cod}_{int(time.time() * 1000)}"
            dl_tmp.mkdir(parents=True, exist_ok=True)
            try:
                driver.execute_cdp_cmd(
                    "Page.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": str(dl_tmp.resolve())},
                )
            except Exception:  # noqa: BLE001
                pass

            # Wait for FSE detail page download button or unavailable error state
            ui_ready = False
            for _ in range(40):
                state = driver.execute_script(
                    "var btn = document.querySelector('button.dettaglio-documento__link-download');"
                    "if (btn && !btn.disabled && btn.offsetParent !== null) return 'ready';"
                    "var err = document.querySelector('app-service-unavailable-inline-state');"
                    "if (err && err.offsetParent !== null) return 'err';"
                    "return '';"
                )
                if state == "ready":
                    ui_ready = True
                    break
                if state == "err":
                    log.debug("download_ricetta: anteprima FSE segnala stato non disponibile per %s, tento API diretta", codice)
                    break
                time.sleep(0.5)

            raw_bytes = None

            if ui_ready:
                # Hook URL.createObjectURL so Angular's blob download captures PDF bytes in memory too
                clicked_btn = driver.execute_script(
                    "if (!window.__vsPdfHooked) {"
                    "  window.__vsPdfHooked = true;"
                    "  window.__vsOrigCreateObjectURL = URL.createObjectURL.bind(URL);"
                    "  URL.createObjectURL = function(obj) {"
                    "    try {"
                    "      if (obj instanceof Blob && (!obj.type || /pdf|octet/i.test(obj.type))) {"
                    "        var fr = new FileReader();"
                    "        fr.onloadend = function() { if (fr.result) window.__vsPdfB64 = fr.result; };"
                    "        fr.readAsDataURL(obj);"
                    "      }"
                    "    } catch (e) {}"
                    "    return window.__vsOrigCreateObjectURL(obj);"
                    "  };"
                    "}"
                    "window.__vsPdfB64 = null;"
                    "var b = document.querySelector('button.dettaglio-documento__link-download');"
                    "if (!b || b.disabled) return false;"
                    "b.scrollIntoView({block:'center'});"
                    "b.click();"
                    "return true;"
                )

                if clicked_btn:
                    confirmed = False
                    for _ in range(24):
                        confirmed = bool(driver.execute_script(
                            "var dlg = document.querySelector('app-documenti-download-confirm-dialog');"
                            "if (!dlg) return false;"
                            "var btn = dlg.querySelector('.documenti-download-confirm-dialog__actions button:not(.documenti-download-confirm-dialog__cancel)');"
                            "if (!btn) {"
                            "  var all = dlg.querySelectorAll('.documenti-download-confirm-dialog__actions button');"
                            "  btn = all.length ? all[all.length - 1] : null;"
                            "}"
                            "if (!btn || btn.disabled) return false;"
                            "btn.click();"
                            "return true;"
                        ))
                        if confirmed:
                            break
                        time.sleep(0.25)

                    if confirmed:
                        for _ in range(50):
                            captured = driver.execute_script("return window.__vsPdfB64 || null;")
                            raw_bytes = _decode_pdf_payload(captured)
                            if raw_bytes:
                                break
                            pdf_files = sorted(dl_tmp.glob("*.pdf"))
                            if pdf_files and not list(dl_tmp.glob("*.crdownload")):
                                data = pdf_files[0].read_bytes()
                                idx = data[:64].find(b"%PDF")
                                if idx != -1:
                                    raw_bytes = data[idx:]
                                    break
                            time.sleep(0.3)

            if not raw_bytes:
                # Fallback: call FSE stampa/promemoria API directly on authenticated origin
                try:
                    api_res = driver.execute_async_script(
                        "var cb = arguments[arguments.length - 1];"
                        "var apiUrl = arguments[0], cod = arguments[1];"
                        "var keys = ['pdfBase64', 'pdf', 'base64', 'fileBase64', 'contenuto', 'file'];"
                        "var containers = ['data', 'payload', 'response', 'documento'];"
                        "var pick = function(obj) {"
                        "  if (typeof obj === 'string') return obj.trim() || null;"
                        "  if (!obj || typeof obj !== 'object') return null;"
                        "  for (var i = 0; i < keys.length; i++) {"
                        "    if (typeof obj[keys[i]] === 'string' && obj[keys[i]].trim()) return obj[keys[i]].trim();"
                        "  }"
                        "  for (var j = 0; j < containers.length; j++) {"
                        "    var sub = pick(obj[containers[j]]);"
                        "    if (sub) return sub;"
                        "  }"
                        "  return null;"
                        "};"
                        "fetch(apiUrl, {"
                        "  method: 'POST',"
                        "  credentials: 'include',"
                        "  headers: {'Content-Type': 'application/json', 'Accept': 'application/json, application/pdf'},"
                        "  body: JSON.stringify({numeroRicettaElettronica: cod})"
                        "}).then(function(r) {"
                        "  if (!r.ok) { cb(null); return; }"
                        "  var ct = (r.headers.get('content-type') || '').toLowerCase();"
                        "  if (ct.indexOf('application/pdf') > -1) {"
                        "    return r.blob().then(function(blob) {"
                        "      var fr = new FileReader();"
                        "      fr.onloadend = function() { cb(fr.result || null); };"
                        "      fr.onerror = function() { cb(null); };"
                        "      fr.readAsDataURL(blob);"
                        "    });"
                        "  }"
                        "  return r.json().then(function(j) { cb(pick(j)); }).catch(function() { cb(null); });"
                        "}).catch(function() { cb(null); });",
                        selectors.FSE_DOCUMENTI["stampa_promemoria_api"],
                        cod_clean,
                    )
                    raw_bytes = _decode_pdf_payload(api_res)
                except Exception as e:  # noqa: BLE001
                    log.debug("download_ricetta: fallback API stampa/promemoria fallito: %s", e)

            if not raw_bytes:
                log.warning("download_ricetta: impossibile scaricare PDF ufficiale FSE per %s", codice)
                return None

            dest_dir = Path(out_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"ricetta_{safe_cod}.pdf"
            dest.write_bytes(raw_bytes)
            log.info("Ricetta PDF salvata su %s (%d bytes)", dest, len(raw_bytes))
            return dest
        finally:
            if dl_tmp is not None:
                shutil.rmtree(dl_tmp, ignore_errors=True)
            lock.release()

    def decide_request(self, req_id: str, approved: bool, extra: dict = None):
        self.queue.decide(req_id, approved, extra)

    def force_poll(self):
        """Forced poll requested by user (/poll): wakes the loop and marks
        cycle as MANUAL (end-of-cycle "no availability" notifications are sent
        only in this case)."""
        self._poll_manual = True
        self._force.set()

    def pause(self) -> bool:
        """Pause automatic polling."""
        self.paused = True
        self.store.set_preferenza("polling_paused", True)
        log.info("Polling automatico messo IN PAUSA")
        return True

    def resume(self) -> bool:
        """Resume automatic polling."""
        self.paused = False
        self.store.set_preferenza("polling_paused", False)
        log.info("Polling automatico RIPRESO")
        self._force.set()
        return True

    def toggle_pause(self) -> bool:
        """Toggle pause state. Returns True if now paused, False if active."""
        if getattr(self, "paused", False):
            self.resume()
            return False
        else:
            self.pause()
            return True

    # ---- Configuration API (for the bot) ----
    def lista_province(self) -> list:
        """Selectable provinces (from portal dropdown)."""
        return selectors.PRENOTAONLINE["province"]

    def set_provincia_default(self, provincia: str) -> bool:
        """Set default province for new monitors (persisted in store)."""
        if provincia not in self.lista_province():
            return False
        self.store.set_preferenza("provincia_default", provincia)
        return True

    def set_data_dal_default(self, data_dal: str) -> bool:
        """Set default minimum 'starting from' date."""
        import re
        if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", data_dal or ""):
            return False
        self.store.set_preferenza("data_dal", data_dal)
        return True

    def aggiungi_monitor(self, tipo: str, descrizione: str, nre: str = "", criteri: dict = None, data_ricetta: str = "", data_attuale: str = "") -> str:
        """Add dynamic monitor (new booking or reschedule).

        Returns created monitor ID, or '' on failure.
        `nre` is prescription code: used by flow to target the exact card.
        """
        if tipo not in FLOW_TYPES:
            return ""
        crit = dict(self.criteri_default())
        crit.update(criteri or {})
        # Human-readable ID: type + recipe keyword + sequence number
        import re as _re
        parola = _re.sub(r"[^A-Za-z0-9]+", "-", (descrizione or "").strip())[:28].strip("-")
        if not parola:
            parola = tipo
        prog = len(self.store.get_monitors()) + 1
        mid = f"{tipo}-{parola}-{prog}"
        data_att = data_attuale or (crit.get("data_a", "") if tipo == "reschedule" else "")
        monitor = {"id": mid, "type": tipo, "enabled": True,
                    "ricetta": descrizione, "nre": nre or "", "criteri": crit,
                    "data_ricetta": data_ricetta or ""}
        if data_att and (tipo == "reschedule" or data_attuale):
            monitor["data_attuale"] = data_att
            crit["data_attuale"] = data_att
        self.store.add_monitor(monitor)
        self.store.mark_action(mid, "idle", "monitor creato")
        if tipo == "reschedule" and data_att:
            self.store.record_prenotazione(mid, nre, data_att, {"prestazione": descrizione})
            self.store.mark_action(mid, "idle", "monitor reschedule pronto")
        self._flows.append(FLOW_TYPES[tipo](monitor, self.browser, self.queue, self.bot, self.store))

        # If monitoring was paused, starting a new monitor automatically resets pause
        if getattr(self, "paused", False) is True:
            log.info("Avviato nuovo monitor: reset automatico della pausa del polling")
            self.resume()

        return mid

    def rimuovi_monitor(self, monitor_id: str) -> bool:
        """Remove a monitor (dynamic or static), stopping active flows."""
        self.store.remove_monitor(monitor_id)
        self._flows = [f for f in self._flows if f.mid != monitor_id]
        if not self._flows and getattr(self, "paused", False) is True:
            log.info("Nessun monitor rimasto attivo: reset automatico della pausa")
            self.resume()
        return True

    def converti_in_reschedule(self, monitor_id: str) -> bool:
        """Convert monitor from new booking to reschedule, or update reference date."""
        pren = self.store.get_prenotazione(monitor_id)
        codice = pren.get("codice") or ""
        data_ora = pren.get("data_ora") or ""

        # Find configured monitor
        mon = next((m for m in self.store.get_monitors() if m.get("id") == monitor_id), None)
        if mon is None:
            mon = next((m for m in self.cfg.active_monitors if m.get("id") == monitor_id), None)
            if mon is not None:
                mon = dict(mon)

        is_already_reschedule = (mon is not None and mon.get("type") == "reschedule")

        if not self.store.is_prenotato(monitor_id) and not data_ora and not is_already_reschedule:
            log.warning("[%s] Impossibile convertire in reschedule: nessuna prenotazione registrata nello store", monitor_id)
            return False

        if mon is None:
            info = pren.get("info", {})
            mon = {
                "id": monitor_id,
                "enabled": True,
                "ricetta": info.get("prestazione", monitor_id),
                "criteri": self.criteri_default(),
            }

        if not data_ora and is_already_reschedule:
            data_ora = mon.get("data_attuale") or (mon.get("criteri", {}) or {}).get("data_a", "")
            if not codice:
                codice = mon.get("nre") or mon.get("codice_appuntamento") or ""
            if data_ora:
                self.store.record_prenotazione(monitor_id, codice, data_ora, {"prestazione": mon.get("ricetta", monitor_id)})

        # Update to reschedule type
        mon["type"] = "reschedule"
        if codice:
            mon["codice_appuntamento"] = codice
        if data_ora:
            mon["data_attuale"] = data_ora
            mon.setdefault("criteri", {})["data_attuale"] = data_ora
            # If appointment has date, set data_a to current appointment date to search exclusively for earlier dates
            try:
                import re as _re
                from datetime import datetime as _dt
                m = _re.search(r"(\d{2}/\d{2}/\d{4})", data_ora)
                if m:
                    data_solo = m.group(1)
                    crit = mon.setdefault("criteri", {})
                    d_target = _dt.strptime(data_solo, "%d/%m/%Y").date()
                    if crit.get("data_a"):
                        try:
                            d_curr = _dt.strptime(crit["data_a"], "%d/%m/%Y").date()
                            if d_curr > d_target:
                                crit["data_a"] = data_solo
                        except Exception:
                            crit["data_a"] = data_solo
                    else:
                        crit["data_a"] = data_solo
            except Exception:  # noqa: BLE001
                pass

        # Persist in store
        self.store.add_monitor(mon)

        # Reset action_state to idle to allow future searches
        self.store.mark_action(monitor_id, "idle", f"convertito a reschedule (data {data_ora})")

        # Recreate corresponding flow in self._flows
        self._flows = [f for f in self._flows if f.mid != monitor_id]
        self._flows.append(RescheduleFlow(mon, self.browser, self.queue, self.bot, self.store))
        if getattr(self, "paused", False) is True:
            log.info("[%s] Monitor convertito in reschedule: reset automatico della pausa del polling", monitor_id)
            self.resume()
        log.info("[%s] Monitor convertito a RescheduleFlow (data_attuale=%s)", monitor_id, data_ora)
        return True

    def monitors_attivi(self) -> list:
        """Return active monitors (from store) that are not disabled."""
        return [m for m in self.store.get_monitors() if not self.store.is_disabled(m.get("id", ""))]

    def get_blacklist(self, monitor_id: str) -> list[dict]:
        """Return blacklist entries for the specified monitor."""
        return self.store.get_blacklist(monitor_id)

    def get_blacklist_dates(self, monitor_id: str) -> set[str]:
        """Return blacklisted entire days (DD/MM/YYYY) for the specified monitor."""
        return self.store.get_blacklist_dates(monitor_id)

    def rimuovi_da_blacklist(self, monitor_id: str, entry_id: str) -> dict | None:
        """Remove an entry from blacklist allowing the bot to repropose it."""
        return self.store.remove_blacklist_entry(monitor_id, entry_id)

    def svuota_blacklist(self, monitor_id: str) -> int:
        """Clear entire blacklist for a monitor."""
        return self.store.clear_blacklist(monitor_id)

    def criteri_default(self) -> dict:
        prefs = self.store.get_preferenze()
        return {
            "province": [prefs.get("provincia_default", "MILANO CITTA'")],
            "data_dal": prefs.get("data_dal", ""),
            "data_a": prefs.get("data_a", ""),
            "giorni": [], "escludi_giorni": [], "fascia": "",
        }

    @staticmethod
    def _nome_leggibile(monitor) -> str:
        """Human-readable name: uses prescription/description and type."""
        import re as _re
        # extract description (cleaned)
        desc = ""
        for key in ("ricetta", "descrizione"):
            v = (monitor.get(key) or "").strip() if isinstance(monitor, dict) else str(getattr(monitor, key, "") or "").strip()
            if v:
                desc = v
                break
        # strip suffixes like "= 1 --> see" (portal leftovers)
        desc = _re.sub(r"=\s*\d+.*", "", desc)          # removes "= 1 --> see..." (everything after =)
        desc = _re.sub(r"---*|&gt;|&lt;|-->", " ", desc)  # clean arrows and entities
        desc = _re.sub(r"\s*chiudi.*", "", desc, flags=_re.IGNORECASE)
        desc = _re.sub(r"\s*vedi tutte le.*", "", desc, flags=_re.IGNORECASE)
        desc = _re.sub(r"\s+", " ", desc).strip(" -")
        parola = _re.sub(r"[^A-Za-z0-9]+", "-", desc)[:30].strip("-")
        tipo = "spostamento" if (isinstance(monitor, dict) and monitor.get("type") == "reschedule") or (not isinstance(monitor, dict) and getattr(monitor, "type", "") == "reschedule") else "prenotazione"
        return f"{parola or 'monitor'} [{tipo}]"

    def status_text(self) -> str:
        tipo_nome = {"new": "nuova prenotazione", "reschedule": "appuntamento esistente"}
        lines = [f"🤖 Monitor attivi: {len(self._flows)}"]
        # authentication method
        auth_desc = getattr(self.auth_config, "describe", lambda: "SPID")() if hasattr(self, "auth_config") else "SPID"
        lines.append(f"🔑 Autenticazione: {auth_desc}")
        # session status
        if self.login_bloccato:
            sess = "⛔ Bloccata (raggiunti max tentativi falliti. Invia /poll o un comando per sbloccare)"
        elif getattr(self, "login_in_corso", False):
            sess = f"🔄 Login in corso ({auth_desc}) - segui le istruzioni"
        elif self.sess.is_expired(self.cfg.settings.get("session", {}).get("max_idle_seconds", 21600)):
            sess = "⚠️ Scaduta per inattività (sarà rinnovata al prossimo controllo)"
        elif self.sess.session_valid:
            sess = "✅ Attiva e autenticata"
        elif self.sess.needs_login():
            sess = "⚠️ Mai loggato (serve primo login)"
        else:
            sess = "❌ Non attiva / fallita (invia /poll per riautenticare)"
        lines.append(f"🔐 Stato sessione: {sess}")
        # next scheduled check
        if getattr(self, "paused", False):
            lines.append("⏱ Stato polling: ⏸️ IN PAUSA (nessun controllo automatico. Usa /resume o /pause per riattivare)")
        elif isinstance(getattr(self, "operating_hours", None), OperatingHours) and not self.operating_hours.is_active():
            lines.append(f"⏱ Stato polling: 🌙 fuori orario ({self.operating_hours.start:%H:%M}–{self.operating_hours.end:%H:%M}, {self.operating_hours.timezone.key})")
        elif getattr(self, "polling_in_corso", False):
            lines.append("⏱ Stato polling: 🔄 Controllo disponibilità in corso...")
        elif hasattr(self, "_next_poll_time"):
            rimanenti = int(self._next_poll_time - time.time())
            if rimanenti < 0:
                rimanenti = 0
            lines.append(f"⏱ Prossimo controllo tra: {rimanenti} s")
        else:
            lines.append("⏱ Prossimo controllo: non avviato")

        # Fast-track auto-booking status
        from services.deadline import is_autobook_enabled, get_autobook_min_days
        ab_on = is_autobook_enabled(self.cfg)
        ab_min = get_autobook_min_days(self.cfg)
        if ab_on:
            lines.append(f"⚡ Fast-Track Auto-Booking: ATTIVO (soglia minima >= {ab_min} giorni)")
        else:
            lines.append("⚡ Fast-Track Auto-Booking: disattivato (richiesta approvazione manuale)")

        # Commute calculation status
        from services.commute import get_commute_status_text
        lines.append(f"🧭 {get_commute_status_text(self.cfg.settings if hasattr(self.cfg, 'settings') else None)}")

        # Calendar synchronization status
        from services.calendar_sync import get_calendar_status_text
        lines.append(f"📅 {get_calendar_status_text(self.cfg.settings if hasattr(self.cfg, 'settings') else None)}")

        if not self._flows:
            lines.append("\nNessun monitor configurato. Usa /monitora per crearne uno.")
        for f in self._flows:
            # find corresponding monitor for human-readable name
            mon = next((m for m in self.store.get_monitors() if m.get("id") == f.mid), None)
            # unify data: dynamic monitors are dicts; static ones are dicts of prescription/type/criteria
            if mon is None:
                mon = {"ricetta": f.monitor.get("ricetta", ""), "criteri": f.monitor.get("criteri", {}), "type": f.type}
            nome = self._nome_leggibile(mon)
            stato = self.store.get_action(f.mid)
            if f.type == "reschedule":
                stato_txt = {
                    "idle": "in attesa di novità (anticipo)",
                    "done": "completato (spostato)",
                    "done_pending_choice": "spostato (in attesa scelta: ferma o prova ad anticipare)",
                    "prenotato": "in attesa di novità (anticipo)",
                    "pending": "in attesa conferma",
                }.get(stato, stato)
            else:
                stato_txt = {
                    "idle": "in attesa di novità",
                    "done": "completato (prenotato)",
                    "done_pending_choice": "prenotato (in attesa scelta: ferma o prova ad anticipare)",
                    "prenotato": "prenotato",
                    "pending": "in attesa conferma",
                }.get(stato, stato)
            crit = mon.get("criteri", {}) if isinstance(mon, dict) else {}
            riga = f"\n• {nome}"
            # real prescription (the "nome" line might be generic, e.g. 'monitor')
            ricetta = (mon.get("ricetta") or "").strip() if isinstance(mon, dict) else ""
            # strip portal leftovers from prescription text
            import re as _re
            ricetta = _re.sub(r"=\s*\d+.*", "", ricetta)
            ricetta = _re.sub(r"\s+chiudi.*", "", ricetta, flags=_re.IGNORECASE)
            ricetta = _re.sub(r"\s+vedi tutte le.*", "", ricetta, flags=_re.IGNORECASE)
            if ricetta:
                riga += f"\n  🩺 Ricetta: {ricetta}"
            nre = (mon.get("nre") or "").strip() if isinstance(mon, dict) else ""
            if nre:
                riga += f"\n  🔖 NRE: {nre}"
            riga += f"\n  Tipo: {tipo_nome.get(f.type, f.type)}"
            if f.type == "reschedule":
                d_att = (mon.get("data_attuale") or "").strip() if isinstance(mon, dict) else ""
                if not d_att and hasattr(f, "criteri"):
                    d_att = str(f.criteri.get("data_attuale", "")).strip()
                if d_att:
                    riga += f"\n  📌 Appuntamento attuale: {d_att}"
                    from services.deadline import check_reschedule_deadline, get_reschedule_min_working_days
                    min_days = get_reschedule_min_working_days(self.cfg, mon.get("criteri") if isinstance(mon, dict) else None)
                    if min_days > 0:
                        is_late, app_dt, dl_dt, _ = check_reschedule_deadline(d_att, min_working_days=min_days)
                        if dl_dt:
                            dl_str = dl_dt.strftime('%d/%m/%Y alle %H:%M')
                            if is_late:
                                riga += f"\n  ⚠️ Scaduto termine disdetta senza penale (era {dl_str})"
                            else:
                                riga += f"\n  ⏳ Limite disdetta/spostamento senza penale: {dl_str}"
            province = crit.get("province")
            if province:
                if isinstance(province, (list, tuple)):
                    riga += f"\n  📍 Province: {', '.join(p for p in province if p)}"
                else:
                    riga += f"\n  📍 Provincia: {province}"
            dal = crit.get("data_dal") or ""
            al = crit.get("data_a") or ""
            if dal or al:
                riga += f"\n  📅 Range: da {dal or 'oggi'} a {al or 'senza limite'}"
            fascia = crit.get("fascia") or crit.get("fasce_orarie")
            if fascia:
                from services.matcher import descrivi_fascia
                riga += f"\n  ⏰ Fascia: {descrivi_fascia(fascia)}"
            elif crit.get("ora_min") or crit.get("ora_max"):
                riga += f"\n  ⏰ Orario: da {crit.get('ora_min', '00:00')} a {crit.get('ora_max', '23:59')}"
            if province and isinstance(province, (list, tuple)) and len(province) > 1:
                strat = getattr(f, "search_strategy", "first_match")
                strat_lbl = "immediata (ferma al primo match)" if strat == "first_match" else "globale (miglior data tra tutte le province)"
                riga += f"\n  ⚡ Ricerca multi-provincia: {strat_lbl}"
            if "auto_book" in crit:
                v = crit["auto_book"]
                mon_ab = v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
                if mon_ab:
                    riga += "\n  ⚡ Auto-booking: abilitato per questo monitor"
                else:
                    riga += "\n  ⚡ Auto-booking: disabilitato per questo monitor"
            riga += f"\n  Stato: {stato_txt}"
            lines.append(riga)
        return "\n".join(lines)

    # ---- session bootstrap ----
    def ensure_session(self, force_login: bool = False, reset_blocchi: bool = False, automatic: bool = False):
        """Ensure an authenticated session.

        If cookies are insufficient or force_login=True, logs in with up to
        MAX_LOGIN_RETRIES attempts (default 3). If exceeded, stops automatic
        attempts and awaits a user command.
        """
        if reset_blocchi:
            self.login_bloccato = False
            self.login_retries = 0

        if self.login_bloccato:
            log.info("Login bloccato (max retry raggiunto): serve un comando per risvegliare")
            return None

        b_lock = getattr(self, "_browser_lock", None) or threading.RLock()
        l_lock = getattr(self, "_login_lock", None) or threading.Lock()
        with b_lock:
            with l_lock:
                if automatic and not self._in_operating_hours():
                    return None
                if self.login_bloccato:
                    return None
                try:
                    if hasattr(self.browser, "is_alive") and not self.browser.is_alive():
                        self.browser.stop()
                    driver = self.browser.start()
                    max_idle = self.cfg.settings.get("session", {}).get("max_idle_seconds", 21600)
                    if self.sess.is_expired(max_idle):
                        log.info("Sessione scaduta per inattività (max_idle=%ds) -> invalido sessione", max_idle)
                        self.sess.session_valid = False

                    if not force_login and self.sess.session_valid and self.sess.is_autenticato(driver):
                        log.info("Sessione già attiva: %s", driver.current_url[:60])
                        self.login_retries = 0
                        return driver

                    if not force_login and not self.sess.needs_login() and not self.sess.is_expired(max_idle) and self.sess.session_valid:
                        driver.get("https://www.fascicolosanitario.regione.lombardia.it")
                        time.sleep(2)
                        self.sess.load_cookies(driver)
                        driver.get("https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata")
                        time.sleep(3)
                        has_login_button = False
                        try:
                            from selenium.webdriver.common.by import By
                            btns = driver.find_elements(By.CSS_SELECTOR, "[spid-idp-button], a.button-spid, .pulsante-spid, button[ng-click*='login']")
                            has_login_button = bool(btns and any(b.is_displayed() for b in btns))
                        except Exception:  # noqa: BLE001
                            pass

                        if self.sess.is_autenticato(driver) and not has_login_button:
                            log.info("Sessione da cookie OK: %s", driver.current_url[:60])
                            self.sess.session_valid = True
                            self.login_retries = 0
                            return driver
                        else:
                            log.info("Cookie scaduti o non sufficienti -> avvio login")
                    else:
                        log.info("Nessuna sessione valida salvata o cookie scaduti o force_login -> avvio login")

                    self.sess.session_valid = False
                    if automatic and not self._in_operating_hours():
                        return None
                    if self._avvia_login():
                        self.login_retries = 0
                        self.sess.session_valid = True
                        return self.browser.driver
                    else:
                        self.sess.session_valid = False
                        self._incrementa_retry()
                        return None
                except Exception as e:  # noqa: BLE001
                    log.warning("ensure_session: %s -> login", e)
                    self.sess.session_valid = False
                    if hasattr(self.browser, "is_alive") and not self.browser.is_alive():
                        self.browser.stop()
                    if automatic and not self._in_operating_hours():
                        return None
                    if self._avvia_login():
                        self.login_retries = 0
                        self.sess.session_valid = True
                        return self.browser.driver
                    else:
                        self.sess.session_valid = False
                        self._incrementa_retry()
                        return None

    def _incrementa_retry(self):
        self.login_retries += 1
        if self.login_retries >= self.max_login_retries:
            self.login_bloccato = True
            self.bot.notify(
                "⛔ Troppi tentativi di login falliti. Il bot resta in ascolto ma "
                "non riproverà il login in automatico.\nInvia un comando qualunque "
                "(es. /status o /poll) per riprovare il login.")
            log.warning("MAX_LOGIN_RETRIES raggiunto (%s): login bloccato", self.max_login_retries)

    def risveglia(self, manual_poll: bool = True) -> bool:
        """Resume login after block: resets counter and tries immediately."""
        b_lock = getattr(self, "_browser_lock", None) or threading.RLock()
        l_lock = getattr(self, "_login_lock", None) or threading.Lock()
        with b_lock:
            with l_lock:
                if getattr(self, "login_in_corso", False) is True:
                    log.info("Login già in corso, risveglia non avvia un altro login concorrente")
                    return False
                self.login_bloccato = False
                self.login_retries = 0
                log.info("Risveglio da comando: riprovo il login")
                if hasattr(self, "browser") and hasattr(self.browser, "is_alive") and not self.browser.is_alive():
                    self.browser.stop()
                ok = self._avvia_login()
                if ok:
                    if manual_poll:
                        self._poll_manual = True
                    if hasattr(self, "_force"):
                        self._force.set()
                else:
                    self._incrementa_retry()
                return ok

    def _avvia_login(self) -> bool:
        """Start login according to configured method (SPID Sielte, other SPID, CIE, Manual)."""
        self.login_in_corso = True

        def _auth_cb(action: str, **kwargs):
            if action == "ask_action":
                return self.bot.ask_auth_fallback(
                    prompt=kwargs.get("prompt", ""),
                    buttons=kwargs.get("buttons", None),
                )
            elif action == "ask_otp":
                return self.bot.ask_otp(kwargs.get("prompt", ""))
            elif action == "send_photo":
                path = kwargs.get("path", "")
                caption = kwargs.get("caption", "")
                buttons = kwargs.get("buttons", None)
                if hasattr(self.bot, "send_photo"):
                    return self.bot.send_photo(path, caption=caption, buttons=buttons)
                if hasattr(self.bot, "send_file"):
                    return self.bot.send_file(path, caption=caption)
            elif action == "send_file":
                if hasattr(self.bot, "send_file"):
                    return self.bot.send_file(kwargs.get("path", ""), caption=kwargs.get("caption", ""))
            return None

        try:
            self.auth_provider.login(
                session_manager=self.sess,
                browser=self.browser,
                notify_cb=lambda msg: self.bot.notify(msg),
                auth_callback=_auth_cb,
            )
            self.login_in_corso = False
            self.sess.session_valid = True
            self.bot.notify("✅ Login completato con successo! Sessione attiva.")
            return True
        except Exception as e:  # noqa: BLE001
            self.login_in_corso = False
            self.sess.session_valid = False
            log.warning("login fallito: %s", e)
            driver = getattr(self.browser, "driver", None)
            from core.debug import salva_debug_dump
            dump = salva_debug_dump(driver, tag="login_fallito")
            dump_msg = f"\n\n{dump['message']}" if dump else ""
            desc = getattr(self.auth_config, "describe", lambda: "Autenticazione")()
            self.bot.notify(f"❌ Login fallito ({desc}): {e}{dump_msg}")
            if dump and dump.get("png_path") and getattr(self, "bot", None) is not None:
                png_p = dump.get("png_path")
                caption = f"📸 <b>Screenshot di debug</b> (Login fallito)\n🏷 Riferimento: <code>{dump.get('ref', '')}</code>"
                try:
                    if hasattr(self.bot, "send_photo"):
                        self.bot.send_photo(str(png_p), caption=caption)
                    elif hasattr(self.bot, "send_file"):
                        self.bot.send_file(str(png_p), caption=caption)
                except Exception as e_tg:  # noqa: BLE001
                    log.warning("Invio screenshot login Telegram fallito: %s", e_tg)
            if hasattr(self, "browser") and hasattr(self.browser, "stop"):
                try:
                    self.browser.stop()
                except Exception:  # noqa: BLE001
                    pass
            return False

    # ---- keep-alive loop ----
    def _in_operating_hours(self) -> bool:
        return self.operating_hours is None or self.operating_hours.is_active()

    def _keep_alive_loop(self):
        ka = self.cfg.settings.get("session", {}).get("keep_alive_seconds", 900)
        while not self._stop.wait(ka):
            if not self._in_operating_hours() or not getattr(self.sess, "session_valid", False):
                continue
            acquired = False
            if hasattr(self, "_browser_lock"):
                acquired = self._browser_lock.acquire(timeout=5)
                if not acquired:
                    log.debug("keep-alive: browser occupato, rinvio tick")
                    continue
            try:
                if self._in_operating_hours() and self.browser.driver is not None and self.sess.session_valid:
                    ok = self.sess.keep_alive(self.browser.driver, selectors.RICETTE["url"])
                    if not ok:
                        log.warning("Keep-alive fallito: marco sessione come non valida")
                        self.sess.session_valid = False
            except Exception as e:  # noqa: BLE001
                log.warning("keep-alive loop: %s", e)
                self.sess.session_valid = False
                if hasattr(self.browser, "is_alive") and not self.browser.is_alive():
                    self.browser.stop()
            finally:
                if acquired:
                    self._browser_lock.release()

    # ---- polling loop ----
    def _poll_loop(self):
        # interval configurable via env POLL_INTERVAL_SECONDS (default from YAML)
        iv = int(os.environ.get("POLL_INTERVAL_SECONDS",
                self.cfg.settings.get("scheduler", {}).get("poll_interval_seconds", 300)))
        log.info("Polling attivo: tick ogni %s secondi (%s)", iv, "; env POLL_INTERVAL_SECONDS" if "POLL_INTERVAL_SECONDS" in os.environ else "config")
        self._next_poll_time = time.time() + iv
        next_poll = time.monotonic() + iv
        was_in_hours = self._in_operating_hours()
        self._poll_manual = False
        # trigger immediate first run (bootstrap, NOT manual) only if not paused
        if not getattr(self, "paused", False):
            self._force.set()
        while not self._stop.is_set():
            self._force.wait(1)
            if self._stop.is_set():
                return
            in_hours = self._in_operating_hours()
            opened = in_hours and not was_in_hours
            was_in_hours = in_hours
            if not self._force.is_set() and not opened and time.monotonic() < next_poll:
                continue
            self._force.clear()
            manual = self._poll_manual
            self._poll_manual = False
            if manual or (in_hours and not getattr(self, "paused", False)):
                self._run_poll(manual=manual)
            else:
                log.debug("Polling automatico saltato: pausa o fuori orario")
            next_poll = time.monotonic() + iv
            self._next_poll_time = time.time() + iv

    def _run_poll(self, manual: bool = False):
        """Execute a check cycle across all active monitors.

        manual=True if explicitly requested with /poll:
        only in that case do flows send "no availability" end-of-cycle notifications.

        If /poll arrived during cycle (self._force set), stops remaining flows:
        the loop restarts immediately.
        """
        self.polling_in_corso = True
        try:
            lock = getattr(self, "_browser_lock", None) or threading.RLock()
            with lock:
                if not manual and not self._in_operating_hours():
                    return
                max_idle = self.cfg.settings.get("session", {}).get("max_idle_seconds", 21600)
                sessione_scaduta = self.sess.is_expired(max_idle)
                driver_ok = self.browser.driver is not None and self.sess.is_autenticato(self.browser.driver)

                if sessione_scaduta or not self.sess.session_valid or not driver_ok:
                    self.sess.session_valid = False
                    auth_desc = getattr(self.auth_config, "describe", lambda: "SPID")() if hasattr(self, "auth_config") else "SPID"
                    if manual:
                        self.bot.notify(f"🔍 Sessione non attiva o scaduta ({auth_desc}). Avvio rinnovo sessione...")
                        if not self.assicura_sessione_attiva(force_login=True, reset_blocchi=True):
                            self.bot.notify(f"❌ Polling interrotto: impossibile autenticare la sessione ({auth_desc}).")
                            return
                    else:
                        log.info("Sessione scaduta o non pronta (%s), provo ensure_session", auth_desc)
                        if not self.ensure_session(automatic=True):
                            log.info("Sessione ancora non pronta, salto polling automatico")
                            return

                for i, f in enumerate(list(self._flows)):
                    if not manual and not self._in_operating_hours():
                        log.info("Fine fascia oraria: polling automatico sospeso")
                        break
                    # Interruption: /poll requested during cycle -> exit immediately
                    if self._force.is_set():
                        log.info("Polling interrotto a metà: /poll richiesto dall'utente")
                        break
                    if hasattr(self.store, "is_disabled") and self.store.is_disabled(f.mid) is True:
                        log.debug("[%s] Monitor disabilitato: salto ciclo", f.mid)
                        continue
                    # Synchronize flow if monitor type changed in store (e.g. promoted to reschedule)
                    mon_stored = next((m for m in self.store.get_monitors() if m.get("id") == f.mid), None)
                    if mon_stored and mon_stored.get("type") and mon_stored.get("type") != f.type and mon_stored.get("type") in FLOW_TYPES:
                        log.info("[%s] Tipo monitor variato nello store (%s -> %s): ricreo il flusso", f.mid, f.type, mon_stored["type"])
                        f = FLOW_TYPES[mon_stored["type"]](mon_stored, self.browser, self.queue, self.bot, self.store)
                        self._flows[i] = f
                    log.info("Polling %s (%s)", f.mid, f.type)
                    try:
                        f.poll_once(manual=manual)
                    except Exception as e:  # noqa: BLE001
                        log.exception("Polling %s fallito: %s", f.mid, e)
                        err_str = str(e).lower()
                        if "login" in err_str or "autentica" in err_str or "sessione" in err_str:
                            self.sess.session_valid = False
                            if hasattr(self.sess, "invalidate"):
                                self.sess.invalidate()
                        if hasattr(self.browser, "is_alive") and not self.browser.is_alive():
                            self.browser.stop()
                    # Check again after a long flow (a new /poll might have arrived)
                    if self._force.is_set():
                        log.info("Polling interrotto:a fine %s: /poll richiesto dall'utente", f.mid)
                        break
                self._flows = [f for f in self._flows if not (hasattr(self.store, "is_disabled") and self.store.is_disabled(f.mid) is True)]
        finally:
            self.polling_in_corso = False

    # ---- main ----
    def run(self, run_bot: bool = True):
        from services.updater import check_and_log_startup_banner
        check_and_log_startup_banner(self.cfg, log)

        threads = [
            threading.Thread(target=self._keep_alive_loop, daemon=True),
            threading.Thread(target=self._poll_loop, daemon=True),
        ]
        for t in threads:
            t.start()
        if run_bot:
            self.bot.run()  # blocking
        else:
            log.info("Modalità poller-only (avvia il bot in un altro processo)")
            try:
                while not self._stop.wait(1):
                    pass
            except KeyboardInterrupt:
                pass


def Path_like(p):
    from pathlib import Path
    return Path(p)
