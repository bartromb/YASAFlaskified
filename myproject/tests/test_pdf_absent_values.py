"""Een waarde die er niet is, mag in het verslag geen nul, geen "None" en geen "normaal" worden.

Codecontrole 03-12-2026. Op productie droegen 36 nachten zonder apneus "Gem. apnea-duur None s"
en zes PSG's zonder REM-periode "None min". Zwaarder: een AHI die niet berekend kon worden
(noemer nul, of een mislukte ademhalingsstap) werd in sectie 8 "AHI = 0.0 → Normaal" en in de
automatische conclusie "Geen significante slaapapneu".
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generate_pdf_report as gpr  # noqa: E402
from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402


def _rsum(res):
    return res["pneumo"]["respiratory"]["summary"]


def test_geen_none_in_het_verslag_van_een_nacht_zonder_apneus_of_rem(tmp_path):
    res = _results()
    _rsum(res).update(avg_apnea_dur_s=None, max_apnea_dur_s=0.0, n_apnea_total=0)
    res["rem"] = {"success": True, "summary": {"n_rem_periods": 0, "rem_duration_min": 0.0,
                                               "mean_rem_period_min": None,
                                               "longest_rem_period_min": None}}
    res["pneumo"]["spo2"]["summary"].update(odi_3pct=None, odi_4pct=None)
    res["pneumo"].setdefault("arousal", {"success": True, "summary": {}})
    res["pneumo"]["arousal"]["success"] = True
    res["pneumo"]["arousal"].setdefault("summary", {})["arousal_index"] = None

    txt = _render(res, tmp_path)

    assert "None" not in txt


def _niet_berekenbaar():
    res = _results()
    _rsum(res).update(ahi_total=None, oahi=None, rdi=None, rera_index=None, ahi_rem=None,
                      ahi_nrem=None, index_denominator_h=0, indices_computable=False,
                      index_unavailable_reason="geen slaapepochs over na artefactuitsluiting")
    return res


def test_een_niet_berekenbare_ahi_wordt_geen_normale_uitslag(tmp_path):
    txt = _render(_niet_berekenbaar(), tmp_path)

    assert "Geen significante slaapapneu" not in txt
    assert "Normaal" not in txt
    assert "0.0/u" not in txt.replace(" ", "")
    assert "niet berekend" in txt
    assert "geen slaapepochs over" in txt


def test_een_mislukte_ademhalingsanalyse_krijgt_geen_conclusie(tmp_path):
    res = _results()
    res["pneumo"]["respiratory"] = {"success": False, "error": "geen flowkanaal"}

    txt = _render(res, tmp_path)

    assert "Geen significante slaapapneu" not in txt
    assert "niet berekend" in txt


def test_de_conclusiefunctie_geeft_geen_ernst_zonder_ahi():
    res = _niet_berekenbaar()
    zin = gpr._auto_conclusion(_rsum(res), res["pneumo"], {}, "nl")
    assert "niet berekend" in zin and "slaapapneu" not in zin.lower().replace("niet berekend", "")


# ── polygrafie en titratie: het juiste woord bij het getal ──────────────────────────────────────

def test_een_polygrafie_noemt_de_obstructieve_index_niet_ook_rei(tmp_path):
    res = _als_worker()
    _rsum(res).update(ahi_total=20.0, oahi=12.0)
    txt = _render(res, tmp_path)
    regel = next(r for r in txt.splitlines() if "20.0" in r and "12.0" in r)
    assert "| REI =" not in regel, regel
    assert "obstructieve REI = 12.0" in regel


def test_de_conclusie_van_een_polygrafie_zegt_rei(tmp_path):
    res = _als_worker()
    zin = gpr._auto_conclusion(_rsum(res), res["pneumo"], {}, "nl", index_label="REI")
    assert "REI 22.0" in zin and "AHI" not in zin
    _rsum(res)["ahi_total"] = 2.0
    zin = gpr._auto_conclusion(_rsum(res), res["pneumo"], {}, "nl", index_label="REI")
    assert "REI" in zin and "AHI" not in zin
    txt = _render(res, tmp_path)
    assert "(AHI <" not in txt and "RDI (" not in txt and "AHI REM" not in txt


def test_de_conclusie_van_een_titratie_zegt_residueel(tmp_path):
    res = _results()
    res["study_type"] = "titration_psg_cpap"
    txt = _render(res, tmp_path)
    blok = txt[txt.index("Automatische"):] if "Automatische" in txt else txt
    assert "Residueel AHI 22.0" in blok


@pytest.mark.parametrize("vorm", ["polygrafie", "split-night"])
def test_de_ernstfiguur_staat_alleen_op_een_diagnostische_psg(vorm, tmp_path, monkeypatch):
    from test_severity_figure import _ref
    _ref(tmp_path, monkeypatch)
    pneumo = _results(hypoxic_burden=40.0, hb_method="azarbarzin")["pneumo"]
    assert gpr._severity_figure_flowables(pneumo, "nl", study_type="diagnostic_psg"), \
        "de fixture moet op een diagnostische PSG wél een figuur geven"
    if vorm == "polygrafie":
        assert gpr._severity_figure_flowables(pneumo, "nl", study_type="diagnostic_psg",
                                              is_polygraphy=True) == []
    else:
        pneumo["split_night"] = {"detected": True,
                                 "segments": {"diagnostic": {"reliable": True, "ahi": 83.5}}}
        assert gpr._severity_figure_flowables(pneumo, "nl", study_type="diagnostic_psg") == []
