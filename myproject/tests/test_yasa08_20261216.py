"""Overstap op YASA 0.8.1 (16-12-2026).

`SleepStaging.predict_proba` bestaat niet meer. Onze code ving de fout op en gaf `{}` terug: geen
zekerheid per epoch, geen foutmelding, en geen toets die het merkte. Verder verdwijnen in 0.9 vijf
functies waar de slaapstatistieken en de spindel- en trage-golfdetectie op rustten.
"""
import sys
import warnings
from pathlib import Path

import mne
import numpy as np
import pytest
import yasa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yasa_analysis as ya  # noqa: E402
from hypno_tools import sleep_statistics, upsample_to_data  # noqa: E402

# De namen van YASA, zoals in elk opgeslagen resultaat; het hypnogram zelf gebruikt W en R.
STADIA = ["WAKE", "N1", "N2", "N3", "REM"]
KORT = ["W", "N1", "N2", "N3", "R"]


@pytest.fixture(scope="module")
def staging():
    sf, n = 100, 100 * 1200
    rng = np.random.default_rng(3)
    info = mne.create_info(["C4-A1", "LOC-A2", "EMG1"], sf, ["eeg", "eeg", "eeg"])
    raw = mne.io.RawArray(np.cumsum(rng.normal(0, 3e-6, (3, n)), axis=1) * [[1], [1], [.1]],
                          info, verbose=False).filter(0.3, 35, picks="all", verbose=False)
    with warnings.catch_warnings():
        warnings.filterwarnings("error", message=".*yasa.*", category=FutureWarning)
        return ya.run_sleep_staging(raw, "C4-A1", "LOC-A2", "EMG1")


def test_de_stadiering_geeft_een_zekerheid_per_epoch(staging):
    assert staging["success"], staging["error"]
    conf = staging["confidence"]
    assert sorted(conf) == sorted(STADIA), "sleutels van het resultaat mogen niet verschuiven"
    assert all(len(v) == staging["n_epochs"] == 40 for v in conf.values())
    som = np.sum([conf[s] for s in STADIA], axis=0)
    assert np.allclose(som, 1, atol=0.03)


def test_het_stadium_is_de_klasse_met_de_hoogste_zekerheid(staging):
    m = np.array([staging["confidence"][s] for s in STADIA])
    gekozen = [KORT.index(s) for s in staging["hypnogram"]]
    assert np.all(m[gekozen, np.arange(m.shape[1])] >= m.max(axis=0) - 0.011)


# ── eigen slaapstatistieken en opschaling: gelijk aan YASA zolang YASA ze heeft ─────────────────

def _hypnogrammen():
    rng = np.random.default_rng(0)
    for _ in range(50):
        yield rng.integers(0, 5, rng.integers(2, 1200))
    yield np.r_[np.zeros(40, int), np.full(300, 2), np.zeros(20, int)]      # geen N1, N3, REM
    yield np.array([0, 4])


def test_slaapstatistieken_gelijk_aan_yasa():
    oud = getattr(yasa, "sleep_statistics", None)
    if oud is None:
        pytest.skip("yasa.sleep_statistics bestaat niet meer (0.9)")
    for h in _hypnogrammen():
        if not (h > 0).any():
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ref = oud(h, sf_hyp=1 / 30)
        eigen = sleep_statistics(h)
        assert list(eigen) == list(ref), "sleutels of volgorde anders"
        for k in ref:
            assert eigen[k] == pytest.approx(ref[k], abs=1e-9, nan_ok=True), k


def test_slaapstatistieken_op_een_met_de_hand_uitgerekend_hypnogram():
    s = sleep_statistics([0, 0, 1, 2, 0, 3, 4, 4, 0, 0])
    assert (s["TIB"], s["SPT"], s["TST"], s["WASO"], s["SOL"]) == (5, 3, 2.5, 0.5, 1)
    assert (s["NREM"], s["REM"], s["Lat_N3"], s["Lat_REM"]) == (1.5, 1, 2.5, 3)
    assert (s["%REM"], s["%NREM"], s["SE"]) == (40, 60, 50)


def test_een_nacht_zonder_slaap_blijft_een_mislukte_statistiek():
    """Zoals tot nu toe. Nullen met `success: True` zouden als meting in het verslag komen."""
    uit = ya.run_sleep_statistics(["W"] * 100)
    assert uit["success"] is False and "slaap" in uit["error"]


@pytest.mark.parametrize("extra", [-70, 0, 70])
def test_opschaling_gelijk_aan_yasa(extra):
    h, sf = np.array([0, 2, 3, 4]), 20
    data = np.zeros((2, 4 * 30 * sf + extra))
    uit = upsample_to_data(h, sf, data.shape[1])
    assert uit.size == data.shape[1]
    assert uit[0] == 0 and uit[30 * sf] == 2
    if extra > 0:
        assert set(uit[-extra:]) == {-2}, "buiten het hypnogram is niet gescoord, geen waak"
    oud = getattr(yasa, "hypno_upsample_to_data", None)
    if oud is not None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            assert np.array_equal(uit, oud(h, 1 / 30, data, sf_data=sf, verbose=False))


def test_geen_functies_meer_die_in_yasa_09_verdwijnen():
    weg = ("sleep_statistics", "hypno_str_to_int", "hypno_int_to_str", "hypno_upsample_to_data",
           "hypno_upsample_to_sf", "plot_hypnogram", "transition_matrix", "hypno_find_periods",
           "load_profusion_hypno")
    map_ = Path(ya.__file__).parent
    fout = [f"{p.name}: yasa.{w}" for p in [*map_.glob("*.py"), *map_.glob("templates/*.html")]
            for w in weg if f"yasa.{w}(" in p.read_text(encoding="utf-8")]
    assert fout == []


def test_een_fout_bij_de_zekerheid_kost_het_hypnogram_niet_maar_wordt_wel_gemeld(monkeypatch, caplog):
    class _Hyp:
        hypno = type("S", (), {"tolist": staticmethod(lambda: ["WAKE", "N2", "REM"])})()
        proba = None
    monkeypatch.setattr(ya.yasa, "SleepStaging",
                        lambda *a, **k: type("S", (), {"predict": lambda self: _Hyp()})())
    raw = mne.io.RawArray(np.zeros((1, 100)), mne.create_info(["C4"], 100, "eeg"), verbose=False)
    uit = ya.run_sleep_staging(raw, "C4")
    assert uit["success"] and uit["hypnogram"] == ["W", "N2", "R"] and uit["confidence"] == {}
    assert any(r.levelname == "ERROR" and "ekerheid" in r.getMessage() for r in caplog.records)


def test_zonder_zekerheid_houdt_het_hypnogram_met_los_einde_zijn_lengte(monkeypatch):
    class _Hyp:
        hypno = type("S", (), {"tolist": staticmethod(lambda: ["N2"] * 20)})()
        proba = None
    monkeypatch.setattr(ya.yasa, "SleepStaging",
                        lambda *a, **k: type("S", (), {"predict": lambda self: _Hyp()})())
    x = np.random.default_rng(0).normal(0, 20e-6, (1, 40 * 3000))
    x[:, 20 * 3000:] = 0
    raw = mne.io.RawArray(x, mne.create_info(["C4"], 100, "eeg"), verbose=False)
    uit = ya.run_sleep_staging(raw, "C4")
    assert uit["success"] and uit["hypnogram"] == ["N2"] * 20 + ["W"] * 20 and uit["confidence"] == {}
    assert uit["dead_tail"]["start_epoch"] == 20
