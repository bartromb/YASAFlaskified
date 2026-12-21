"""Standaardbesluiten van de kliniek (21-12-2026): tien besluiten met ICD-10, en een parametertekst."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as webapp  # noqa: E402
import standard_conclusions as sc  # noqa: E402
from test_route_details import _psg  # noqa: E402

KLINIEK = ("normal", "mild_osas", "moderate_osas", "severe_osas", "plms", "bruxism",
           "cpap_controlled", "tecsa", "csa", "mslt")
TALEN = ("nl", "fr", "en", "de")


def _centraal(res, ahi, centrale_index):
    s = res["pneumo"]["respiratory"]["summary"]
    s.update(ahi_total=ahi, n_obstructive=2, n_central=40, n_mixed=0, central_index=centrale_index)
    return res


def test_de_tien_besluiten_van_de_kliniek_staan_er_in_vier_talen():
    for sleutel in KLINIEK:
        b = sc.STANDARD_CONCLUSIONS[sleutel]
        for taal in TALEN:
            assert b["title"][taal].strip() and len(b["text"][taal]) > 60, (sleutel, taal)
    assert list(sc.STANDARD_CONCLUSIONS)[:len(KLINIEK)] == list(KLINIEK), "volgorde van het document"


def test_icd10_staat_in_de_tekst_die_in_het_besluit_komt():
    codes = {"mild_osas": "G47.33", "moderate_osas": "G47.33", "severe_osas": "G47.33",
             "plms": "G47.61", "bruxism": "G47.63", "cpap_controlled": "G47.33", "tecsa": "G47.31",
             "csa": "G47.31", "mslt": "G47.41"}
    for sleutel, code in codes.items():
        for taal in TALEN:
            assert f"ICD-10: {code}" in sc.standard_text(sleutel, taal), (sleutel, taal)
    assert "ICD-10" not in sc.standard_text("normal", "nl")


def test_centrale_nacht_krijgt_centrale_slaapapneu_en_geen_osas():
    voorstel = webapp._applicable_conclusions(_centraal(_psg(), 22.0, 18.0))
    assert "csa" in voorstel and not [v for v in voorstel if v.endswith("_osas")]
    assert "csa" not in webapp._applicable_conclusions(_centraal(_psg(), 3.0, 2.5)), "onder 5 /u"
    assert "csa" not in webapp._applicable_conclusions(_psg(22.0)), "obstructieve nacht"


def test_titratie_met_lage_residuele_ahi_krijgt_goede_controle():
    res = _psg(2.0)
    res["study_type"] = "titration_psg_cpap"
    assert webapp._applicable_conclusions(res) == ["cpap_controlled"]
    res = _psg(9.0)
    res["study_type"] = "titration_psg_cpap"
    assert "cpap_controlled" not in webapp._applicable_conclusions(res)


def test_titratie_met_centrale_events_krijgt_tecsa_en_geen_centrale_slaapapneu():
    res = _centraal(_psg(), 12.0, 9.0)
    res["study_type"] = "titration_psg_cpap"
    voorstel = webapp._applicable_conclusions(res)
    assert "tecsa" in voorstel and "csa" not in voorstel and "cpap_controlled" not in voorstel
    assert "tecsa" not in webapp._applicable_conclusions(_centraal(_psg(), 12.0, 9.0)), "diagnostisch"


def test_bruxisme_en_mslt_worden_nooit_vanzelf_voorgesteld():
    for res in (_psg(2.0), _psg(40.0), _centraal(_psg(), 22.0, 18.0)):
        assert not {"bruxism", "mslt"} & set(webapp._applicable_conclusions(res))


def test_parametertekst_noemt_wat_er_is_en_zwijgt_over_wat_ontbreekt():
    res = _psg(22.4)
    res["sleep_statistics"]["stats"].update(TIB=480.0, SOL=12.0, Lat_REM=95.0,
                                            **{"%N1": 8.0, "%N2": 52.0, "%N3": 18.0, "%REM": 22.0})
    res["pneumo"]["respiratory"]["summary"].update(obstructive_index=10.1, central_index=0.4,
                                                   mixed_index=0.0, hypopnea_index=11.9)
    res["pneumo"]["spo2"] = {"success": True, "summary": {"odi_3pct": 19.5, "min_spo2": 81.0,
                                                           "baseline_spo2": 95.2, "pct_below_90": 3.1}}
    res["pneumo"].pop("arousal", None)
    res["pneumo"].pop("heart_rate", None)
    tekst = sc.parameter_text(res, "nl")
    for stuk in ("AHI: 22.4 /u", "slaapefficiëntie: 90.0 %", "REM-latentie: 83.0 min", "ODI (3 %): 19.5 /u",
                 "laagste SpO2: 81.0 %", "PLM-index: 3.0 /u", "N3 18.0 %"):
        assert stuk in tekst, (stuk, tekst)
    for fout in ("None", "nan", "Arousal-index"):
        assert fout not in tekst, (fout, tekst)


def test_parametertekst_van_een_polygrafie_draagt_geen_slaapmaten():
    res = _psg(22.4)
    res["is_polygraphy"] = True
    tekst = sc.parameter_text(res, "nl")
    assert "REI: 22.4 /u" in tekst and "polygrafie" in tekst.lower()
    for fout in ("slaapefficiëntie", "REM-latentie", "AHI:", "slaaptijd"):
        assert fout not in tekst, (fout, tekst)


def test_parametertekst_zonder_ademhalingsanalyse_noemt_geen_ahi():
    res = _psg()
    res["pneumo"]["respiratory"] = {"success": False, "error": "geen flowkanaal"}
    assert "AHI" not in sc.parameter_text(res, "nl")


def test_parametertekst_bestaat_in_vier_talen_zonder_patientgegevens():
    res = _psg(22.4)
    res["patient_info"] = {"name": "Achternaam Voornaam", "bmi": 31.0}
    for taal in TALEN:
        tekst = sc.parameter_text(res, taal)
        assert "22.4" in tekst and "Achternaam" not in tekst, taal
    assert "AHI: 22.4 /h" in sc.parameter_text(res, "en")


def test_besluitpagina_krijgt_titels_teksten_en_parametertekst():
    uit = sc.conclusion_payload(_psg(22.4), "nl")
    assert uit["titles"]["csa"] == "Centrale slaapapneu"
    assert set(uit["titles"]) == set(uit["all_standards"]) == set(sc.STANDARD_CONCLUSIONS)
    assert "AHI: 22.4 /u" in uit["parameter_text"]
    assert uit["applicable"] == ["moderate_osas"]
    assert sc.conclusion_payload(_psg(22.4), "xx")["titles"]["csa"] == "Central sleep apnea"


def test_de_route_geeft_dezelfde_velden_door():
    import inspect
    bron = inspect.getsource(webapp.api_get_conclusion)
    assert "conclusion_payload" in bron
    assert webapp._applicable_conclusions is sc.applicable_conclusions


def test_parametertekst_noemt_rugligging_alleen_bij_herkende_houdingscodering():
    res = _psg(22.4)
    res["pneumo"]["respiratory"]["summary"]["phenotypes"] = {
        "positional_osa": {"flag": True, "ahi_supine": 38.6, "ahi_non_supine": 13.9}}
    res["pneumo"]["position"] = {"success": True, "summary": {"position_mapping_method": "coded"}}
    assert "in rugligging: 38.6 /u, niet in rugligging: 13.9 /u" in sc.parameter_text(res, "nl")
    res["pneumo"]["position"]["summary"]["position_mapping_method"] = "ordinal"
    assert "rugligging" not in sc.parameter_text(res, "nl")
