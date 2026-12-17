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
from staging_channels import dead_tail_start, flat_channel_warnings, used_epochs  # noqa: E402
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
    assert [x["code"] for x in w] == ["recording_dead_tail_excluded"]
    assert w[0]["params"] == {"minutes": "15", "pct": "37.5"}


def test_een_korte_staart_wordt_geknipt_maar_niet_gemeld():
    d = _staart(_data(240), 229)
    assert dead_tail_start(_raw(d), *NAMEN) == 229
    assert flat_channel_warnings(_raw(d), *NAMEN) == []


def test_een_dood_kanaal_voor_de_staart_wordt_nog_gemeld():
    d = _staart(_data(), 50)
    d[1, 25 * EP:] = 0
    w = {x["code"]: x["params"] for x in flat_channel_warnings(_raw(d), *NAMEN)}
    assert set(w) == {"eog_channel_flat", "recording_dead_tail_excluded"}
    assert float(w["eog_channel_flat"]["pct"]) == pytest.approx(50, abs=0.5)


@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_de_melding_staat_in_elke_taal_op_het_verslag(lang):
    w = flat_channel_warnings(_raw(_staart(_data(), 50)), *NAMEN)
    uit = _clinical_flags({}, {}, {}, {}, lang=lang, warnings=w)
    assert len(uit) == 1 and "{" not in uit[0] and "37.5" in uit[0] and "15 min" in uit[0]
    assert lang == "nl" or uit[0] != w[0]["message"]


# ── slaapefficiëntie en artefactaandeel (0.40.13) ───────────────────────────────────────────────

STAART = {"start_epoch": 50, "n_epochs": 30, "minutes": 15.0, "pct": 37.5}
HYPNO = ["W"] * 10 + ["N2"] * 20 + ["W"] * 2 + ["R"] * 13 + ["W"] * 5 + ["W"] * 30


def test_gebruikte_epochs():
    assert used_epochs(HYPNO, STAART) == 50
    assert used_epochs(HYPNO, None) == 80 and used_epochs([], STAART) == 0
    assert used_epochs(HYPNO[:40], STAART) == 40
    gescoord = HYPNO[:60] + ["N2"] + HYPNO[61:]
    assert used_epochs(gescoord, STAART) == 80, "slaap in het einde: iemand scoorde het, of de stadiëring viel terug"


@pytest.fixture
def staartwerker(werker, monkeypatch):  # noqa: F811
    """De echte keten rond een opname van 400 epochs met een los einde van 100."""
    monkeypatch.setattr(tasks, "_load_edf", lambda pad, nodig, label="EDF": _raw(_staart(_data(400), 300)))
    monkeypatch.setattr(tasks, "run_sleep_staging", lambda raw, *a, **k: {
        "success": True, "hypnogram": ["W"] * 80 + ["N2"] * 200 + ["W"] * 120, "confidence": {},
        "dead_tail": {"start_epoch": 300, "n_epochs": 100, "minutes": 50.0, "pct": 25.0}})
    monkeypatch.setattr(tasks, "run_full_analysis", yasa_analysis.run_full_analysis)
    werker["config"](extra_eeg_ch=["C3:A2"])
    werker["pneumo"] = []
    echt = tasks.run_pneumo_analysis

    def _spion(**k):
        werker["pneumo"].append({"epochs": k["raw"].n_times / EP, "hypno": list(k["hypno"]),
                                 "masker": list(k["artifact_epochs"])})
        return echt(**k)
    monkeypatch.setattr(tasks, "run_pneumo_analysis", _spion)
    return werker


def _codes(r):
    return [w["code"] for w in r["analysis_warnings"]]


def test_alle_analyses_zien_de_opname_tot_het_losse_einde(staartwerker, monkeypatch):
    """Ook de ademhaling: psgscoring toetst een apneu aan de mediaan over de hele opname. Op een
    PSG-IPA-nacht maakte een dood einde van 40 % van een AHI van 59,6 er 10,1."""
    kwaliteit = []
    monkeypatch.setattr(tasks, "_signal_quality_report", lambda raw: kwaliteit.append(raw.n_times / EP) or {})
    tasks.run_analysis_job(JOB)
    r = _resultaat(staartwerker["map"])
    assert staartwerker["pneumo"] == [{"epochs": 300, "hypno": ["W"] * 80 + ["N2"] * 200 + ["W"] * 20,
                                       "masker": []}]
    assert kwaliteit == [300]
    st = r["sleep_statistics"]["stats"]
    assert (st["TIB"], st["TRT_min"], st["TST"], st["SE"]) == (150, 150, 100, 66.67)
    assert r["artifacts"]["summary"] == {"n_total_epochs": 300, "n_artifact_epochs": 0, "artifact_percent": 0}
    assert _codes(r).count("recording_dead_tail_excluded") == 1


def test_het_hypnogram_de_tijdlijn_en_de_opnameduur_blijven_volledig(staartwerker):
    tasks.run_analysis_job(JOB)
    r = _resultaat(staartwerker["map"])
    assert len(r["staging"]["hypnogram"]) == len(r["hypnogram_timeline"]["timeline"]) == 400
    assert r["meta"]["duration_min"] == pytest.approx(200, abs=0.01)


