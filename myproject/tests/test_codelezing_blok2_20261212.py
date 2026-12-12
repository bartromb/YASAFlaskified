"""
tests/test_codelezing_blok2_20261212.py — fouten op het verslag (codelezing 11-12-2026, deel B).

Elke toets maakt een volledig verslag uit een synthetische nacht en leest de tekst terug.
"""
import pytest
from _synth import load, pdf_text

# ══════════════════════════════════════════════════════════════
#  1. Vrije tekst van de arts en waarden uit de EDF-kop
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("veld", ["diagnosis", "comments"])
@pytest.mark.parametrize("tekst", [
    "Geen OSAS (AHI<5). Zie <brief huisarts> voor follow-up",
    "ESS 14 <normaal: nee> advies CPAP",
    "Overleg P&O gepland",
    "SpO2 <b90% gedurende 12 min",
    "losse <i> en <br> tekens",
])
def test_vrije_tekst_staat_letterlijk_op_het_verslag(tmp_path, veld, tekst):
    d = load("psg")
    d["patient_info"][veld] = tekst
    assert tekst in pdf_text(d, tmp_path)


@pytest.mark.parametrize("veld", ["indication", "scorer", "patient_name", "referring_physician",
                                  "institution", "patient_id", "verified_by"])
def test_kopvelden_met_vishaken_breken_het_verslag_niet(tmp_path, veld):
    d = load("psg")
    d["patient_info"].update(verified_role="arts")
    d["patient_info"][veld] = "A<B & C>D"
    assert "A<B & C>D" in pdf_text(d, tmp_path)


def test_kanaalnaam_met_vishaak_breekt_het_verslag_niet(tmp_path):
    d = load("psg")
    d["edf_channels"] = ["EEG <C4-A1>", "Flow & druk"] + list(d["edf_channels"])
    tekst = pdf_text(d, tmp_path)
    assert "EEG <C4-A1>" in tekst and "Flow & druk" in tekst


def test_besluit_over_meerdere_regels_blijft_meerdere_regels(tmp_path):
    d = load("psg")
    d["patient_info"]["diagnosis"] = "Eerste regel.\nTweede regel."
    import generate_pdf_report as g
    assert g._vrije_tekst("a\nb <c>") == "a<br/>b &lt;c&gt;"
    assert "Eerste regel. Tweede regel." in pdf_text(d, tmp_path)


def test_verslag_maken_wijzigt_de_opgeslagen_tekst_niet(tmp_path):
    d = load("psg")
    d["patient_info"]["diagnosis"] = "AHI<5 & stabiel"
    pdf_text(d, tmp_path)
    assert d["patient_info"]["diagnosis"] == "AHI<5 & stabiel"


def test_rapporteditor_toont_een_mislukt_verslag_als_fout():
    import os
    with open(os.path.join(os.path.dirname(__file__), "..", "templates", "report_editor.html")) as f:
        html = f.read()
    blok = html[html.index('if (result.status === "ok")'):]
    blok = blok[:blok.index("} else if (result.busy)")]
    assert "!result.pdf_regenerated" in blok and "saved_pdf_error" in blok


# ══════════════════════════════════════════════════════════════
#  2. FHIR-export
# ══════════════════════════════════════════════════════════════

JOB = "77777777-7777-4777-8777-777777777777"


def _fhir(d):
    import json

    from fhir_export import results_to_fhir
    bundel = results_to_fhir(d, JOB)
    rapport = next(e["resource"] for e in bundel["entry"]
                   if e["resource"]["resourceType"] == "DiagnosticReport")
    return bundel, rapport, json.dumps(bundel, ensure_ascii=False)


def _obstructief(d, ahi, n_o=40, n_c=0):
    s = d["pneumo"]["respiratory"]["summary"]
    s.update(ahi_total=ahi, oahi=ahi, n_obstructive=n_o, n_central=n_c, n_mixed=0)
    return d


def test_fhir_geeft_geen_behandeladvies():
    d = load("psg")                      # AHI 4,2; SE onder 85 %; CSR-detector sloeg aan
    d["pneumo"]["cheyne_stokes"].update(csr_detected=True, criteria_met=False)
    d["pneumo"]["plm"] = {"success": True, "summary": {"plm_index": 40.0}}
    _, rapport, tekst = _fhir(_obstructief(d, 35.0))
    for woord in ("Treatment", "CBT-I", "Cardiology", "CPAP", "ferritin", "MAD", "ASV"):
        assert woord not in tekst, woord


