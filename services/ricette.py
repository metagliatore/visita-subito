"""Prescription catalog: reads prescription list from PrenotaOnline
('Gestisci Prenotazioni' -> 'Le mie ricette', with legacy `/web/areaprivata/ricette`
HTML fallback), classifies items and prepares them for Telegram / CLI interaction.

Classification:
    farmaceutica   -> medication prescription (ARCOXIA, CLEXANE, ...). Not bookable.
    laboratorio    -> laboratory / lab analysis tests (URINE, URINOCOLTURA...).
                      Uses a different workflow (prenotaLaboratorio): listed
                      but not automated.
    specialistica  -> specialist visit / exam: automatable (Flow A).

The "laboratorio" distinction is authoritative in PrenotaOnline via
`<button ng-click="ricettaCtrl.prenotaLaboratorio(...)">` (versus
`prenotaAppuntamento(...)`), with keyword fallback from service descriptions.
"""
from __future__ import annotations

import html as html_lib
import logging
import re
import time
from typing import Callable, Optional

log = logging.getLogger(__name__)

# Keywords typical of laboratory exams/analyses (inferred from service description).
_LAB_KEYWORDS = (
    "esame", "urino", "urinoc", "chimico", "microscopic", "emocromo",
    "emocito", "glicem", "colesterol", "triglicer", "esami", "analisi",
    "azotem", "creatinin", "transaminas", "bilirubin", "emoculture",
    "biopsia", "tampone rino", "test rapido",
)
# Keywords typical of pharmaceutical prescriptions (drugs)
_FARM_KEYWORDS = ("mg", "cpr", "cps", "sir", "flacon", "fiale", "gtt", "unit.", "bust", "bustin", "suppost", "sciropp", "collirio", "spray")


def _norm(txt: str) -> str:
    return re.sub(r"\s+", " ", (txt or "")).strip().lower()


def _to_iso_date(raw: str) -> str:
    raw_d = (raw or "").strip()
    if "/" in raw_d:
        parts = raw_d.split("/")
        if len(parts) == 3:
            d, mo, y = parts
            return f"{y}-{mo}-{d}"
    return raw_d


def _is_auth_default(driver) -> bool:
    url = (getattr(driver, "current_url", "") or "").split("?")[0].lower()
    if not url or "about:blank" in url:
        return False
    if any(k in url for k in ("idpcwrapper", "identity.", "login", "/sso")):
        return False
    return ("/web/areaprivata/" in url) or ("/prenotaonline/" in url)


