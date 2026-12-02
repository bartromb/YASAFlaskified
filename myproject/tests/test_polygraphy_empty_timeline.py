"""Een polygrafie krijgt van de worker `hypnogram_timeline: []` (tasks.py, sinds v0.19.3), geen
dict. PDF, Excel en de epoch-editor lazen het veld als dict en strandden op
"'list' object has no attribute 'get'": de vier titratie-polygrafieën op productie hadden daardoor
geen verslag (vastgesteld 02-12-2026 bij de herrekening). De bestaande polygrafietests zetten
alleen `is_polygraphy` op een PSG-fixture en misten de echte vorm.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402


def _zoals_de_worker(res):
    res["is_polygraphy"] = True
    res["hypnogram_timeline"] = []
    res["sleep_statistics"] = {"success": False, "error": "polygrafie — geen EEG, geen staging", "stats": {}}
    res["artifacts"] = {"success": False, "artifact_epochs": []}
    return res


def test_pdf_van_een_polygrafie_met_lege_tijdlijn_wordt_gebouwd(tmp_path):
    txt = _render(_zoals_de_worker(_results()), tmp_path)
    assert "AHI" in txt or "REI" in txt


def test_excel_van_een_polygrafie_met_lege_tijdlijn_wordt_gebouwd(tmp_path):
    from generate_excel_report import generate_excel_report
    uit = tmp_path / "x.xlsx"
    generate_excel_report(_zoals_de_worker(_results()), str(uit))
    assert uit.stat().st_size > 1000


@pytest.mark.parametrize("ruw, verwacht", [
    ([], []), (None, []), ({}, []), ({"timeline": [{"epoch": 0}]}, [{"epoch": 0}]),
    ([{"epoch": 0}], [{"epoch": 0}]), ("kapot", []),
])
def test_tijdlijn_lezer_verdraagt_beide_vormen(ruw, verwacht):
    from hypno_timeline import timeline_of
    assert timeline_of({"hypnogram_timeline": ruw}) == verwacht


def test_de_worker_levert_voor_polygrafie_een_dict():
    bron = (Path(__file__).resolve().parent.parent / "tasks.py").read_text(encoding="utf-8")
    assert '"hypnogram_timeline": []' not in bron
