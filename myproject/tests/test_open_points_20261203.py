"""Drie punten die na de codecontrole van 03-12-2026 open bleven.

1. Na een hypnogramcorrectie werden alleen de slaapstatistieken herrekend; de AHI, de ODI, de
   arousal-index en de hypoxic burden bleven die van het oude hypnogram. Nu draait de analyse
   opnieuw op het gecorrigeerde hypnogram.
2. Drie verslagtabellen (latenties, houding × stadium, snurken × houding × stadium) lazen
   `results["hypnogram"]`, een sleutel die niet bestaat, en verschenen dus nooit.
3. Een polygrafie op een bestand dat een EEG draagt gaf dat EEG door aan de respiratoire analyse,
   die er arousals op scoorde.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pdf_report_additions as add  # noqa: E402
import tasks  # noqa: E402
from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402

JOB = "66666666-6666-4666-8666-666666666666"
KANALEN = ["C3:A2", "C4:A1", "EOG1:A2", "EMG1", "Pressure Flow", "Thorax", "Abdomen",
           "SpO2", "PLMl", "PLMr"]
PNEUMO = {"flow_pressure": "Pressure Flow", "thorax": "Thorax", "abdomen": "Abdomen",
          "spo2": "SpO2", "leg_l": "PLMl", "leg_r": "PLMr"}
N_EPOCHS = 400


class _Raw:
    def __init__(self, names):
        self.ch_names = list(names)
        self.info = {"sfreq": 1.0}
        self.n_times = N_EPOCHS * 30
        self.times = [0, N_EPOCHS * 30 - 1]

    def get_data(self, picks=None):
        raise RuntimeError("de nep-raw draagt geen data")


@pytest.fixture()
def werker(tmp_path, monkeypatch):
    """`run_analysis_job` met alle rekenstappen vervangen door spionnen."""
    zicht = {"staging": 0, "mail": 0}
    edf = tmp_path / "opname.edf"
    edf.write_bytes(b"0")
    monkeypatch.setattr(tasks, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(tasks, "_set_progress", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "read_raw_signal", lambda *a, **k: _Raw(KANALEN))
    monkeypatch.setattr(tasks, "_load_edf",
                        lambda p, needed, label="EDF": _Raw([c for c in needed if c in KANALEN]))
    monkeypatch.setattr(tasks, "_signal_quality_report", lambda raw: {})
    monkeypatch.setattr(tasks, "_validate_channels", lambda *a, **k: [])

    def _staging(raw, *a, **k):
        zicht["staging"] += 1
        return {"success": True, "hypnogram": ["N2"] * N_EPOCHS, "confidence": {}}

    def _yasa(**kw):
        zicht["yasa_hypno"] = list(kw["prefetched_hypno"])
        return {"sleep_statistics": {"success": True, "stats": {"TST": 1.0}},
                "artifacts": {"success": True, "artifact_epochs": []},
                "hypnogram_timeline": {"timeline": []}, "meta": {}}

    def _pneumo(raw=None, hypno=None, channel_map=None, **kw):
        zicht["pneumo_hypno"] = list(hypno)
        zicht["pneumo_raw"] = list(raw.ch_names)
        zicht["channel_map"] = dict(channel_map or {})
        slaap_u = sum(1 for s in hypno if s != "W") / 120
        return {"respiratory": {"success": True, "events": [],
                                "summary": {"ahi_total": round(60 / slaap_u, 1),
                                            "index_denominator_h": slaap_u}}}

    monkeypatch.setattr(tasks, "run_sleep_staging", _staging)
    monkeypatch.setattr(tasks, "run_full_analysis", _yasa)
    monkeypatch.setattr(tasks, "run_pneumo_analysis", _pneumo)
    monkeypatch.setattr(tasks, "generate_pdf_report", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "generate_excel_report", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "generate_edfplus", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "generate_edfplus_job", lambda *a, **k: {"status": "done"})
    monkeypatch.setattr(tasks, "_send_email_notification",
                        lambda *a, **k: zicht.__setitem__("mail", zicht["mail"] + 1))
    import polygraphy_window
    monkeypatch.setattr(polygraphy_window, "build_polygraphy_hypnogram",
                        lambda raw, cm, n_epochs, manual_window_s=None:
                        (["N2"] * n_epochs, {"method": "signal_validity_window",
                                             "analysed_min": n_epochs / 2}))

    def _config(**extra):
        cfg = {"edf_path": str(edf), "eeg_ch": "C3:A2", "eog_ch": "EOG1:A2", "emg_ch": "EMG1",
               "pneumo_channels": dict(PNEUMO), "patient_info": {"lang": "nl"},
               "language": "nl", "study_type": "diagnostic_psg", **extra}
        (tmp_path / f"{JOB}_config.json").write_text(json.dumps(cfg))

    zicht["config"] = _config
    zicht["map"] = tmp_path
    return zicht


def _resultaat(map_):
    return json.loads((map_ / f"{JOB}_results.json").read_text())


# ── 1. hypnogramcorrectie ───────────────────────────────────────────────────────────────────────

def _corrigeer(werker, hypno, **extra):
    (werker["map"] / f"{JOB}_corrections.json").write_text(json.dumps(
        {"hypnogram": hypno, "n_changes": 100, "scorer": "tech", **extra}))
    return tasks.regenerate_with_corrections(JOB)


def test_na_een_hypnogramcorrectie_draait_de_analyse_opnieuw_op_het_nieuwe_hypnogram(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    assert _resultaat(werker["map"])["pneumo"]["respiratory"]["summary"]["ahi_total"] == 18.0
    nieuw = ["W"] * 100 + ["N2"] * 300

    uit = _corrigeer(werker, nieuw)

    assert uit["reanalysed"] is True
    assert werker["pneumo_hypno"] == nieuw, "de respiratoire analyse rekende op het oude hypnogram"
    assert werker["yasa_hypno"] == nieuw
    assert werker["staging"] == 1, "de automatische staging hoort niet opnieuw te draaien"
    res = _resultaat(werker["map"])
    # 60 events in 300 slaapepochs (2,5 u) in plaats van in 400 (3,33 u)
    assert res["pneumo"]["respiratory"]["summary"]["ahi_total"] == 24.0
    st = res["staging"]
    assert st["hypnogram"] == nieuw and st["is_manually_corrected"] and st["manual_scorer"] == "tech"
    assert st["hypnogram_ai"] == ["N2"] * N_EPOCHS, "het hypnogram van de staging moet bewaard blijven"
    w = [x for x in res["analysis_warnings"] if x["code"] == "hypnogram_manually_corrected"]
    assert len(w) == 1 and "opnieuw uitgevoerd" in w[0]["message"]
    assert "niet herberekend" not in w[0]["message"]


def test_een_tweede_correctie_houdt_het_hypnogram_van_de_staging(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)
    _corrigeer(werker, ["W"] * 50 + ["N2"] * 350)
    assert _resultaat(werker["map"])["staging"]["hypnogram_ai"] == ["N2"] * N_EPOCHS


def test_de_heranalyse_houdt_wat_de_rapporteditor_schreef_en_mailt_niet(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    assert werker["mail"] == 1
    pad = werker["map"] / f"{JOB}_results.json"
    res = json.loads(pad.read_text())
    res["patient_info"]["diagnosis"] = "conclusie van de arts"
    res["report_language"] = "fr"
    pad.write_text(json.dumps(res))

    _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)

    na = _resultaat(werker["map"])
    assert na["patient_info"]["diagnosis"] == "conclusie van de arts"
    assert na["report_language"] == "fr"
    assert werker["mail"] == 1


def test_manuele_eventcorrecties_van_voor_de_hypnogramcorrectie_gaan_opzij(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    (werker["map"] / f"{JOB}_events.json").write_text(json.dumps({"events": []}))

    _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)

    assert not (werker["map"] / f"{JOB}_events.json").exists()
    assert len(list(werker["map"].glob(f"{JOB}_events.voor_hypnogramcorrectie_*.json"))) == 1
    codes = [w["code"] for w in _resultaat(werker["map"])["analysis_warnings"]]
    assert "event_edits_archived" in codes


def test_zonder_bronbestand_zegt_het_verslag_wat_niet_herberekend_is_en_waarom(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    os.remove(werker["map"] / "opname.edf")

    uit = _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)

    assert uit["reanalysed"] is False
    w = [x for x in _resultaat(werker["map"])["analysis_warnings"]
         if x["code"] == "hypnogram_manually_corrected"]
    assert "niet herberekend" in w[0]["message"] and "bronbestand" in w[0]["message"]


def test_een_hypnogram_van_een_andere_lengte_wordt_niet_doorgerekend(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    with pytest.raises(ValueError, match="epochs"):
        tasks.run_analysis_job(JOB, correction={"hypnogram": ["N2"] * 10})


# ── 3. polygrafie op een bestand met EEG ────────────────────────────────────────────────────────

NEURO = {"C3:A2", "C4:A1", "EOG1:A2", "EMG1"}


def test_een_polygrafie_geeft_geen_eeg_door_aan_de_respiratoire_analyse(werker, monkeypatch):
    monkeypatch.setattr(tasks, "_detect_pneumo_channels",
                        lambda *a, **k: list(PNEUMO.values()) + ["C3:A2", "EMG1"])
    werker["config"](study_type="diagnostic_pg",
                     pneumo_channels={**PNEUMO, "eeg": "C3:A2", "emg": "EMG1"})

    tasks.run_analysis_job(JOB)

    assert not NEURO & set(werker["pneumo_raw"]), werker["pneumo_raw"]
    assert not NEURO & set(werker["channel_map"].values()), werker["channel_map"]
    assert set(PNEUMO.values()) <= set(werker["pneumo_raw"]), "de respiratoire kanalen blijven"
    assert werker["staging"] == 0


def test_een_psg_geeft_het_eeg_nog_altijd_door(werker):
    werker["config"]()
    tasks.run_analysis_job(JOB)
    assert {"C3:A2", "EOG1:A2", "EMG1"} <= set(werker["pneumo_raw"])
    assert werker["channel_map"].get("emg") == "EMG1"


def test_een_been_emg_onder_de_rol_emg_blijft_bij_polygrafie():
    kanalen, lijst, weg = tasks._without_neuro_channels(
        {"leg_l": "EMG tib l", "emg": "EMG tib l", "eeg": "C3"}, ["EMG tib l", "C3", "Flow"],
        ["EMG tib l", "C3", "Flow"])
    assert lijst == ["EMG tib l", "Flow"] and weg == ["C3"]
    assert kanalen == {"leg_l": "EMG tib l"}


# ── 2. de drie tabellen ─────────────────────────────────────────────────────────────────────────

def _met_hypnogram():
    res = _results()
    hypno = ["W"] * 20 + ["N1"] * 4 + ["N2"] * 300 + ["R"] * 76 + ["N2"] * 200
    res["staging"] = {"success": True, "hypnogram": hypno}
    # eerste helft ruglig (code 2), tweede helft links (code 1)
    res["pneumo"]["position"]["pos_per_epoch"] = [2] * 300 + [1] * 300
    res["pneumo"]["snore"] = {"success": True, "summary": {"snore_min": 10, "snore_pct_tst": 5,
                                                           "snore_index": 2},
                              # luid in de eerste 180 epochs, stil daarna
                              "rms_1s": ([2.0] * 5400 + [0.1] * 12600)}
    return res, hypno


def test_de_latentietabel_staat_op_het_verslag(tmp_path):
    res, _ = _met_hypnogram()
    txt = " ".join(_render(res, tmp_path).split())
    assert "Slaaplatentietijden" in txt
    assert "Vanaf inslapen (min)" in txt and "Vanaf begin opname (min)" in txt


def test_latenties_vanaf_begin_en_vanaf_inslapen():
    _, hypno = _met_hypnogram()
    lat = add.compute_stage_latencies(hypno)
    assert lat["N1"] == {"from_start": 10.0, "from_onset": 0.0}
    assert lat["N2"] == {"from_start": 12.0, "from_onset": 2.0}
    assert lat["R"] == {"from_start": 162.0, "from_onset": 152.0}
    assert lat["N3"] is None


def test_de_tabel_houding_maal_stadium_staat_op_het_verslag(tmp_path):
    res, _ = _met_hypnogram()
    txt = " ".join(_render(res, tmp_path).split())
    assert "Respiratoire events per slaapstadium en lichaamshouding" in txt
    assert "NREM ruglig" in txt


def test_houding_maal_stadium_telt_per_cel():
    _, hypno = _met_hypnogram()
    pos = [2] * 300 + [1] * 300
    events = ([{"type": "hypopnea", "epoch": 100, "duration_s": 20.0}] * 14      # NREM ruglig
              + [{"type": "obstructive", "epoch": 350, "duration_s": 30.0}] * 5  # REM links
              + [{"type": "obstructive", "epoch": 5, "duration_s": 30.0}]        # waak
              + [{"type": "rera", "epoch": 100, "duration_s": 12.0}])            # telt niet in de AHI
    ct = add.compute_position_stage_crosstab(events, hypno, pos, artifact_epochs=[30, 31])
    # epochs 20–299 slapen ruglig in NREM, min twee artefactepochs
    assert ct["nrem_supine"]["sleep_min"] == 139.0
    assert ct["nrem_supine"]["n_events"] == 14 and ct["nrem_supine"]["mean_dur"] == 20.0
    assert ct["nrem_supine"]["ahi"] == round(14 / (139 / 60), 1)
    assert ct["rem_nonsupine"]["sleep_min"] == 38.0 and ct["rem_nonsupine"]["n_events"] == 5
    assert ct["rem_supine"] == {"sleep_min": 0.0, "n_events": 0, "mean_dur": None, "ahi": None}


def test_een_cel_met_te_weinig_slaap_krijgt_geen_index():
    ct = add.compute_position_stage_crosstab(
        [{"type": "hypopnea", "epoch": 1}], ["N2"] * 4, [2] * 4, min_minutes=15.0)
    assert ct["nrem_supine"]["n_events"] == 1 and ct["nrem_supine"]["ahi"] is None


def test_de_snurktabel_staat_op_het_verslag_en_volgt_de_houding(tmp_path):
    res, hypno = _met_hypnogram()
    txt = " ".join(_render(res, tmp_path).split())
    assert "Snurken per slaapstadium en lichaamshouding" in txt
    cellen = add.compute_snoring_crosstab(res["pneumo"]["snore"]["rms_1s"], hypno,
                                          res["pneumo"]["position"]["pos_per_epoch"])
    # NREM ruglig = epochs 20–299; daarvan zijn 20–179 luid
    assert cellen["nrem_supine"] == {"snore": 160 * 30, "total": 280 * 30}
    assert cellen["nrem_nonsupine"]["snore"] == 0 and cellen["nrem_nonsupine"]["total"] > 0


def test_een_polygrafie_krijgt_geen_tabellen_per_slaapstadium(tmp_path):
    res = _als_worker(600)
    res["pneumo"]["position"]["pos_per_epoch"] = [2] * 600
    res["pneumo"]["snore"] = {"success": True, "summary": {}, "rms_1s": [1.0] * 18000}
    txt = " ".join(_render(res, tmp_path).split())
    for kop in ("Slaaplatentietijden", "Respiratoire events per slaapstadium",
                "Snurken per slaapstadium"):
        assert kop not in txt


def test_zonder_houding_per_epoch_verschijnt_er_geen_lege_tabel(tmp_path):
    res, _ = _met_hypnogram()
    res["pneumo"]["position"].pop("pos_per_epoch")
    txt = " ".join(_render(res, tmp_path).split())
    assert "Respiratoire events per slaapstadium en lichaamshouding" not in txt
    assert "Snurken per slaapstadium en lichaamshouding" not in txt
