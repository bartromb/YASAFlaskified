"""tests/test_flatline_edges_20261217.py — een vlak stuk aan het begin van het signaal telt mee.

`_check_flatline` zocht overgangen tussen gewoon en vlak. Een vlak stuk dat bij de eerste sample
begint heeft geen begin-overgang: het telde niet mee, schoof de paren van de andere stukken op, of
liet de toets vallen met een vormfout, waarna het kanaal "onbruikbaar" heette.
"""

import os
import sys

import mne
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import signal_quality as sq  # noqa: E402

SF = 100
DUUR_S = 600


def _signaal(*vlak):
    """Ruis met vlakke stukken van (begin, einde) in seconden."""
    x = np.random.default_rng(0).normal(0, 20, SF * DUUR_S)
    for a, b in vlak:
        x[int(a * SF):int(b * SF)] = 0
    return x


@pytest.mark.parametrize("vlak", [
    [(0, 60)],
    [(540, 600)],
    [(0, 60), (540, 600)],
    [(0, 30), (100, 160)],
    [(0, 0.05), (100, 160), (300, 360)],
    [(0, 600)],
])
def test_elk_vlak_stuk_telt_een_keer(vlak):
    verwacht = sum(b - a for a, b in vlak if b - a >= 5) / DUUR_S
    assert sq._check_flatline(_signaal(*vlak), SF) == pytest.approx(verwacht, abs=1e-3)


def test_zonder_vlak_stuk_nul():
    assert sq._check_flatline(_signaal(), SF) == 0.0


def test_twee_gelijke_samples_vooraan_maken_een_kanaal_niet_onbruikbaar():
    """Zo viel het kin-EMG van twee klinieknachten op "onbruikbaar"."""
    x = _signaal()
    for s in range(0, DUUR_S, 2):      # veel korte herhalingen, de eerste op sample 0
        x[s * SF:s * SF + 3] = x[s * SF]
    raw = mne.io.RawArray(x[None] * 1e-6, mne.create_info(["EMG1"], SF, "misc"), verbose=False)
    r = sq.check_signal_quality(raw, {"EMG1": "emg"})
    kanaal = (r.get("channels") or r)["EMG1"]
    assert not any("error" in i for i in kanaal["issues"])
    assert kanaal["flatline_pct"] == 0.0
