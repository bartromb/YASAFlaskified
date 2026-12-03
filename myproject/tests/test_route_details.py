"""Kleinere routepunten uit de codecontrole van 03-12-2026."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as webapp  # noqa: E402
from test_pdf_review_fixes_20260907 import _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402


def _psg(ahi=2.0):
    res = _results()
    res["pneumo"]["respiratory"]["summary"]["ahi_total"] = ahi
    res["sleep_statistics"] = {"success": True, "stats": {"SE": 90.0, "TST": 420.0}}
    res["pneumo"]["plm"] = {"success": True, "summary": {"plm_index": 3.0}}
    return res


def test_een_gewone_normale_psg_krijgt_het_normale_besluit():
    assert webapp._applicable_conclusions(_psg(2.0)) == ["normal"]


def test_een_mislukte_ademhalingsanalyse_krijgt_geen_normaal_besluit():
    res = _psg()
    res["pneumo"]["respiratory"] = {"success": False, "error": "geen flowkanaal"}
    assert "normal" not in webapp._applicable_conclusions(res)


def test_een_niet_berekenbare_ahi_krijgt_geen_normaal_besluit():
    res = _psg()
    res["pneumo"]["respiratory"]["summary"]["ahi_total"] = None
    voorstel = webapp._applicable_conclusions(res)
    assert "normal" not in voorstel and not [v for v in voorstel if "osas" in v]


def test_een_polygrafie_krijgt_geen_insomnie_en_geen_normaal_polysomnogram():
    res = _als_worker()
    res["pneumo"]["plm"] = {"success": True, "summary": {"plm_index": 3.0}}
    res["pneumo"]["respiratory"]["summary"]["ahi_total"] = 2.0
    assert webapp._applicable_conclusions(res) == []
    res["pneumo"]["respiratory"]["summary"]["ahi_total"] = 22.0
    assert webapp._applicable_conclusions(res) == ["moderate_osas"]


def test_de_eventcontrole_geeft_het_hypnogram_door():
    res = _results()
    res["staging"] = {"hypnogram": ["W", "N2", "R"]}
    assert webapp._review_hypnogram(res) == ["W", "N2", "R"]
    res = {"hypnogram_timeline": {"timeline": [{"stage": "N3"}, {"stage": "W"}]}}
    assert webapp._review_hypnogram(res) == ["N3", "W"]
    assert webapp._review_hypnogram({}) is None


def test_de_handmatige_profielvergelijking_krijgt_de_kanalen_van_de_analyse(tmp_path):
    import json
    job = "66666666-6666-4666-8666-666666666666"
    (tmp_path / f"{job}_config.json").write_text(json.dumps(
        {"eeg_ch": "C4-M1", "eog_ch": "E1-M2", "emg_ch": "Chin"}))
    assert webapp._analysis_channels(job, str(tmp_path), {}) == ("C4-M1", "E1-M2", "Chin")
    assert webapp._analysis_channels("x", str(tmp_path), {"meta": {
        "eeg_channel": "C3", "eog_channel": "E1", "emg_channel": "EMG"}}) == ("C3", "E1", "EMG")