def apri_tab_ricette(
    driver,
    wait_timeout: int = 15,
    is_auth_fn: Optional[Callable] = None,
    load_more: bool = True,
) -> bool:
    """Navigate to PrenotaOnline 'Gestisci Prenotazioni' -> 'Le mie ricette' tab.

    Returns True if the prescriptions view is loaded and session is authenticated,
    False if redirected to login / public homepage.
    """
    from core import selectors

    auth_check = is_auth_fn or _is_auth_default
    driver.get(selectors.RICETTE["url"])
    time.sleep(4)
    if not auth_check(driver):
        log.warning("apri_tab_ricette: sessione non valida o reindirizzata (%s)", getattr(driver, "current_url", ""))
        return False

    # Open 'Gestisci Prenotazioni' (opens 'Le mie ricette' tab by default)
    try:
        opened = driver.execute_script(
            "var a = document.querySelector(\"a[ng-click*='clickGestisciAppuntamenti']\") || "
            "        document.querySelector(\"a[ng-click*='clickGestisci']\");"
            "if (a) { a.click(); return true; }"
            "return false;"
        )
        if not opened:
            log.warning("apri_tab_ricette: link 'Gestisci Prenotazioni' non trovato")
        time.sleep(2)
    except Exception as e:  # noqa: BLE001
        log.warning("apri_tab_ricette: click Gestisci Prenotazioni: %s", e)

    if not auth_check(driver):
        log.warning("apri_tab_ricette: reindirizzato dopo Gestisci Prenotazioni (%s)", getattr(driver, "current_url", ""))
        return False

    # Close optional info modal + ensure 'Le mie ricette' tab + 'Tutte' filter
    try:
        driver.execute_script(
            "var b = document.querySelector(\"button[ng-click*='messaggiCtrl']\");"
            "if (b) b.click();"
            "var tab = document.querySelector(\"a[ng-click*='typeTabRicette']\") || "
            "          document.querySelector(\"a[aria_controls='le_tue_richieste_di_prenotazione']\");"
            "if (tab && tab.parentElement && !tab.parentElement.classList.contains('active')) { tab.click(); }"
            "var fil = document.getElementById('tuttericette');"
            "if (fil && !fil.checked) { fil.click(); }"
        )
    except Exception as e:  # noqa: BLE001
        log.debug("apri_tab_ricette: setup tab/filtri: %s", e)

    # Wait dynamically until cards appear or the Angular list finishes loading
    for _ in range(max(1, wait_timeout)):
        if not auth_check(driver):
            return False
        try:
            ready = driver.execute_script(
                "var rows = document.querySelectorAll('ul.lista-ricette > li');"
                "if (rows.length > 0) return 'rows';"
                "var hdr = document.querySelector('#soluzioni h3');"
                "var loading = document.querySelector(\"[show*='loading']:not(.ng-hide)\");"
                "if (hdr && !loading && /trovat[ae]\\s+0\\s+ricett/i.test(hdr.textContent || '')) return 'empty';"
                "return '';"
            )
            if ready:
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)

    if load_more:
        # Click 'Visualizza altre ricette' only while card count keeps growing
        prev_count = 0
        for _ in range(5):
            try:
                cur_count = driver.execute_script(
                    "return document.querySelectorAll('ul.lista-ricette > li').length;"
                ) or 0
                if cur_count <= prev_count and prev_count > 0:
                    break
                clicked = driver.execute_script(
                    "var b = document.querySelector(\"button[ng-click*='loadMoreRicette']:not(.ng-hide)\");"
                    "if (!b || b.offsetParent === null) return false;"
                    "b.click(); return true;"
                )
                if not clicked:
                    break
                prev_count = cur_count
                time.sleep(2)
                after_count = driver.execute_script(
                    "return document.querySelectorAll('ul.lista-ricette > li').length;"
                ) or 0
                if after_count <= cur_count:
                    break
            except Exception:  # noqa: BLE001
                break

    return auth_check(driver)


def classify(prestazioni: list[str]) -> str:
    """Return 'farmaceutica' | 'laboratorio' | 'specialistica'."""
    blob = _norm(" ".join(prestazioni))
    if any(_norm(k) in blob for k in _LAB_KEYWORDS):
        return "laboratorio"
    if any(k in blob for k in _FARM_KEYWORDS):
        return "farmaceutica"
    return "specialistica"


def prenotabile_in_automatico(categoria: str) -> bool:
    """Only specialist visits are automated."""
    return categoria == "specialistica"


