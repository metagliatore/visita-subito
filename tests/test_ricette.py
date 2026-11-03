import pytest

from services.ricette import classify, prenotabile_in_automatico, parse_ricette


def test_classify_specialistica():
    assert classify(["VISITA DERMATOLOGICA", "PRIMA VISITA"]) == "specialistica"
    assert classify(["ECOGRAFIA ADDOME COMPLETO"]) == "specialistica"
    assert prenotabile_in_automatico("specialistica") is True


def test_classify_laboratorio():
    assert classify(["ESAME CHIMICO FISICO DELLE URINE"]) == "laboratorio"
    assert classify(["EMOCROMO CON FORMULA"]) == "laboratorio"
    assert classify(["DOSAGGIO GLICEMIA E COLESTEROLO"]) == "laboratorio"
    assert prenotabile_in_automatico("laboratorio") is False


def test_classify_farmaceutica():
    assert classify(["PARACETAMOLO 1000 MG 16 CPR"]) == "farmaceutica"
    assert classify(["AMOXICILLINA 12 BUST"]) == "farmaceutica"
    assert classify(["AMOXICILLINA 1000 MG CPR"]) == "farmaceutica"
    assert classify(["GOCCE ORALI 20 FLACONI"]) == "farmaceutica"
    assert prenotabile_in_automatico("farmaceutica") is False


def test_parse_ricette_html_card():
    sample_html = """
    <div id="0300A1234567890" class="prescrizioni-row visite-row row">
        <span id="codiceRicetta" style="display:none">0300A1234567890</span>
        <div class="stato-text"><b>Prescrizione attiva</b></div>
        <p>Data ricetta: <b>12/03/2026</b></p>
        <p>Regime:</b> <b>SSN</b></p>
        <p>Prescrittore:</b> <b>DOTT. ROSSI MARIO</b></p>
        <p>Prestazione:
            <b>VISITA CARDIOLOGICA</b>
        </p>
        <p>Prescrittore</p>
        <a href="/prenotaonline/prenota?cod=123" class="cambia-visibilita">Prenota</a>
    </div>
    """
    ricette = parse_ricette(sample_html)
    assert len(ricette) == 1
    r = ricette[0]
    assert r["codice"] == "0300A1234567890"
    assert r["stato"] == "Prescrizione attiva"
    assert r["data_ricetta"] == "2026-03-12"
    assert r["regime"] == "SSN"
    assert r["prescrittore"] == "DOTT. ROSSI MARIO"
    assert "VISITA CARDIOLOGICA" in r["prestazioni"]
    assert r["categoria"] == "specialistica"
    assert r["prenotabile"] is True
    assert r["automatizzabile"] is True


def test_parse_ricette_inverted_attributes():
    # Verify resilience if portal inverts attribute order (class before id)
    # or has a different CSS class order
    sample_html = """
    <div class="row prescrizioni-row visite-row" id="0400B9876543210">
        <span id="codiceRicetta">0400B9876543210</span>
        <div class="stato-text"><b>Prescrizione attiva</b></div>
        <p>Prestazione: <b>PRIMA VISITA DERMATOLOGICA</b></p>
        <a href="/prenotaonline/prenota?cod=456" class="cambia-visibilita">Prenota</a>
    </div>
    """
    ricette = parse_ricette(sample_html)
    assert len(ricette) == 1
    assert ricette[0]["codice"] == "0400B9876543210"
    assert "PRIMA VISITA DERMATOLOGICA" in ricette[0]["prestazioni"]
    assert ricette[0]["automatizzabile"] is True


def test_parse_ricette_svg_and_diverse_states():
    sample_html = """
    <div id="REC_PRENOTABILE_ACCETTATA" class="prescrizioni-row row">
        <span id="codiceRicetta">REC_PRENOTABILE_ACCETTATA</span>
        <div class="stato-text"><b>Accettata</b></div>
        <p>Prestazione: <b>VISITA OCULISTICA</b></p>
        <a href="/prenotaonline/prenota?cod=777" class="cambia-visibilita">Prenota</a>
    </div>
    <div id="REC_SVG_FALLBACK" class="prescrizioni-row row">
        <span id="codiceRicetta">REC_SVG_FALLBACK</span>
        <div class="stato-content"><svg><use href="#blue-sheet-icon-prescritta"></use></svg></div>
        <p>Prestazione: <b>VISITA UROLOGICA</b></p>
        <a href="/prenotaonline/prenota?cod=888" class="cambia-visibilita">Prenota</a>
    </div>
    """
    ricette = parse_ricette(sample_html)
    assert len(ricette) == 2
    r1 = next(r for r in ricette if r["codice"] == "REC_PRENOTABILE_ACCETTATA")
    assert r1["stato"] == "Accettata"
    assert r1["prenotabile"] is True

    r2 = next(r for r in ricette if r["codice"] == "REC_SVG_FALLBACK")
    assert r2["stato"] == "Prescritta"
    assert r2["prenotabile"] is True