def test_zonder_los_einde_wordt_er_niet_geknipt(staartwerker, monkeypatch):
    monkeypatch.setattr(tasks, "_load_edf", lambda pad, nodig, label="EDF": _raw(_data(400, 500)))
    monkeypatch.setattr(tasks, "run_sleep_staging", lambda raw, *a, **k: {
        "success": True, "hypnogram": ["W"] * 80 + ["N2"] * 320, "confidence": {}})
    tasks.run_analysis_job(JOB)
    assert staartwerker["pneumo"][0]["epochs"] == pytest.approx(400 + 500 / EP)
    assert len(staartwerker["pneumo"][0]["hypno"]) == 400


def test_mislukt_de_stadiering_dan_telt_de_terugval_alleen_het_goede_deel(staartwerker, monkeypatch):
    monkeypatch.setattr(tasks, "run_sleep_staging", lambda raw, *a, **k: {
        "success": False, "hypnogram": [], "error": "stuk",
        "dead_tail": {"start_epoch": 300, "n_epochs": 100, "minutes": 50.0, "pct": 25.0}})
    tasks.run_analysis_job(JOB)
    assert staartwerker["pneumo"][0]["hypno"] == ["N2"] * 300
    r = _resultaat(staartwerker["map"])
    assert r["staging"]["fallback"] and r["staging"]["hypnogram"] == ["N2"] * 300 + ["W"] * 100


def test_de_profielvergelijking_rekent_op_hetzelfde_stuk():
    raw = _raw(_data(80, 500))
    tasks._crop_epochs(raw, 80)
    assert raw.n_times == 80 * EP + 500, "een onvolledige laatste epoch is geen los einde"
    tasks._crop_epochs(raw, 50)
    tasks._crop_epochs(raw, 50)
    assert raw.n_times == 50 * EP


def test_na_een_correctie_telt_het_einde_ook_niet_mee(staartwerker):
    tasks.run_analysis_job(JOB)
    _corrigeer(staartwerker, ["W"] * 100 + ["N2"] * 180 + ["W"] * 120)
    r = _resultaat(staartwerker["map"])
    assert r["staging"]["dead_tail"]["start_epoch"] == 300 and len(r["staging"]["hypnogram"]) == 400
    assert _codes(r).count("recording_dead_tail_excluded") == 1
    assert r["sleep_statistics"]["stats"]["TIB"] == 150 and r["sleep_statistics"]["stats"]["SE"] == 60
    assert r["artifacts"]["summary"]["n_total_epochs"] == 300
    assert staartwerker["pneumo"][-1]["epochs"] == 300 and len(staartwerker["pneumo"][-1]["hypno"]) == 300


def test_wie_in_het_einde_slaap_scoort_krijgt_de_hele_opname(staartwerker):
    tasks.run_analysis_job(JOB)
    _corrigeer(staartwerker, ["W"] * 100 + ["N2"] * 300)
    r = _resultaat(staartwerker["map"])
    assert "dead_tail" not in r["staging"] and "recording_dead_tail_excluded" not in _codes(r)
    assert r["sleep_statistics"]["stats"]["TIB"] == 200
    assert staartwerker["pneumo"][-1]["epochs"] == 400


def test_een_correctie_zonder_bronbestand_rekent_ook_zonder_het_einde(staartwerker, monkeypatch):
    """De gedeeltelijke weg, op een resultaat van 0.40.12: daar telde het einde nog mee."""
    tasks.run_analysis_job(JOB)
    import json
    import os
    pad = os.path.join(staartwerker["map"], f"{JOB}_results.json")
    r = json.load(open(pad))
    r["staging"]["dead_tail"] = {"start_epoch": 300, "n_epochs": 100, "minutes": 50.0, "pct": 25.0}
    r["analysis_warnings"] = [{"code": "recording_dead_tail", "severity": "info", "message": "oud",
                               "params": {"minutes": "50", "pct": "25.0"}}]
    json.dump(r, open(pad, "w"))
    monkeypatch.setattr(tasks, "_full_reanalysis_blocker", lambda j: "weg")
    _corrigeer(staartwerker, ["W"] * 100 + ["N2"] * 180 + ["W"] * 120)
    r = _resultaat(staartwerker["map"])
    assert r["sleep_statistics"]["stats"]["TIB"] == 150 and r["sleep_statistics"]["stats"]["SE"] == 60
    assert "recording_dead_tail_excluded" in _codes(r) and "recording_dead_tail" not in _codes(r)


@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_een_verslag_van_0_40_12_houdt_zijn_eigen_tekst(lang):
    """Daar telt het einde nog als waak in de slaapefficiëntie; de nieuwe tekst zou onwaar zijn."""
    p = {"minutes": "15", "pct": "37.5"}
    oud, nieuw = (_clinical_flags({}, {}, {}, {}, lang=lang, warnings=[
        {"code": c, "severity": "info", "message": "x", "params": p}])[0]
        for c in ("recording_dead_tail", "recording_dead_tail_excluded"))
    assert oud != nieuw and "x" not in (oud, nieuw)