def test_fhir_conclusie_is_die_van_het_verslag(tmp_path):
    d = load("psg")
    _, rapport, _ = _fhir(d)
    import generate_pdf_report as g
    rsum = d["pneumo"]["respiratory"]["summary"]
    zin = g._auto_conclusion(rsum, d["pneumo"], d["pneumo"]["spo2"]["summary"], "en",
                             index_label="AHI")
    assert zin and "&lt;" in zin                      # de PDF-zin draagt opmaak
    assert "No significant sleep apnea (AHI < 5/h)" in rapport["conclusion"]
    assert "&lt;" not in rapport["conclusion"]


def test_fhir_draagt_het_besluit_van_de_arts():
    d = load("psg")
    d["patient_info"]["diagnosis"] = "Geen OSAS. Controle over 1 jaar."
    assert "Geen OSAS. Controle over 1 jaar." in _fhir(d)[1]["conclusion"]


def test_fhir_zonder_berekenbare_ahi_geeft_geen_code_en_geen_nepwaarde():
    d = load("psg")
    s = d["pneumo"]["respiratory"]["summary"]
    s.update(ahi_total=None, oahi=None, indices_computable=False,
             index_unavailable_reason="no artefact-free sleep")
    bundel, rapport, tekst = _fhir(d)
    assert "No diagnosis" not in tekst and "conclusionCode" not in rapport
    assert "\"valueString\": \"—\"" not in tekst and "Onbekend" not in tekst and "= —" not in tekst
    ahi = next(o for o in rapport["contained"] if "AHI" in str(o.get("code")))
    assert "valueQuantity" not in ahi and "dataAbsentReason" in ahi


def test_fhir_codeert_een_normale_nacht_niet_als_diagnose():
    _, rapport, tekst = _fhir(load("psg"))
    assert "conclusionCode" not in rapport and "No diagnosis" not in tekst


def test_fhir_codeert_alleen_obstructief_als_het_verslag_osas_zegt():
    _, obstr, _ = _fhir(_obstructief(load("psg"), 20.0))
    assert obstr["conclusionCode"][0]["coding"][0]["code"] == "230492006"
    _, centraal, tekst = _fhir(_obstructief(load("psg"), 20.0, n_o=2, n_c=40))
    assert "conclusionCode" not in centraal and "obstructive sleep apnea" not in tekst
    _, pg, tekst_pg = _fhir(_obstructief(load("polygrafie"), 20.0))
    assert "conclusionCode" not in pg


def test_fhir_gebruikt_geen_nederlandse_ernstwoorden():
    for ahi in (2.0, 8.0, 20.0, 40.0):
        tekst = _fhir(_obstructief(load("psg"), ahi))[2]
        for woord in ("Normaal", "Matig", "Ernstig"):
            assert woord not in tekst, (ahi, woord)


def test_fhir_datum_is_de_opnamedatum_niet_de_analysedatum():
    d = load("psg")
    d["meta"]["recording_start"] = "2025-03-04T22:15:00"
    d["meta"]["analysis_timestamp"] = "2026-06-07T10:00:00"
    _, rapport, tekst = _fhir(d)
    assert rapport["effectiveDateTime"] == "2025-03-04" and "2026-06-07" not in tekst

    d["meta"]["recording_start"] = None
    _, rapport, tekst = _fhir(d)
    assert "effectiveDateTime" not in rapport and "2026-06-07" not in tekst


def test_fhir_verwijzingen_wijzen_naar_ingesloten_observaties():
    _, rapport, _ = _fhir(load("psg"))
    ingesloten = {"#" + r["id"] for r in rapport["contained"]}
    assert rapport["result"] and all(r["reference"] in ingesloten for r in rapport["result"])
    assert rapport["subject"]["reference"] in ingesloten


# ══════════════════════════════════════════════════════════════
#  5. Resultatenpagina
# ══════════════════════════════════════════════════════════════

import json  # noqa: E402
import re  # noqa: E402

from app import app  # noqa: E402
from test_job_access import JOB_A, _login, env  # noqa: E402, F401