def test_ricette_sort_order_mixed_date_formats():
    html = """
    <div id="R_OLD" class="prescrizioni-row row">
        <span id="codiceRicetta">R_OLD</span>
        <div class="testo-ricetta"><p>Data: 01/01/2025</p></div>
        <p>Prestazione: <b>VISITA A</b></p>
    </div>
    <div id="R_NEW" class="prescrizioni-row row">
        <span id="codiceRicetta">R_NEW</span>
        <div class="testo-ricetta"><p>Data: 10/10/2026</p></div>
        <p>Prestazione: <b>VISITA B</b></p>
    </div>
    <div id="R_NODATE" class="prescrizioni-row row">
        <span id="codiceRicetta">R_NODATE</span>
        <p>Prestazione: <b>VISITA C</b></p>
    </div>
    """
    res = parse_ricette(html)
    assert len(res) == 3
    # Most recent (2026) must be first, then 2025, and finally undated
    assert res[0]["codice"] == "R_NEW"
    assert res[1]["codice"] == "R_OLD"
    assert res[2]["codice"] == "R_NODATE"


def test_parse_ricette_prenotaonline_cards():
    html = """
    <ul class="lista-ricette">
      <li ng-repeat="ricetta in listaRicetteAppuntamentiCtrl.ricette" class="ng-scope">
        <div class="row">
          <div class="col-md-8">
            <div class="row">
              <div class="ricetta-field-title"><span>Codice ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">0300A-4577571201</span></div>
            </div>
            <div class="row prestazione-field">
              <div class="ricetta-field-title"><span>Prestazioni:</span></div>
              <div class="ricetta-field-value"><span>
                <ul class="prestazioni-list">
                  <li style="display: list-item">VISITA ORTOPEDICO TRAUMATOLOGICA (CONTROLLO)</li>
                  <li class="viewAll" style="display: none;">vedi tutte le 1 prestazioni &gt;&gt;</li>
                  <li class="hideAll" style="display: none;">&lt;&lt; chiudi</li>
                </ul>
              </span></div>
            </div>
            <div class="row">
              <div class="ricetta-field-title"><span>Data ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">04/06/2026</span></div>
            </div>
            <div class="row">
              <div class="ricetta-field-title"><span>Quesito diagnostico:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">coxalgia dx</span></div>
            </div>
          </div>
          <div class="col-md-4 azioni">
            <!-- ngIf: ricettaCtrl.ricetta.isNonPrenotabile() && ricettaCtrl.ricetta.isEsameLaboratorio() -->
            <button class="btn btn-primary" ng-click="ricettaCtrl.prenotaAppuntamento(ricettaCtrl.ricetta)">Prenota</button>
          </div>
        </div>
      </li>
      <!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->
      <li ng-repeat="ricetta in listaRicetteAppuntamentiCtrl.ricette" class="ng-scope">
        <div class="row">
          <div class="col-md-8">
            <div class="row">
              <div class="ricetta-field-title"><span>Codice ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">0300A-4655591727</span></div>
            </div>
            <div class="row prestazione-field">
              <div class="ricetta-field-title"><span>Prestazioni:</span></div>
              <div class="ricetta-field-value"><span>
                <ul class="prestazioni-list">
                  <li style="display: list-item">ES.COLTURALE LIQUIDO SEMINALE</li>
                </ul>
              </span></div>
            </div>
            <div class="row">
              <div class="ricetta-field-title"><span>Data ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">01/12/2026</span></div>
            </div>
          </div>
          <div class="col-md-4 azioni">
            <button class="btn btn-primary" ng-click="ricettaCtrl.prenotaLaboratorio(ricettaCtrl.ricetta)">Prenota</button>
          </div>
        </div>
      </li>
      <!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->
    </ul>
    """
    ricette = parse_ricette(html)
    assert len(ricette) == 2

    # Sorted descending by date: 2026-12-01 (lab) first, then 2026-06-04 (specialist)
    lab = ricette[0]
    assert lab["codice"] == "0300A-4655591727"
    assert lab["prestazioni"] == ["ES.COLTURALE LIQUIDO SEMINALE"]
    assert lab["data_ricetta"] == "2026-12-01"
    assert lab["categoria"] == "laboratorio"
    assert lab["prenotabile"] is False
    assert lab["automatizzabile"] is False

    spec = ricette[1]
    assert spec["codice"] == "0300A-4577571201"
    assert spec["prestazioni"] == ["VISITA ORTOPEDICO TRAUMATOLOGICA (CONTROLLO)"]
    assert spec["data_ricetta"] == "2026-06-04"
    assert spec["quesito"] == "coxalgia dx"
    assert spec["categoria"] == "specialistica"
    assert spec["prenotabile"] is True
    assert spec["automatizzabile"] is True


