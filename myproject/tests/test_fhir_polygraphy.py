"""De FHIR-export beschreef een polygrafie als een gestageerde PSG (03-12-2026):
LOINC "Polysomnography", de REI als AHI, en N1/N2/N3/REM als 0,0 %."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fhir_export import results_to_fhir  # noqa: E402
from test_pdf_review_fixes_20260907 import _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402

JOB = "77777777-7777-4777-8777-777777777777"


def test_een_polygrafie_wordt_niet_als_polysomnografie_gecodeerd():
    tekst = json.dumps(results_to_fhir(_als_worker(), JOB), ensure_ascii=False)
    assert "Polysomnography" not in tekst and "59282-4" not in tekst
    assert "Automated PSG analysis" not in tekst
    assert "Polygraphy" in tekst and "REI = 22.0" in tekst
    assert "Apnea-Hypopnea Index (AHI)" not in tekst
    assert "Respiratory Event Index (REI)" in tekst


def test_een_polygrafie_exporteert_geen_slaapstadia():
    tekst = json.dumps(results_to_fhir(_als_worker(), JOB), ensure_ascii=False)
    for woord in ("N1 sleep %", "N2 sleep %", "REM sleep %", "Sleep efficiency", "TST ="):
        assert woord not in tekst, woord


def test_een_psg_blijft_een_psg():
    res = _results()
    res["sleep_statistics"] = {"success": True, "stats": {"TST": 400.0, "SE": 85.0, "N2": 200.0}}
    tekst = json.dumps(results_to_fhir(res, JOB), ensure_ascii=False)
    assert "59282-4" in tekst and "Apnea-Hypopnea Index (AHI)" in tekst and "N2 sleep %" in tekst