def _pagina(env, d):  # noqa: F811
    d["owner_username"], d["site_id"] = "alice", env["site_a"]
    with open(env["results_path"], "w") as f:
        json.dump(d, f)
    with app.test_client() as client:
        _login(client, "alice")
        resp = client.get(f"/results/{JOB_A}")
    assert resp.status_code == 200
    return " ".join(re.sub(r"<[^>]+>", " ", resp.get_data(as_text=True)).split())


def test_pagina_toont_stadia_als_percentage_niet_als_minuten(env):  # noqa: F811
    tekst = _pagina(env, load("psg"))            # N2: 26,5 min = 46,5 %
    assert "46.5 % N2" in tekst and "26.5 % N2" not in tekst
    assert "25.4 % REM" in tekst


def test_pagina_toont_een_ontbrekende_ahi_niet_als_nul(env):  # noqa: F811
    d = load("psg")
    s = d["pneumo"]["respiratory"]["summary"]
    s.update(ahi_total=None, oahi=None, severity=None, indices_computable=False,
             index_unavailable_reason="no artefact-free sleep")
    with open(env["results_path"], "w") as f:
        json.dump(dict(d, owner_username="alice", site_id=env["site_a"]), f)
    with app.test_client() as client:
        _login(client, "alice")
        html = client.get(f"/results/{JOB_A}").get_data(as_text=True)
    kaart = html[html.index("AHI / OAHI kaarten") if "AHI / OAHI kaarten" in html
                 else html.index('id="ahi-kaart"'):][:900]
    assert "0.0" not in kaart and "—" in kaart and "border-success" not in kaart
    assert "no artefact-free sleep" in html


def test_pagina_toont_een_gemeten_nul_als_nul(env):  # noqa: F811
    tekst = _pagina(env, load("psg"))            # obstructieve index 0,0, AHI REM 0,0
    assert "(index: 0.0)" in tekst and "AHI REM 0.0" in tekst


def test_pagina_noemt_de_index_van_een_polygrafie_rei(env):  # noqa: F811
    tekst = _pagina(env, load("polygrafie"))
    assert "REI (/u)" in tekst and "AHI (/u)" not in tekst and "AHI totaal" not in tekst
    assert "AHI REM" not in tekst and "AHI NREM" not in tekst


def test_pagina_geeft_een_korte_split_night_geen_ernstklasse(env):  # noqa: F811
    d = load("splitnight")                       # 25 min slaap vóór CPAP: niet betrouwbaar
    with open(env["results_path"], "w") as f:
        json.dump(dict(d, owner_username="alice", site_id=env["site_a"]), f)
    with app.test_client() as client:
        _login(client, "alice")
        html = client.get(f"/results/{JOB_A}").get_data(as_text=True)
    kaart = html[html.index('id="ahi-kaart"'):][:900]
    assert "border-secondary" in kaart and "border-success" not in kaart
    assert "split-night" in html.lower()


def test_pagina_toont_bij_een_betrouwbare_split_het_diagnostische_deel(env):  # noqa: F811
    d = load("splitnight")
    seg = d["pneumo"]["split_night"]["segments"]["diagnostic"]
    seg.update(reliable=True, ahi=44.7, ahi_incl_uncertain=44.7)
    d["pneumo"]["respiratory"]["summary"]["phenotypes"] = {
        "positional_osa": {"flag": True, "ahi_supine": 30.0, "ahi_non_supine": 2.0},
        "rem_predominant": {"flag": True, "rem_ahi": 20.0, "nrem_ahi": 2.0, "rem_nrem_ratio": 10}}
    with open(env["results_path"], "w") as f:
        json.dump(dict(d, owner_username="alice", site_id=env["site_a"]), f)
    with app.test_client() as client:
        _login(client, "alice")
        html = client.get(f"/results/{JOB_A}").get_data(as_text=True)
    kaart = html[html.index('id="ahi-kaart"'):][:900]
    assert "44.7" in kaart and "border-danger" in kaart
    assert "supine 30.0" not in html and "REM 20.0 / NREM 2.0" not in html


def test_pagina_beweert_geen_posa_bij_niet_herkende_houdingscodering(env):  # noqa: F811
    d = load("polygrafie")
    assert "supine 17.0" in _pagina(env, d)
    d["pneumo"]["position"]["summary"]["position_mapping_method"] = "levels"
    assert "supine 17.0" not in _pagina(env, d)