def test_parse_ricette_prenotaonline_multiple_prestazioni_and_tampone():
    html = """
    <ul class="lista-ricette">
      <li ng-repeat="ricetta in listaRicetteAppuntamentiCtrl.ricette" class="ng-scope">
        <div class="row">
          <div class="col-md-8">
            <div class="row">
              <div class="ricetta-field-title"><span>Codice ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">0300A-9999000011</span></div>
            </div>
            <div class="row prestazione-field">
              <div class="ricetta-field-title"><span>Prestazioni:</span></div>
              <div class="ricetta-field-value"><span>
                <ul class="prestazioni-list">
                  <li><span>VISITA FISIATRICA</span></li>
                  <li><span>ELETTROMIOGRAFIA</span></li>
                  <li class="viewAll">vedi tutte le 2 prestazioni &gt;&gt;</li>
                  <li class="hideAll">&lt;&lt; chiudi</li>
                </ul>
              </span></div>
            </div>
            <div class="row">
              <div class="ricetta-field-title"><span>Data ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">15/09/2026</span></div>
            </div>
          </div>
          <div class="col-md-4 azioni">
            <button ng-click="ricettaCtrl.prenotaAppuntamento(ricettaCtrl.ricetta)">Prenota</button>
          </div>
        </div>
      </li>
      <!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->
      <li ng-repeat="ricetta in listaRicetteAppuntamentiCtrl.ricette" class="ng-scope">
        <div class="row">
          <div class="col-md-8">
            <div class="row">
              <div class="ricetta-field-title"><span>Codice ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">0300A-9999000022</span></div>
            </div>
            <div class="row prestazione-field">
              <div class="ricetta-field-title"><span>Prestazioni:</span></div>
              <div class="ricetta-field-value"><span>
                <ul class="prestazioni-list">
                  <li>TAMPONE MOLECOLARE</li>
                </ul>
              </span></div>
            </div>
            <div class="row">
              <div class="ricetta-field-title"><span>Data ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">10/09/2026</span></div>
            </div>
          </div>
          <div class="col-md-4 azioni">
            <button ng-click="ricettaCtrl.prenotaTampone(ricettaCtrl.ricetta)">Prenota</button>
          </div>
        </div>
      </li>
      <!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->
    </ul>
    """
    res = parse_ricette(html)
    assert len(res) == 2
    assert res[0]["prestazioni"] == ["VISITA FISIATRICA", "ELETTROMIOGRAFIA"]
    assert res[0]["prenotabile"] is True
    assert res[1]["stato"] == "Prescritta (Tampone)"
    assert res[1]["prenotabile"] is False
    assert res[1]["automatizzabile"] is False


def test_apri_tab_ricette_redirect_and_success(monkeypatch):
    from unittest.mock import MagicMock
    from services.ricette import apri_tab_ricette

    monkeypatch.setattr("time.sleep", lambda _s: None)

    # Case 1: Redirected to /public/homepage -> returns False
    drv_bad = MagicMock()
    drv_bad.current_url = "https://www.fascicolosanitario.regione.lombardia.it/public/homepage"
    assert apri_tab_ricette(drv_bad, wait_timeout=1) is False

    # Case 2: Authenticated on prenotaonline/riservata -> clicks Gestisci & returns True
    drv_ok = MagicMock()
    drv_ok.current_url = "https://www.fascicolosanitario.regione.lombardia.it/prenotaonline/riservata"
    drv_ok.execute_script.side_effect = [True, None, "rows"]
    assert apri_tab_ricette(drv_ok, wait_timeout=1, load_more=False) is True
    assert drv_ok.execute_script.call_count >= 2


def test_parse_ricette_prenotaonline_dettaglio_link_download():
    html = """
    <ul class="lista-ricette">
      <li ng-repeat="ricetta in listaRicetteAppuntamentiCtrl.ricette" class="ng-scope">
        <div class="row">
          <div class="col-md-8">
            <div class="row">
              <div class="ricetta-field-title"><span>Codice ricetta:</span></div>
              <div class="ricetta-field-value"><span class="ng-binding">0300A-4577571201</span></div>
            </div>
            <div class="row prestazione-field">
              <div class="ricetta-field-title"><span>Prestazioni:</span></div>
              <div class="ricetta-field-value"><span>
                <ul class="prestazioni-list"><li>VISITA ORTOPEDICA</li></ul>
              </span></div>
            </div>
          </div>
          <div class="col-md-4 azioni">
            <button ng-click="ricettaCtrl.prenotaAppuntamento(ricettaCtrl.ricetta)">Prenota</button>
            <button ng-click="ricettaCtrl.dettaglioRicetta(ricettaCtrl.ricetta)">Dettaglio</button>
          </div>
        </div>
      </li>
      <!-- end ngRepeat: ricetta in listaRicetteAppuntamentiCtrl.ricette -->
    </ul>
    """
    res = parse_ricette(html)
    assert len(res) == 1
    assert res[0]["link_download"] == (
        "https://www.fascicolosanitario.regione.lombardia.it"
        "/web/areaprivata/documenti/dettaglio/0300A4577571201"
        "?fromTab=1&trackTuttiIDocumentiRicetteDownloadOutcome=1"
    )



