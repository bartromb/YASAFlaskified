"""Wat na 0.40.4 nog open stond (03-12-2026).

- De REM-latentie op het verslag was YASA's `Lat_REM`: vanaf het begin van de opname, dus met de
  inslaaplatentie erin, naast de norm "< 120 min" die voor de AASM-definitie (vanaf inslapen) geldt.
- Op een nacht zonder N3 stond onder Trage golven de Engelse YASA-melding "None of the stages…".
- `/score/<job>` laadde een script dat niet bestaat.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from result_shape import rem_latency_from_onset, with_rem_latency  # noqa: E402
from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402

STATS = {"TIB": 480.0, "TST": 400.0, "SOL": 35.0, "Lat_N1": 35.0, "Lat_REM": 125.0, "SE": 83.0}


def test_rem_latentie_telt_vanaf_het_inslapen():
    assert rem_latency_from_onset(STATS) == 90.0
    assert rem_latency_from_onset({"SOL": 10.0, "Lat_REM": float("nan")}) is None
    assert rem_latency_from_onset({"SOL": 10.0}) is None
    assert rem_latency_from_onset(None) is None


def test_het_verslag_toont_de_rem_latentie_vanaf_het_inslapen(tmp_path):
    res = _results()
    res["sleep_statistics"] = {"success": True, "stats": dict(STATS)}
    regel = next(r for r in _render(res, tmp_path).splitlines() if "REM-latentie" in r)
    assert "90 min" in regel and "125" not in regel


def test_excel_en_webpagina_krijgen_beide_latenties_naast_elkaar():
    uit = with_rem_latency(STATS)
    sleutels = list(uit)
    assert sleutels[sleutels.index("Lat_REM") + 1] == "Lat_REM_onset"
    assert uit["Lat_REM"] == 125.0 and uit["Lat_REM_onset"] == 90.0
    assert "Lat_REM_onset" not in STATS, "het origineel blijft ongewijzigd"
    assert with_rem_latency(uit) == uit, "twee keer toepassen verandert niets"


@pytest.mark.parametrize("blok,stadium", [("slow_waves", "N3"), ("rem", "REM")])
def test_een_nacht_zonder_het_stadium_krijgt_een_nederlandse_zin(tmp_path, blok, stadium):
    res = _results()
    res[blok] = {"success": False,
                 "error": "None of the stages specified in `include` are present in hypno."}
    txt = " ".join(_render(res, tmp_path).split())
    assert "None" not in txt
    assert f"Geen {stadium} in deze opname" in txt


def test_een_echte_fout_blijft_leesbaar(tmp_path):
    res = _results()
    res["slow_waves"] = {"success": False, "error": "kanaal ontbreekt"}
    assert "Niet beschikbaar: kanaal ontbreekt" in " ".join(_render(res, tmp_path).split())


def test_de_oude_editorroute_verwijst_naar_de_werkende_editor():
    from app import app
    regels = {r.endpoint: r.rule for r in app.url_map.iter_rules()}
    assert regels["score_editor"] == "/score/<job_id>"
    import inspect

    import app as app_module
    bron = inspect.getsource(app_module.score_editor)
    assert 'url_for("score_v12"' in bron and "render_template" not in bron
    assert not (Path(app_module.__file__).parent / "templates" / "score_editor.html").exists()
