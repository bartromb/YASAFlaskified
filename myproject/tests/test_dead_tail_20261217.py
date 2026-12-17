"""Een losgekoppeld einde hoort niet in de stadiëring (17-12-2026).

Op 109 van 339 opnames liep de recorder na het loskoppelen nog door (meer dan 5 % van de opname).
YASA schaalt zijn kenmerken over de hele opname, dus zo'n stuk verschuift ook de stadia van het
deel met signaal: op vijf PSG-IPA-nachten van 85 naar 71 % overeenkomst bij een staart van 50 %.
"""
import sys
from pathlib import Path

import mne
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tasks  # noqa: E402
import yasa_analysis  # noqa: E402
from generate_pdf_report import _clinical_flags  # noqa: E402
from staging_channels import dead_tail_start, flat_channel_warnings  # noqa: E402
from test_open_points_20261203 import (  # noqa: E402, F401
    JOB,
    _corrigeer,
    _resultaat,
    werker,
)
from validation_metrics import compute_confidence_review_stats  # noqa: E402

SF = 100
EP = 30 * SF
NAMEN = ["C3:A2", "EOG1:A2", "EMG1"]


def _data(epochs=80, rest=0):
    n = epochs * EP + rest
    rng = np.random.default_rng(7)
    return np.vstack([rng.normal(0, 20e-6, n), rng.normal(0, 30e-6, n), rng.normal(0, 0.4e-6, n)])


def _raw(d, namen=NAMEN):
    return mne.io.RawArray(d, mne.create_info(list(namen), SF, ["eeg", "eog", "emg"][:len(namen)]),
                           verbose=False)


def _staart(d, vanaf, ruis=0.0):
    d[:, vanaf * EP:] = np.random.default_rng(1).normal(0, 1, d[:, vanaf * EP:].shape) * ruis
    return d


@pytest.mark.parametrize("ruis", [0.0, 1e-9, 5e-8])
def test_de_staart_wordt_gevonden(ruis):
    assert dead_tail_start(_raw(_staart(_data(), 50, ruis)), *NAMEN) == 50


def test_een_gewone_opname_heeft_geen_staart():
    assert dead_tail_start(_raw(_data()), *NAMEN) is None


def test_een_staart_korter_dan_vijf_minuten_blijft_staan():
    assert dead_tail_start(_raw(_staart(_data(), 71)), *NAMEN) is None
    assert dead_tail_start(_raw(_staart(_data(), 70)), *NAMEN) == 70


@pytest.mark.parametrize("dood", [[0], [1], [2], [1, 2]])
def test_er_wordt_niet_geknipt_zolang_eeg_of_eog_leeft(dood):
    """Een los EOG halverwege is een kanaalprobleem; het EEG draagt dan nog slaap."""
    d = _data()
    d[dood, 40 * EP:] = 0
    assert dead_tail_start(_raw(d), *NAMEN) is None


def test_een_kin_emg_dat_blijft_ruisen_houdt_de_staart_niet_tegen():
    d = _data()
    d[:2, 50 * EP:] = 0
    assert dead_tail_start(_raw(d), *NAMEN) == 50


def test_uitval_in_het_midden_wordt_niet_weggeknipt():
    d = _data()
    d[:, 30 * EP:60 * EP] = 0
    assert dead_tail_start(_raw(d), *NAMEN) is None


def test_een_opname_met_te_weinig_signaal_blijft_heel():
    assert dead_tail_start(_raw(_staart(_data(), 0)), *NAMEN) is None
    assert dead_tail_start(_raw(_staart(_data(), 9)), *NAMEN) is None


def test_zonder_eog_telt_het_eeg_alleen():
    d = _staart(_data(), 50)
    assert dead_tail_start(_raw(d[:1], NAMEN[:1]), NAMEN[0], None, None) == 50


def test_een_fout_bij_het_zoeken_stopt_de_stadiering_niet():
    class Stuk:
        ch_names = NAMEN
        info = {"sfreq": SF}

        def get_data(self, *a, **k):
            raise RuntimeError("stuk")
    assert dead_tail_start(Stuk(), *NAMEN) is None


