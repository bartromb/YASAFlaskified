"""Het Excel-verslag: minuten heetten procenten, en een polygrafie kreeg nullen (03-12-2026)."""
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from generate_excel_report import generate_excel_report  # noqa: E402
from test_pdf_review_fixes_20260907 import _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402

STATS = {"TST": 321.0, "SE": 80.2, "SOL": 12.0, "WASO": 60.0, "N1": 24.0, "N2": 192.0,
         "N3": 41.0, "REM": 64.0, "%N1": 7.5, "%N2": 59.8, "%N3": 12.8, "%REM": 19.9}


def _boek(res, tmp_path):
    uit = tmp_path / "x.xlsx"
    generate_excel_report(res, str(uit))
    return load_workbook(str(uit))


def _rijen(ws):
    return {r[0]: r[1:] for r in ws.iter_rows(values_only=True) if r and r[0]}


def test_de_stadia_in_het_overzicht_zijn_percentages(tmp_path):
    res = _results()
    res["sleep_statistics"] = {"success": True, "stats": dict(STATS)}
    rijen = _rijen(_boek(res, tmp_path)["Overzicht"])
    assert rijen["N2 %"][0] == 59.8 and rijen["REM %"][0] == 19.9


def test_minuten_per_stadium_heten_minuten(tmp_path):
    res = _results()
    res["sleep_statistics"] = {"success": True, "stats": dict(STATS)}
    rijen = _rijen(_boek(res, tmp_path)["Slaapstatistieken"])
    assert rijen["N2"] == (192.0, "min") and rijen["%N2"] == (59.8, "%") and rijen["SE"] == (80.2, "%")


def test_een_polygrafie_meldt_geen_nul_spindels(tmp_path):
    wb = _boek(_als_worker(), tmp_path)
    for blad in ("Spindels", "Trage Golven", "Slaapcycli", "Artefacten"):
        titel = str(wb[blad]["A1"].value)
        assert "niet uitgevoerd" in titel and " 0 " not in f" {titel} ", titel


def test_het_werkboek_draagt_de_ademhalingsuitslag(tmp_path):
    res = _als_worker()
    rijen = _rijen(_boek(res, tmp_path)["Ademhaling"])
    assert rijen["REI"][0] == 22.0
    assert "AHI" not in rijen
    rijen = _rijen(_boek(_results(), tmp_path)["Ademhaling"])
    assert rijen["AHI"][0] == 22.0