def test_gedeelde_helpers():
    from result_shape import fmt_index, respiratory_view, severity_tone
    assert fmt_index(None) == "—" and fmt_index(0.0) == "0.0" and fmt_index(float("nan")) == "—"
    assert severity_tone(None) == "secondary" and severity_tone(4.9) == "success"
    assert respiratory_view(load("polygrafie"))["idx"] == "REI"
    kort = respiratory_view(load("splitnight"))
    assert kort["headline_kind"] == "split_short" and kort["tone"] == "secondary"


# ══════════════════════════════════════════════════════════════
#  3. Na een manuele eventcorrectie: één AHI met een ernstklasse
# ══════════════════════════════════════════════════════════════

def _gecorrigeerd(d):
    resp = d["pneumo"]["respiratory"]
    resp["summary_before_manual_edit"] = dict(resp["summary"])
    resp["summary"].update(ahi_total=10.5, oahi=8.4, n_obstructive=6, n_ah_total=10,
                           obstructive_index=6.3, severity="mild")
    resp["manually_corrected"] = True
    d.setdefault("analysis_warnings", []).append({
        "code": "events_manually_edited", "severity": "info",
        "message": "Events zijn manueel gecorrigeerd (Obstructieve apneu +6). De AHI, de OAHI "
                   "en de RDI zijn daarop aangepast; de rest dateert van vóór de correctie."})
    return d


def test_na_correctie_draagt_de_criteriumtabel_geen_tweede_ernstklasse(tmp_path):
    d = _gecorrigeerd(load("psg"))
    d["pneumo"]["respiratory"]["summary"]["ahi_rule"] = {"verdict": "v3_recommended", "conform": True}
    tekst = pdf_text(d, tmp_path)
    assert "AHI = 10.5" in tekst
    rij = tekst[tekst.index("Regel 1A"):][:160]
    assert "4.2 /u" in rij and "Normaal" not in rij
    assert "vóór de manuele correctie" in tekst


def test_waarschuwing_manuele_correctie_volgt_de_taal_van_het_verslag(tmp_path):
    tekst = pdf_text(_gecorrigeerd(load("psg")), tmp_path, lang="en")
    assert "Events zijn manueel gecorrigeerd" not in tekst
    assert "manually corrected" in tekst


# ══════════════════════════════════════════════════════════════
#  4. Het label van de hypopneuregel volgt wat de bibliotheek meldt
# ══════════════════════════════════════════════════════════════

def test_verslag_noemt_de_arousaltak_niet_als_die_uit_staat(tmp_path):
    d = load("psg")
    assert d["pneumo"]["respiratory"]["summary"]["ahi_rule"]["verdict"] == "desat_only"
    tekst = pdf_text(d, tmp_path)
    assert "óf arousal" not in tekst
    assert "arousaltak niet actief" in tekst
    assert "AASM Rule 1A + 1B" not in tekst and "conform AASM Rule 1A/1B" not in tekst
    assert "hersteld via Regel 1A" not in tekst


@pytest.mark.parametrize("regel", [{"verdict": "v3_recommended", "conform": True}, None])
def test_verslag_houdt_het_regel_1a_label_als_de_tak_aan_staat_of_onbekend_is(tmp_path, regel):
    d = load("psg")
    if regel is None:
        d["pneumo"]["respiratory"]["summary"].pop("ahi_rule")
    else:
        d["pneumo"]["respiratory"]["summary"]["ahi_rule"] = regel
    tekst = pdf_text(d, tmp_path)
    assert "óf arousal" in tekst and "arousaltak niet actief" not in tekst
    assert "AASM Rule 1A + 1B" in tekst


# ══════════════════════════════════════════════════════════════
#  7. Polygrafieverslag zonder AHI-, TST-, PSG- en arousal-etiketten
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("lang", ["nl", "en", "fr", "de"])
def test_polygrafieverslag_draagt_geen_psg_etiketten(tmp_path, lang):
    tekst = pdf_text(load("polygrafie"), tmp_path, lang=lang)
    zonder_voet = tekst.replace("| AASM |", "")
    for patroon in (r"\bAHI\b", r"\bIAH\b", r"\bTST\b", r"YASA AI", r"via YASA",
                    r"[Aa]rousal", r"micro-éveil", r"\bPSG\b(?!-IPA)"):
        gevonden = re.findall(r".{40}" + patroon + r".{30}", zonder_voet)
        # "i.p.v. TST" in de REI-uitleg en de arousaldrempel van het endotypeblok mogen blijven.
        gevonden = [g for g in gevonden
                    if not re.search(r"TIB\)|[Aa]rousaldrempel|arousal threshold|Edwards|"
                                     r"Weckschwelle|seuil d", g)]
        assert not gevonden, (patroon, gevonden[:3])
    assert "REI" in tekst


