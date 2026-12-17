"""Een vlak EEG, EOG of kin-EMG hoort op het verslag te staan (16-12-2026).

De stadiëring rekent met een vlak kanaal gewoon door. Op een voorbeeldnacht zakte REM van 117 naar
13 minuten toen het EOG halverwege uitviel, zonder één melding. `_validate_channels` ziet alleen
kanalen die ONTBREKEN, en het artefactaandeel verdunt zodra er een tweede EEG-kanaal meeloopt.
"""
import json
import sys
from pathlib import Path

import mne
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tasks  # noqa: E402
from generate_pdf_report import _clinical_flags  # noqa: E402
from signal_io import apply_dc_highpass  # noqa: E402
from staging_channels import flat_channel_warnings  # noqa: E402
from test_open_points_20261203 import (  # noqa: E402, F401
    JOB,
    KANALEN,
    _corrigeer,
    _resultaat,
    werker,
)

SF = 100
NAMEN = ["C3:A2", "EOG1:A2", "EMG1"]
ROL = {"eeg": 0, "eog": 1, "emg": 2}


def _data(n=SF * 1800):
    rng = np.random.default_rng(7)
    return np.vstack([rng.normal(0, 20e-6, n), rng.normal(0, 30e-6, n), rng.normal(0, 0.4e-6, n)])


def _raw(data, namen=NAMEN):
    info = mne.create_info(list(namen), SF, ["eeg", "eog", "emg"][:len(namen)])
    return mne.io.RawArray(data, info, verbose=False)


def _codes(raw, kanalen=NAMEN):
    return [w["code"] for w in flat_channel_warnings(raw, *kanalen)]


def test_een_gewone_opname_geeft_niets_ook_niet_bij_een_rustig_kin_emg():
    assert _codes(_raw(_data())) == []


@pytest.mark.parametrize("rol", ["eeg", "eog", "emg"])
@pytest.mark.parametrize("deel", [0.3, 0.5, 0.6, 1.0])
def test_een_vlak_kanaal_wordt_gemeld_met_naam_en_aandeel(rol, deel):
    d = _data()
    d[ROL[rol], int(d.shape[1] * (1 - deel)):] = 0
    w = flat_channel_warnings(_raw(d), *NAMEN)
    assert [x["code"] for x in w] == [f"{rol}_channel_flat"]
    assert w[0]["params"]["channel"] == NAMEN[ROL[rol]]
    assert float(w[0]["params"]["pct"]) == pytest.approx(100 * deel, abs=0.5)
    assert NAMEN[ROL[rol]] in w[0]["message"]


def test_tot_20_procent_vlak_blijft_stil():
    d = _data()
    d[1, int(d.shape[1] * 0.85):] = 0
    assert _codes(_raw(d)) == []


def test_een_kanaal_op_de_rail_blijft_vlak_na_de_hoogdoorlaat():
    """De hoogdoorlaat laat van een constante alleen afrondingsruis over. Een grens die met het
    kanaal meeschaalt ziet daar een gewoon signaal in."""
    d = _data()
    d[1] = 3.2e-3
    raw = _raw(d)
    assert apply_dc_highpass(raw)["applied"]
    assert _codes(raw) == ["eog_channel_flat"]


@pytest.mark.parametrize("rol,lsb_uv", [("eeg", 0.04), ("eeg", 1.0), ("eog", 0.04), ("eog", 1.0),
                                         ("emg", 0.04)])
@pytest.mark.parametrize("deel", [0.5, 1.0])
def test_een_dood_kanaal_met_bitruis_wordt_gemeld(rol, lsb_uv, deel):
    """Een los kanaal is zelden exact nul: de laatste bit flikkert. Op vijf PSG-IPA-nachten deed
    een dood EOG met zulke ruis evenveel kwaad als een vlak EOG (85 naar 60 % overeenkomst)."""
    d = _data()
    i = int(d.shape[1] * (1 - deel))
    d[ROL[rol], i:] = np.random.default_rng(1).integers(0, 2, d.shape[1] - i) * lsb_uv * 1e-6
    w = flat_channel_warnings(_raw(d), *NAMEN)
    assert [x["code"] for x in w] == [f"{rol}_channel_flat"]
    assert float(w[0]["params"]["pct"]) == pytest.approx(100 * deel, abs=0.5)


