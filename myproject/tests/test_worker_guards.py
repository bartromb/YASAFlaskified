"""Stille terugvallen in de worker die een zichtbare melding horen te zijn (03-12-2026)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tasks  # noqa: E402


def test_een_mislukte_staging_geeft_een_blokkerende_waarschuwing():
    w = tasks._staging_fallback_warning({"success": False, "error": "model niet geladen"}, [])
    assert w["severity"] == "blocking" and w["code"] == "staging_failed"
    assert "model niet geladen" in w["message"] and "N2" in w["message"]


def test_een_nacht_die_volledig_waak_is_wordt_als_zodanig_gemeld():
    w = tasks._staging_fallback_warning({"success": True}, ["W"] * 900)
    assert w["code"] == "staging_all_wake" and w["severity"] == "blocking"


def test_een_gewone_staging_geeft_geen_waarschuwing():
    assert tasks._staging_fallback_warning({"success": True}, ["W", "N2", "R"]) is None


def test_de_worker_hangt_de_waarschuwing_aan_het_resultaat():
    bron = Path(tasks.__file__).read_text(encoding="utf-8")
    assert "_staging_warning = _staging_fallback_warning(" in bron
    assert "analysis_warnings.append(_staging_warning)" in bron


def test_een_polygrafie_zonder_ademhalingskanaal_zegt_wat_er_ontbreekt():
    with pytest.raises(ValueError, match="ademhalingskanaal"):
        tasks._require_pneumo_raw(None, is_polygraphy=True)
    assert tasks._require_pneumo_raw("raw", is_polygraphy=True) == "raw"


def test_de_kwaliteitscheck_rekent_in_microvolt():
    import mne
    import numpy as np
    from signal_quality import check_signal_quality
    rng = np.random.default_rng(1)
    sf, n = 256, 256 * 300
    info = mne.create_info(["EEG C3-M2", "EOG E1", "EMG chin"], sf, ["eeg", "eog", "emg"])
    raw = mne.io.RawArray(np.vstack([rng.normal(0, 20e-6, n), rng.normal(0, 30e-6, n),
                                     rng.normal(0, 8e-6, n)]), info, verbose=False)
    r = check_signal_quality(raw)
    assert not [i for k in r["channels"].values() for i in k["issues"] if "amplitude_too_low" in i]
    assert abs(r["channels"]["EEG C3-M2"]["trimmed_std"] - 17.5) < 4


def test_een_niet_uitgevoerde_eeg_analyse_is_geen_fout():
    from result_shape import normalize_results
    res = normalize_results({"is_polygraphy": True})
    assert not [e for e in tasks._collect_errors(res) if e.startswith(("spindles", "rem"))]
