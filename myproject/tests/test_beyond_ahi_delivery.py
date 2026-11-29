"""Rapportmaten voorbij de AHI (psgscoring 0.40.0) op het leveringsoppervlak.

psgscoring levert vanaf 0.40.0: ΔHR volgens Azarbarzin
(``heart_rate.summary.event_delta_hr_bpm``), de hypoxic burden uit de oximetrie
alleen (``hypoxic_burden_variants``), de arousal burden (``arousal_burden``) en
de endotype-aanwijzingen (``endotype_clues``). Een veld dat de bibliotheek maakt
is pas geleverd als het verslag het leest: hier wordt de PDF echt gerenderd en
de tekstlaag teruggelezen, met en zonder elk veld. Resultaten van vóór 0.40.0
kennen de velden niet: dan hoort er niets te staan en niets te falen.

De referentie "≤ 25 %" bij de ventilatory burden is weg: die grens hoort bij het
algoritme van Parekh e.a. (AJRCCM 2023) en is voor de berekening van psgscoring
niet aangetoond (psgscoring/docs/voorbij_de_ahi_20261129.md).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402

TEMPLATE = (Path(__file__).resolve().parent.parent / "templates"
            / "results_extended.html").read_text(encoding="utf-8")


def _basis(**kw):
    return _results(hypoxic_burden=31.2, hb_method="azarbarzin", vb=27.4, **kw)


def _clues(score=3, flag=True, reason=None, caveat=None):
    return {
        "low_arousal_threshold": {
            "score": score, "flag": flag, "reason": reason, "caveat": caveat,
            "criteria": {}, "method": "edwards2014",
            "evidence": "validated_score",
            "inputs": {"ahi": 22.0, "nadir_spo2": 90.0,
                       "hypopnea_fraction_pct": 100.0, "n_uncertain_apnea": 0}},
        "high_loop_gain": {"central_mixed_fraction_pct": 4.0, "csr_minutes": 0,
                           "nrem_rem_ahi_ratio": 1.27, "nrem_predominant": False,
                           "evidence": "descriptive"},
        "collapsibility": {"apnea_fraction_pct": 12.0,
                           "obstructive_apnea_fraction_pct": 8.0,
                           "positional_osa": True, "evidence": "descriptive"},
        "muscle_responsiveness": {"rem_nrem_ahi_ratio": 0.79,
                                  "rem_nrem_similar": True,
                                  "evidence": "descriptive"},
        "event_duration": {"all": {"n": 30, "mean_s": 21.4, "median_s": 19.0},
                           "apnea": {"n": 0, "mean_s": None, "median_s": None},
                           "hypopnea": {"n": 30, "mean_s": 21.4,
                                        "median_s": 19.0}},
        "note": "…", "reason": None,
    }


def _vol(res):
    p = res["pneumo"]
    p["endotype_clues"] = _clues()
    p["arousal_burden"] = {"arousal_burden_pct": 7.42, "n_arousals": 180,
                           "method": "shahrbabaki2021", "reason": None}
    p["hypoxic_burden_variants"] = {
        "oximetry": {"hypoxic_burden": 48.7, "drop_pct": 2.0,
                     "method": "esmaeili2023_oximetry"},
        "oximetry_3pct": {"hypoxic_burden": 33.1, "drop_pct": 3.0},
        "percentile": {"hypoxic_burden": 61.0},
        "azarbarzin": {"hypoxic_burden": 31.2}}
    p.setdefault("heart_rate", {"success": True, "summary": {}})
    p["heart_rate"]["success"] = True
    p["heart_rate"].setdefault("summary", {}).update(
        {"avg_hr": 62.0, "min_hr": 48.0, "max_hr": 95.0, "hr_source": "pulse",
         "hr_reliable": True, "event_delta_hr_bpm": 8.6,
         "event_delta_hr_method": "azarbarzin2021", "event_delta_hr_n": 28})
    return res


# ── PDF ──────────────────────────────────────────────────────────────────

def test_pdf_toont_de_endotype_aanwijzingen(tmp_path):
    txt = _render(_vol(_basis()), tmp_path)
    assert "Endotype-aanwijzingen" in txt
    assert "Edwards-score 3/3" in txt
    assert "Arousaldrempel" in txt and "Loop gain" in txt
    assert "geen biomarkers" in txt
    assert "Eventduur" in txt and "19" in txt


def test_pdf_toont_delta_hr_arousal_burden_en_oximetrie_burden(tmp_path):
    txt = _render(_vol(_basis()), tmp_path)
    assert "8.6 bpm" in txt
    assert "Arousal burden" in txt and "7.4 %" in txt
    assert "oximetrie alleen" in txt and "48.7" in txt


def test_pdf_zonder_de_nieuwe_velden_toont_niets_en_faalt_niet(tmp_path):
    """Resultaten van vóór psgscoring 0.40.0."""
    txt = _render(_basis(), tmp_path)
    for woord in ("Endotype-aanwijzingen", "Edwards", "Arousal burden",
                  "oximetrie alleen", "delta-HR"):
        assert woord not in txt, woord
    assert "Hypoxic burden" in txt


def test_pdf_edwards_score_zonder_getal_toont_de_reden(tmp_path):
    res = _vol(_basis())
    res["pneumo"]["endotype_clues"] = _clues(
        score=None, flag=None, reason="geen oximetrie: de laagste SpO2 ontbreekt")
    txt = _render(res, tmp_path)
    assert "Edwards-score niet te bepalen" in txt
    assert "None/3" not in txt


def test_pdf_toont_het_voorbehoud_bij_niet_onderverdeelde_apneus(tmp_path):
    res = _vol(_basis())
    res["pneumo"]["endotype_clues"] = _clues(
        caveat="40 apneus zijn niet onderverdeeld en vallen buiten de AHI")
    assert "niet onderverdeeld" in _render(res, tmp_path)


def test_pdf_velden_op_none_geven_geen_none_in_het_verslag(tmp_path):
    res = _vol(_basis())
    res["pneumo"]["arousal_burden"] = {"arousal_burden_pct": None,
                                       "reason": "geen arousalscoring"}
    res["pneumo"]["heart_rate"]["summary"]["event_delta_hr_bpm"] = None
    res["pneumo"]["hypoxic_burden_variants"]["oximetry"]["hypoxic_burden"] = None
    txt = _render(res, tmp_path)
    assert "None" not in txt
    assert "Arousal burden" not in txt
    assert "oximetrie alleen" not in txt


def test_ventilatory_burden_zonder_referentie_en_zonder_aandachtspunt(tmp_path):
    txt = _render(_basis(), tmp_path)
    assert "27.4 %" in txt
    assert "≤ 25" not in txt
    assert "Verhoogde ventilatoire last" not in txt


# ── Resultatenpagina: bronwacht ──────────────────────────────────────────

def test_resultatenpagina_leest_de_nieuwe_velden_achter_een_controle():
    assert "event_delta_hr_bpm" in TEMPLATE
    assert "arousal_burden_pct" in TEMPLATE
    assert "low_arousal_threshold" in TEMPLATE
    assert "(≤ 25%)" not in TEMPLATE