def test_de_stilste_levende_kanalen_blijven_stil():
    """De laagste waarden uit de ijking (20 PSG-IPA-bestanden en de YASA-voorbeeldnacht): EEG en
    EOG 2,7 uV, kin-EMG 0,13 uV per venster van 2 s. Een grens van 1 uV op het EMG keurt een gezond
    kin-EMG af."""
    d = _data()
    d[0] *= 2.8 / 20
    d[1] *= 2.7 / 30
    d[2] *= 0.14 / 0.4
    assert _codes(_raw(d)) == []


def test_een_ontbrekend_kanaal_is_een_andere_melding():
    assert _codes(_raw(_data()[:1], NAMEN[:1])) == []
    assert _codes(_raw(_data()), ["C3:A2", None, ""]) == []


def test_een_fout_in_de_controle_stopt_de_analyse_niet():
    class Stuk:
        ch_names = NAMEN
        info = {"sfreq": SF}

        def get_data(self, *a, **k):
            raise RuntimeError("stuk")
    assert flat_channel_warnings(Stuk(), *NAMEN) == []


# ── op het verslag ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
@pytest.mark.parametrize("rol", ["eeg", "eog", "emg"])
def test_de_melding_staat_in_elke_taal_bij_de_aandachtspunten(lang, rol):
    d = _data()
    d[ROL[rol], d.shape[1] // 2:] = 0
    w = flat_channel_warnings(_raw(d), *NAMEN)
    uit = _clinical_flags({}, {}, {}, {}, lang=lang, warnings=w)
    assert len(uit) == 1 and "{" not in uit[0]
    assert NAMEN[ROL[rol]] in uit[0] and "50.0" in uit[0]
    if lang != "nl":
        assert uit[0] != w[0]["message"], "de Nederlandse tekst staat op een anderstalig verslag"


def test_een_kanaalnaam_met_opmaaktekens_breekt_het_verslag_niet():
    w = [{"code": "eog_channel_flat", "message": "x", "params": {"channel": "<b E1&M2", "pct": "50.0"}}]
    uit = _clinical_flags({}, {}, {}, {}, lang="nl", warnings=w)
    assert "&lt;b E1&amp;M2" in uit[0]


def test_zonder_gegevens_valt_de_melding_terug_op_haar_eigen_tekst():
    w = [{"code": "eog_channel_flat", "message": "EOG vlak."}]
    assert _clinical_flags({}, {}, {}, {}, lang="en", warnings=w) == ["EOG vlak."]


# ── in de worker ────────────────────────────────────────────────────────────────────────────────

def test_de_worker_meldt_het_ook_na_een_hypnogramcorrectie(werker, monkeypatch):  # noqa: F811
    d = _data()
    d[1, d.shape[1] // 2:] = 0
    nep = tasks._load_edf

    def _laad(pad, nodig, label="EDF"):
        return _raw(d) if label == "STAGING" else nep(pad, nodig, label=label)
    monkeypatch.setattr(tasks, "_load_edf", _laad)
    werker["config"](extra_eeg_ch=["C3:A2", "C4:A1"])
    tasks.run_analysis_job(JOB)

    def _tel():
        return [w["code"] for w in _resultaat(werker["map"])["analysis_warnings"]].count("eog_channel_flat")
    assert _tel() == 1
    _corrigeer(werker, ["W"] * 100 + ["N2"] * 300)
    assert _tel() == 1, "weg of verdubbeld na de correctie"


def test_een_polygrafie_krijgt_geen_stadieringsmelding(werker):  # noqa: F811
    werker["config"](study_type="diagnostic_pg")
    tasks.run_analysis_job(JOB)
    res = _resultaat(werker["map"])
    assert json.dumps(res["analysis_warnings"]).count("_channel_flat") == 0


@pytest.mark.parametrize("lang,stadia,arousal", [
    ("nl", "slaapstadia", "arousals"), ("fr", "stades de sommeil", "micro-éveils"),
    ("en", "sleep stages", "arousals"), ("de", "Schlafstadien", "Arousals")])
def test_eog_en_emg_noemen_stadia_en_arousals(lang, stadia, arousal):
    """Gemeten op een volledige analyse: een dood kin-EMG verschoof ook de stadia (REM 34,5 naar
    60 min) en de arousals buiten REM (197 naar 156). Een tekst die alleen REM-arousals noemt
    stelt de lezer ten onrechte gerust."""
    d = _data()
    d[1:] = 0
    w = flat_channel_warnings(_raw(d), *NAMEN)
    uit = _clinical_flags({}, {}, {}, {}, lang=lang, warnings=w)
    assert len(uit) == 2
    for regel in uit:
        assert stadia in regel and arousal in regel