def _parse_prenotaonline_cards(html: str) -> list[dict]:
    """Extract prescription cards from PrenotaOnline 'Le mie ricette' Angular view."""
    tag_matches = list(re.finditer(
        r'<li\b[^>]*ng-repeat=["\'][^"\']*listaRicetteAppuntamentiCtrl\.ricette[^"\']*["\'][^>]*>',
        html,
        re.I,
    ))
    if not tag_matches:
        return []

    out = []
    for idx, tm in enumerate(tag_matches):
        start = tm.end()
        if idx + 1 < len(tag_matches):
            end = tag_matches[idx + 1].start()
        else:
            end_marker = html.find("<!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->", start)
            end = end_marker if end_marker != -1 else len(html)
        content = html[start:end]

        def _field_val(label: str) -> str:
            m = re.search(
                rf'{re.escape(label)}:</span>\s*</div>\s*<div[^>]*ricetta-field-value[^>]*>\s*<span[^>]*>([^<]*)</span>',
                content,
                re.I | re.S,
            )
            return html_lib.unescape(m.group(1)).strip() if m else ""

        cod = _field_val("Codice ricetta")
        data_ricetta = _to_iso_date(_field_val("Data ricetta"))
        quesito = _field_val("Quesito diagnostico")

        prestazioni: list[str] = []
        m_prest = re.search(r'<ul[^>]*class=["\'][^"\']*prestazioni-list[^"\']*["\'][^>]*>(.*?)</ul>', content, re.I | re.S)
        if m_prest:
            for lm in re.finditer(r'<li([^>]*)>(.*?)</li>', m_prest.group(1), re.I | re.S):
                attrs = lm.group(1)
                raw_inner = re.sub(r"<[^>]+>", " ", lm.group(2))
                raw_txt = html_lib.unescape(raw_inner).strip()
                if not raw_txt or "viewAll" in attrs or "hideAll" in attrs:
                    continue
                low = raw_txt.lower()
                if low.startswith("vedi tutte") or low == "<< chiudi":
                    continue
                prestazioni.append(re.sub(r"\s+", " ", raw_txt).strip())

        has_prenota_visita = bool(re.search(r'<button\b[^>]*ng-click=["\'][^"\']*prenotaAppuntamento\b', content, re.I))
        has_prenota_lab = bool(re.search(r'<button\b[^>]*ng-click=["\'][^"\']*prenotaLaboratorio\b', content, re.I))
        has_prenota_tampone = bool(re.search(r'<button\b[^>]*ng-click=["\'][^"\']*prenotaTampone\b', content, re.I))
        has_dettaglio = bool(re.search(r'<button\b[^>]*ng-click=["\'][^"\']*dettaglioRicetta\b', content, re.I))

        if has_prenota_lab or has_prenota_tampone:
            categoria = "laboratorio"
            prenotabile = False
            stato = "Prescritta (Laboratorio)" if has_prenota_lab else "Prescritta (Tampone)"
        elif has_prenota_visita:
            categoria = "specialistica"
            prenotabile = True
            stato = "Prescritta"
        else:
            categoria = classify(prestazioni)
            prenotabile = False
            stato = "Non prenotabile"

        from core import selectors

        rid = re.sub(r"[^A-Za-z0-9_\-]", "", cod) or f"ric_{idx}"
        cod_eff = cod or rid
        cod_url = re.sub(r"[^A-Za-z0-9]", "", cod_eff)
        fse_download_url = (
            selectors.FSE_DOCUMENTI["dettaglio_url_template"].format(codice=cod_url)
            if (cod and cod_url and (has_dettaglio or has_prenota_visita or has_prenota_lab or has_prenota_tampone))
            else None
        )
        out.append({
            "id": rid,
            "codice": cod_eff,
            "prestazioni": prestazioni,
            "stato": stato,
            "regime": None,
            "prescrittore": None,
            "data_ricetta": data_ricetta,
            "quesito": quesito,
            "categoria": categoria,
            "prenotabile": prenotabile,
            "automatizzabile": prenotabile and categoria == "specialistica",
            "link": "prenotaonline" if prenotabile else None,
            "link_download": fse_download_url,
        })
    return out