def test_psg_verslag_houdt_zijn_etiketten(tmp_path):
    tekst = pdf_text(load("psg"), tmp_path)
    assert "AASM-scoring via YASA" in tekst and "YASA AI-slaapstaging" in tekst
    assert "% van slaaptijd (TST)" in tekst and "AHI" in tekst


# ══════════════════════════════════════════════════════════════
#  8. Split-night met een te kort diagnostisch deel
# ══════════════════════════════════════════════════════════════

def test_korte_split_night_besluit_niet_geen_slaapapneu(tmp_path):
    d = load("splitnight")              # 25 min slaap vóór CPAP; nacht-AHI 4,2; zonder CPAP 9,6
    tekst = pdf_text(d, tmp_path, lang="en")
    assert "No significant sleep apnea" not in tekst
    assert "AHI (Normal)" not in tekst and "→ Normal" not in tekst
    assert "too little sleep" in tekst and "9.6" in tekst
    assert "is not shown here" not in tekst            # de kop toont de nacht-AHI wél
    assert "carries no severity class" in tekst
    import generate_pdf_report as g
    zin = g._auto_conclusion(d["pneumo"]["respiratory"]["summary"], d["pneumo"],
                             d["pneumo"]["spo2"]["summary"], "en")
    assert "Split-night" in zin and "4.2" in zin and "9.6" not in zin   # geen onbetrouwbaar getal


def test_betrouwbare_split_night_blijft_op_het_diagnostische_deel_rusten(tmp_path):
    d = load("splitnight")
    d["pneumo"]["split_night"]["segments"]["diagnostic"].update(
        reliable=True, ahi=44.7, ahi_incl_uncertain=44.7)
    d["pneumo"]["split_night"].setdefault("summaries", {}).setdefault("diagnostic", {}).update(
        ahi_total=44.7, ahi_incl_uncertain=44.7)
    tekst = pdf_text(d, tmp_path, lang="en")
    assert "44.7" in tekst and "without CPAP" in tekst


def test_waarschuwingsteken_dat_het_lettertype_niet_kent_is_weg():
    from i18n import TRANSLATIONS
    for sleutel in ("pdf_split_short", "pdf_pos_uncoded"):
        for taal, tekst in TRANSLATIONS[sleutel].items():
            assert "⚠" not in tekst, (sleutel, taal)


def test_excel_meldt_de_split_night(tmp_path):
    from generate_excel_report import generate_excel_report
    from openpyxl import load_workbook
    uit = tmp_path / "x.xlsx"
    generate_excel_report(load("splitnight"), str(uit))
    ws = load_workbook(str(uit))["Ademhaling"]
    rijen = {str(r[0].value): r[1].value for r in ws.iter_rows() if r[0].value}
    assert any("hele nacht" in k for k in rijen), list(rijen)
    assert rijen.get("AHI diagnostisch deel (vóór CPAP)") == 9.6
    assert rijen.get("AHI onder therapie") == 0.0
    assert "te weinig slaap" in str(rijen.get("Split-night"))

    generate_excel_report(load("psg"), str(uit))
    ws = load_workbook(str(uit))["Ademhaling"]
    etiketten = [str(r[0].value) for r in ws.iter_rows() if r[0].value]
    assert "AHI" in etiketten and not any("Split" in e for e in etiketten)


def test_fhir_codeert_een_split_night_niet():
    d = _obstructief(load("splitnight"), 20.0)
    _, rapport, tekst = _fhir(d)
    assert "conclusionCode" not in rapport
    assert "Split-night" in rapport["conclusion"]


# ══════════════════════════════════════════════════════════════
#  18. Leeftijd en geslacht
# ══════════════════════════════════════════════════════════════

def test_leeftijd_is_die_op_de_opnamedatum(tmp_path):
    d = load("psg")                                   # geboren 1960-03-15
    d["meta"]["recording_start"] = "2020-03-14T22:00:00"
    assert "59 jaar" in pdf_text(d, tmp_path)
    d["meta"]["recording_start"] = "2020-03-15T22:00:00"
    assert "60 jaar" in pdf_text(d, tmp_path)