# ── in de stadiëring ────────────────────────────────────────────────────────────────────────────

def _stadieer(d):
    return yasa_analysis.run_sleep_staging(_raw(d), *NAMEN)


@pytest.mark.parametrize("rest", [0, 1234])
def test_het_goede_deel_wordt_gestadieerd_alsof_de_staart_er_niet_is(rest):
    d = _data(80, rest)
    d[0] += 60e-6 * np.sin(2 * np.pi * 1.0 * np.arange(d.shape[1]) / SF) * (np.arange(d.shape[1]) > 20 * EP)
    kort = _stadieer(d[:, :50 * EP].copy())
    lang = _stadieer(_staart(d, 50))
    assert lang["success"]
    assert lang["hypnogram"][:50] == kort["hypnogram"]
    assert lang["hypnogram"][50:] == ["W"] * 30, "de epochs moeten op hun plaats in de opname blijven"
    assert lang["n_epochs"] == 80
    assert lang["dead_tail"] == {"start_epoch": 50, "n_epochs": 30, "minutes": 15.0, "pct": 37.5}


def test_een_gewone_opname_verandert_niet():
    uit = _stadieer(_data())
    assert "dead_tail" not in uit and len(uit["hypnogram"]) == 80


def test_de_zekerheid_blijft_even_lang_en_telt_de_staart_niet_mee():
    uit = _stadieer(_staart(_data(), 50))
    for reeks in uit["confidence"].values():
        assert len(reeks) == 80 and reeks[50:] == [None] * 30 and None not in reeks[:50]
    stat = compute_confidence_review_stats(uit["hypnogram"], uit["confidence"], threshold=1.01)
    assert stat["n_epochs"] == 50 and stat["n_low_confidence"] == 50
    assert stat["pct_low_confidence"] == 100.0


# ── melding ─────────────────────────────────────────────────────────────────────────────────────

def test_de_staart_geeft_een_eigen_melding_en_geen_kanaalmeldingen():
    w = flat_channel_warnings(_raw(_staart(_data(), 50)), *NAMEN)
    assert [x["code"] for x in w] == ["recording_dead_tail"]
    assert w[0]["params"] == {"minutes": "15", "pct": "37.5"}


def test_een_korte_staart_wordt_geknipt_maar_niet_gemeld():
    d = _staart(_data(240), 229)
    assert dead_tail_start(_raw(d), *NAMEN) == 229
    assert flat_channel_warnings(_raw(d), *NAMEN) == []


def test_een_dood_kanaal_voor_de_staart_wordt_nog_gemeld():
    d = _staart(_data(), 50)
    d[1, 25 * EP:] = 0
    w = {x["code"]: x["params"] for x in flat_channel_warnings(_raw(d), *NAMEN)}
    assert set(w) == {"eog_channel_flat", "recording_dead_tail"}
    assert float(w["eog_channel_flat"]["pct"]) == pytest.approx(50, abs=0.5)


@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_de_melding_staat_in_elke_taal_op_het_verslag(lang):
    w = flat_channel_warnings(_raw(_staart(_data(), 50)), *NAMEN)
    uit = _clinical_flags({}, {}, {}, {}, lang=lang, warnings=w)
    assert len(uit) == 1 and "{" not in uit[0] and "37.5" in uit[0] and "15 min" in uit[0]
    assert lang == "nl" or uit[0] != w[0]["message"]


def test_de_worker_meldt_de_staart_ook_na_een_hypnogramcorrectie(werker, monkeypatch):  # noqa: F811
    nep = tasks._load_edf
    monkeypatch.setattr(tasks, "_load_edf", lambda pad, nodig, label="EDF": (
        _raw(_staart(_data(), 50)) if label == "STAGING" else nep(pad, nodig, label=label)))
    werker["config"](extra_eeg_ch=["C3:A2", "C4:A1"])
    tasks.run_analysis_job(JOB)

    def _tel():
        return [w["code"] for w in _resultaat(werker["map"])["analysis_warnings"]].count("recording_dead_tail")
    assert _tel() == 1
    _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)
    assert _tel() == 1
