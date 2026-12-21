"""Slaapstatistieken en opschaling van een hypnogram, in eigen beheer.

`yasa.sleep_statistics` en `yasa.hypno_upsample_to_data` verdwijnen in YASA 0.9. De opvolger
`Hypnogram.sleep_statistics` geeft geen NREM, %NREM, Lat_N1, Lat_N2 en Lat_N3; die staan op ons
verslag. Formules, sleutels en volgorde zijn die van YASA (BSD-3, R. Vallat); de toetsen
vergelijken ze ermee zolang de functies bestaan.

Hypnogrammen zijn hier gehele getallen: 0 waak, 1 N1, 2 N2, 3 N3, 4 REM, één waarde per 30 s.
"""
import numpy as np

EPOCH_S = 30
UNSCORED = -2
_STAGES = {"N1": 1, "N2": 2, "N3": 3, "REM": 4}


def sleep_statistics(hypno) -> dict:
    """Slaapstatistieken: duren en latenties in minuten, aandelen in procent.

    Latenties tellen vanaf het begin van de opname. Een stadium dat niet voorkomt heeft latentie
    NaN. Een hypnogram zonder slaap geeft een `ValueError`: er is dan niets om te delen.
    """
    h = np.asarray(hypno)
    slaap = np.flatnonzero(h > 0)
    if slaap.size == 0:
        raise ValueError("hypnogram zonder slaap: geen slaapstatistieken")
    spt = h[slaap[0]:slaap[-1] + 1]
    epochs: dict[str, float] = {"TIB": h.size, "SPT": spt.size,
                                "WASO": np.count_nonzero(spt == 0), "TST": slaap.size}
    for naam, code in _STAGES.items():
        epochs[naam] = np.count_nonzero(h == code)
    epochs["NREM"] = epochs["N1"] + epochs["N2"] + epochs["N3"]
    epochs["SOL"] = slaap[0]
    for naam, code in _STAGES.items():
        waar = np.flatnonzero(h == code)
        epochs[f"Lat_{naam}"] = waar[0] if waar.size else np.nan
    stats = {k: float(v) * EPOCH_S / 60 for k, v in epochs.items()}
    for naam in (*_STAGES, "NREM"):
        stats[f"%{naam}"] = 100 * stats[naam] / stats["TST"]
    stats["SE"] = 100 * stats["TST"] / stats["TIB"]
    stats["SME"] = 100 * stats["TST"] / stats["SPT"]
    return stats


def upsample_to_data(hypno, sf_data: float, n_samples: int) -> np.ndarray:
    """Het hypnogram per monster, even lang als de data.

    Data voorbij het laatste epoch is niet gescoord (-2), geen waak.
    """
    per_epoch = float(sf_data) * EPOCH_S
    if not per_epoch.is_integer():
        raise ValueError(f"{sf_data} Hz geeft geen geheel aantal monsters per epoch")
    op = np.repeat(np.asarray(hypno), int(per_epoch))[:n_samples]
    return np.pad(op, (0, n_samples - op.size), constant_values=UNSCORED)
