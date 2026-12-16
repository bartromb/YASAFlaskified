"""Vlakke stadiëringskanalen melden.

De slaapstadiëring rekent met een vlak EEG, EOG of kin-EMG gewoon door en geeft een hypnogram
terug dat er normaal uitziet. Deze module meldt het; aan de stadiëring zelf verandert niets.

Het oordeel komt uit psgscoring (schaalvrij, grens 20 % = "poor"). Niet uit `signal_quality.py`:
die noemt een kanaal "LOC" en een rustig kin-EMG onbruikbaar.
"""
import logging

import numpy as np

logger = logging.getLogger("yasaflaskified.staging_channels")

#: Boven dit aandeel van de opname is het kanaal "poor" in psgscoring.
FLAT_PCT_MAX = 20.0

#: Geen signaal, alleen afrondingsruis (0,001 µV). psgscoring legt zijn grens op een fractie van
#: de eigen schaal van het kanaal; van een constante waarde laat onze hoogdoorlaat ruis van
#: 1e-14 µV over, en die lijkt op die schaal een gewoon signaal.
NUMERIC_FLOOR_V = 1e-9

_MESSAGES = {
    "eeg": ("EEG-kanaal {channel} is vlak in {pct} % van de opname. De slaapstadia rusten op dit "
            "kanaal en kunnen onjuist zijn, en daarmee ook de slaaptijd en de indexen per uur "
            "slaap. Controleer het hypnogram of kies een ander EEG-kanaal."),
    "eog": ("EOG-kanaal {channel} is vlak in {pct} % van de opname. De slaapstadia, vooral waak en "
            "REM, en de arousals kunnen daardoor onjuist zijn. Controleer het hypnogram of kies "
            "een ander EOG-kanaal."),
    "emg": ("Kin-EMG-kanaal {channel} is vlak in {pct} % van de opname. De slaapstadia, vooral "
            "REM, en de arousals kunnen daardoor onjuist zijn. Controleer het hypnogram of kies "
            "een ander kin-EMG-kanaal."),
}


def _numerically_flat_pct(x: np.ndarray, sf: float) -> float:
    """Aandeel vensters van 2 s zonder enig signaal."""
    win = max(int(2 * sf), 2)
    n = len(x) // win
    if n == 0:
        return 0.0
    return 100.0 * float(np.mean(x[:n * win].reshape(n, win).std(axis=1) < NUMERIC_FLOOR_V))


def flat_channel_warnings(raw, eeg_ch, eog_ch, emg_ch) -> list[dict]:
    """`analysis_warnings` voor elk gekozen kanaal dat meer dan 20 % van de opname vlak is.

    Een ontbrekend kanaal hoort bij `tasks._validate_channels`. Een fout in deze controle houdt
    de analyse niet tegen.
    """
    warnings: list[dict] = []
    for role, channel in (("eeg", eeg_ch), ("eog", eog_ch), ("emg", emg_ch)):
        if not channel or channel not in raw.ch_names:
            continue
        try:
            from psgscoring.signal_quality_channels import assess_signal_quality
            quality = assess_signal_quality(raw, {role: channel})["channels"][role]
            pct = max(float(quality["flat_pct"]),
                      _numerically_flat_pct(raw.get_data(picks=[channel])[0],
                                            float(raw.info["sfreq"])))
        except Exception as e:  # noqa: BLE001 — een controle mag de analyse niet stoppen
            logger.warning("Vlakheidscontrole van %s (%s) mislukt: %s: %s",
                           channel, role, type(e).__name__, e)
            continue
        if pct <= FLAT_PCT_MAX:
            continue
        params = {"channel": str(channel), "pct": f"{pct:.1f}"}
        logger.warning("%s-kanaal %s is vlak in %s %% van de opname",
                       role.upper(), channel, params["pct"])
        warnings.append({"code": f"{role}_channel_flat", "severity": "warning",
                         "message": _MESSAGES[role].format(**params), "params": params})
    return warnings