def parse_ricette(html: str) -> list[dict]:
    """Extract prescription cards from PrenotaOnline 'Le mie ricette' or legacy FSE HTML."""
    html = html.replace(r'\"', '"').replace(r'\n', '\n')
    out = _parse_prenotaonline_cards(html)
    if not out:
        cards: list[tuple[str, str]] = []
        # Search legacy card divs supporting any order of id/class and any CSS class variant
        tag_matches = list(re.finditer(
            r'<div\b(?=[^>]*\bid=["\']([A-Za-z0-9_\-]+)["\'])(?=[^>]*\bclass=["\'][^"\']*prescrizioni-row[^"\']*["\'])[^>]*>',
            html,
            re.I,
        ))
        if tag_matches:
            for idx, tm in enumerate(tag_matches):
                rid = tm.group(1)
                start_content = tm.end()
                end_content = tag_matches[idx + 1].start() if idx + 1 < len(tag_matches) else len(html)
                cards.append((rid, html[start_content:end_content]))
        else:
            # Backwards compatibility fallback on legacy split
            parts = re.split(
                r'<div[^>]*id="([A-Za-z0-9_\-]+)"[^>]*class="prescrizioni-row (?:ricette-row|visite-row) row"',
                html)
            for k in range(1, len(parts) - 1, 2):
                cards.append((parts[k], parts[k + 1]))

        for rid, content in cards:
            # Prescription code (NRE): located inside HIDDEN <span id="codiceRicetta">,
            # NOT in the first <b> after "Codice ricetta:" (which holds internal 16-digit idPrescrizione).
            cod = None
            m = re.search(r'<span[^>]*id="codiceRicetta"[^>]*>([^<]+)</span>', content)
            if m and m.group(1).strip():
                cod = m.group(1).strip()
            if not cod:
                m = re.search(r'Codice ricetta:.*?<b>([0-9A-Za-z\-]+)</b>', content, re.S)
                if m:
                    cod = m.group(1)
            if not cod:
                for sc in re.findall(r'<b>([^<]+)</b>', content):
                    if re.fullmatch(r'[0-9A-Z]{5,}', sc.strip()):
                        cod = sc.strip(); break

            # Textual type marker
            if 'Ricetta farmaceutica' in content:
                tipologia = 'farmaceutica'
            else:
                tipologia = 'specialistica'

            # Status: extracted from div stato-text or SVG icon
            stato = None
            m = re.search(r'stato-text[^>]*>\s*(?:<b>|<span[^>]*>)?([^<]+)', content)
            if m and m.group(1).strip() and not m.group(1).strip().startswith("%"):
                stato = m.group(1).strip()
            if not stato:
                m_icon = re.search(r'blue-sheet-icon-([a-zA-Z0-9_\-]+)', content)
                if m_icon:
                    icon_tag = m_icon.group(1).lower()
                    if "prescritta" in icon_tag:
                        stato = "Prescritta"
                    elif "prenotata" in icon_tag:
                        stato = "Accettata /Prenotata"
                    elif "erogata" in icon_tag:
                        stato = "Erogata"
            # Prescription date: from <time datetime="..."> or text
            data_ricetta = ""
            m = re.search(r'Data(?:\s+ricetta)?.*?datetime=["\'](\d{4}-\d{2}-\d{2})["\']', content, re.I)
            if m:
                data_ricetta = m.group(1)  # YYYY-MM-DD
            else:
                m = re.search(r'Data(?:\s+ricetta)?[:\s]*(?:<b>|<span[^>]*>|<p[^>]*>)?\s*([0-9]{2}/[0-9]{2}/[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})', content, re.I)
                if m:
                    data_ricetta = _to_iso_date(m.group(1))
            # Healthcare system regime / prescriber
            regime = None; prescrittore = None
            m = re.search(r'Regime:</b>\s*<b>([^<]+)</b>', content)
            if m: regime = m.group(1).strip()
            m = re.search(r'Prescrittore:</b>\s*<b>([^<]+)</b>', content)
            if m: prescrittore = m.group(1).strip()

            # Services: <b> in "Prestazione:" block (or plain text)
            m = re.search(r'Prestazione:(.*?)(?:</p>|<p\b|</div>|Prescrittore)', content, re.S)
            if m:
                prestazioni = [re.sub(r'\s+', ' ', s).strip() for s
                               in re.findall(r'<b>([^<]+)</b>', m.group(1))]
                prestazioni = [p.lstrip(', ').strip() for p in prestazioni if p]
                if not prestazioni and m.group(1).strip():
                    clean_txt = re.sub(r'<[^>]+>', ' ', m.group(1)).strip()
                    if clean_txt:
                        prestazioni = [clean_txt]
            else:
                prestazioni = []

            # Booking link
            link = None
            m = re.search(r'href="([^"]*prenotaonline[^"]*)"[^>]*class="cambia-visibilita"', content)
            if m:
                link = m.group(1)
            # Download link (recipe PDF)
            link_download = None
            m = re.search(r'href="(javascript:addCurrentPage\([^)]*step=downloadRicetta[^)]*)\)"', content)
            if m:
                link_download = m.group(1) + ")"

            # Final category
            if tipologia == 'farmaceutica':
                categoria = 'farmaceutica'
            elif len(prestazioni) and classify(prestazioni) == 'laboratorio':
                categoria = 'laboratorio'
            else:
                categoria = 'specialistica'

            out.append({
                "id": rid,
                "codice": cod,
                "prestazioni": prestazioni,
                "stato": stato,
                "regime": regime,
                "prescrittore": prescrittore,
                "data_ricetta": data_ricetta or "",
                "categoria": categoria,
                "prenotabile": bool(link),
                "automatizzabile": bool(link) and categoria == "specialistica",
                "link": link,
                "link_download": link_download,
            })

    # Sort by prescription date descending (most recent first); missing dates at end
    def _datakey(r):
        d = (r.get("data_ricetta") or "").strip()
        if not d:
            return -1e18
        import datetime as _dt
        for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                return _dt.datetime.strptime(d[:10], fmt).timestamp()
            except Exception:
                continue
        return -1e18  # without valid date -> bottom (oldest)
    out.sort(key=_datakey, reverse=True)
    return out