def test_leeftijd_leest_ook_dag_maand_jaar():
    import datetime

    import generate_pdf_report as g
    op = datetime.date(2020, 6, 1)
    assert g._age_at("1960-03-15", op) == 60
    assert g._age_at("15-03-1960", op) == 60 and g._age_at("15/03/1960", op) == 60
    assert g._age_at("onbekend", op) is None and g._age_at("1960-03-15", None) is None
    assert g._age_at("2030-01-01", op) is None        # geboren na de opname: geen leeftijd


def test_zonder_opnamedatum_valt_de_leeftijd_terug_op_de_analysedatum(tmp_path):
    d = load("psg")
    d["meta"]["recording_start"] = None
    d["pneumo"]["meta"]["patient_info"]["recording_date"] = None
    d["meta"]["analysis_timestamp"] = "2021-01-01T00:00:00"
    assert "60 jaar" in pdf_text(d, tmp_path)


@pytest.mark.parametrize("ruw", ["M", "m", "Man", "male"])
def test_geslacht_volgt_de_taal_van_het_verslag(tmp_path, ruw):
    import generate_pdf_report as g
    assert g._sex_label(ruw, "nl") == "Man" and g._sex_label(ruw, "en") == "Male"
    assert g._sex_label(ruw, "fr") == "Homme" and g._sex_label(ruw, "de") == "Männlich"
    assert g._sex_label("V", "en") == "Female" and g._sex_label("F", "nl") == "Vrouw"
    assert g._sex_label("X", "nl") == "X" and g._sex_label("", "nl") == "—"


# ══════════════════════════════════════════════════════════════
#  6. Het conclusievoorstel
# ══════════════════════════════════════════════════════════════

def _voorstel(env, d):  # noqa: F811
    d["owner_username"], d["site_id"] = "alice", env["site_a"]
    with open(env["results_path"], "w") as f:
        json.dump(d, f)
    with app.test_client() as client:
        _login(client, "alice")
        with client.session_transaction() as s:
            s["lang"] = "nl"
        return client.get(f"/api/results/{JOB_A}/conclusion").get_json()


def test_voorstel_is_de_beschrijvende_zin_van_het_verslag_zonder_behandeladvies(env):  # noqa: F811
    d = _obstructief(load("psg"), 20.0)
    uit = _voorstel(env, d)
    assert uit["auto_conclusion"].startswith("Matig OSAS (AHI 20.0")
    for woord in ("CPAP", "Behandelingssuggesties", "CGT-i", "MRA"):
        assert woord not in uit["auto_conclusion"], woord
    assert "&lt;" not in uit["auto_conclusion"] and "<" not in uit["auto_conclusion"]


def test_voorstel_noemt_een_centrale_nacht_niet_obstructief(env):  # noqa: F811
    d = _obstructief(load("psg"), 20.0, n_o=2, n_c=40)
    uit = _voorstel(env, d)
    assert "CSAS" in uit["auto_conclusion"]
    assert not any(k.endswith("_osas") for k in uit["applicable"]), uit["applicable"]


def test_voorstel_bij_split_night_en_titratie_draagt_geen_osas_standaardbesluit(env):  # noqa: F811
    d = _obstructief(load("splitnight"), 20.0)
    assert not any(k.endswith("_osas") for k in _voorstel(env, d)["applicable"])
    d = _obstructief(load("psg"), 20.0)
    d["study_type"] = "titration_psg_cpap"
    assert not any(k.endswith("_osas") for k in _voorstel(env, d)["applicable"])


def test_obstructieve_nacht_houdt_haar_standaardbesluit_als_keuze(env):  # noqa: F811
    assert "moderate_osas" in _voorstel(env, _obstructief(load("psg"), 20.0))["applicable"]


def test_editors_vullen_het_besluit_niet_vooraf_in():
    import os
    basis = os.path.join(os.path.dirname(__file__), "..", "templates")
    with open(os.path.join(basis, "results_extended.html")) as f:
        assert "data.manual_conclusion || data.auto_conclusion" not in f.read()
    with open(os.path.join(basis, "report_editor.html")) as f:
        html = f.read()
    assert "cData.manual_conclusion || autoConclusion" not in html
    assert 'cData.manual_conclusion || ""' in html
