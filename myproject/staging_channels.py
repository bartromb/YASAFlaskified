"""Stadiëringskanalen zonder signaal melden: vlak, of dood met alleen ruis.

De slaapstadiëring rekent met een dood EEG, EOG of kin-EMG gewoon door en geeft een hypnogram
terug dat er normaal uitziet. Deze module meldt het, en zoekt het losgekoppelde einde dat
`yasa_analysis.run_sleep_staging` buiten de stadiëring houdt.

Vlak komt uit psgscoring (schaalvrij, grens 20 % = "poor"). Een dood kanaal met ruis ziet dat
niet: op zijn eigen schaal is ruis een gewoon signaal. Daarvoor geldt een grens in µV. Niet uit
`signal_quality.py`: die noemt een kanaal "LOC" en een rustig kin-EMG onbruikbaar.
"""
import logging

import numpy as np

logger = logging.getLogger("yasaflaskified.staging_channels")

#: Boven dit aandeel van de opname is het kanaal "poor" in psgscoring.
FLAT_PCT_MAX = 20.0

#: Standaarddeviatie per venster van 2 s waaronder een kanaal geen signaal draagt, in volt.
#: Geijkt op 16-12-2026 op 20 PSG-IPA-bestanden en de YASA-voorbeeldnacht. De stilste 0,1 % van de
#: vensters op levende kanalen: EEG 2,9 µV, EOG 2,7 µV, kin-EMG 0,13 µV (mediaan daar 0,45 µV).
#: Een flikkerende laatste bit geeft de helft van de bitstap: 0,5 µV bij een bitstap van 1 µV.
#: Het kin-EMG heeft daarom een eigen, lagere grens; daar is bitruis van 1 µV niet van een gezond,
#: rustig signaal te onderscheiden en blijft ze ongemeld.
#: YASA rekent in µV, dus een kanaal dat door een verkeerde eenheid veel te klein is, hoort hier ook.
SIGNAL_FLOOR_V = {"eeg": 1e-6, "eog": 1e-6, "emg": 1e-7}

EPOCH_S = 30
#: Een los einde wordt vanaf 5 min weggeknipt; YASA heeft zelf minstens 5 min signaal nodig.
MIN_TAIL_EPOCHS = 10
MIN_LIVE_EPOCHS = 10
#: Vanaf dit aandeel staat het op het verslag.
TAIL_PCT_REPORT = 5.0

_TAIL_MESSAGE = ("De laatste {minutes} min van de opname ({pct} %) geven geen signaal op EEG en EOG, "
                 "vermoedelijk na het loskoppelen. Dat stuk is niet gestadieerd en telt niet mee in "
                 "TIB, slaapefficiëntie en artefactaandeel.")

_MESSAGES = {
    "eeg": ("EEG-kanaal {channel} geeft in {pct} % van de gebruikte opnametijd geen signaal (vlak of alleen"
            " ruis). De slaapstadia rusten op dit kanaal en kunnen onjuist zijn, en daarmee "
            "ook de slaaptijd en de indexen per uur slaap. Controleer het hypnogram of kies "
            "een ander EEG-kanaal."),
    "eog": ("EOG-kanaal {channel} geeft in {pct} % van de gebruikte opnametijd geen signaal (vlak of alleen"
            " ruis). De slaapstadia, vooral waak en REM, en de arousals kunnen daardoor "
            "onjuist zijn. Controleer het hypnogram of kies een ander EOG-kanaal."),
    "emg": ("Kin-EMG-kanaal {channel} geeft in {pct} % van de gebruikte opnametijd geen signaal (vlak of "
            "alleen ruis). De slaapstadia, vooral REM, en de arousals kunnen daardoor onjuist"
            " zijn. Controleer het hypnogram of kies een ander kin-EMG-kanaal."),
}


def _dead_windows(x: np.ndarray, sf: float, floor_v: float) -> np.ndarray:
    """Per venster van 2 s: minder signaal dan `floor_v`?"""
    win = max(int(2 * sf), 2)
    n = len(x) // win
    return x[:n * win].reshape(n, win).std(axis=1) < floor_v


def dead_tail_start(raw, eeg_ch, eog_ch, emg_ch=None) -> int | None:
    """Eerste epoch van een einde zonder signaal op EEG én EOG, of None.

    Na het loskoppelen loopt de recorder vaak door. YASA schaalt zijn kenmerken over de hele
    opname, dus zo'n stuk verschuift ook de stadia van het deel met signaal. Het kin-EMG telt niet
    mee: bitruis is daar niet altijd van een rustig signaal te onderscheiden. Leeft het EEG of het
    EOG nog, dan is er niets weg te knippen maar een kanaal te controleren.
    """
    try:
        sf = float(raw.info["sfreq"])
        n_epochs = int(raw.n_times / sf // EPOCH_S)
        dead = np.ones(n_epochs, dtype=bool)
        for role, channel in (("eeg", eeg_ch), ("eog", eog_ch)):
            if not channel or channel not in raw.ch_names:
                if role == "eeg":
                    return None
                continue
            w = _dead_windows(raw.get_data(picks=[channel])[0], sf, SIGNAL_FLOOR_V[role])
            per = EPOCH_S // 2
            w = np.pad(w, (0, max(0, n_epochs * per - w.size)), constant_values=True)
            dead &= w[:n_epochs * per].reshape(n_epochs, per).mean(axis=1) > 0.5
    except Exception as e:  # noqa: BLE001 — zonder dit oordeel stadieert YASA de hele opname
        logger.warning("Zoeken naar een los einde mislukt: %s: %s", type(e).__name__, e)
        return None
    live = np.flatnonzero(~dead)
    if live.size == 0:
        return None
    start = int(live[-1]) + 1
    if start < MIN_LIVE_EPOCHS or n_epochs - start < MIN_TAIL_EPOCHS:
        return None
    return start


def dead_tail_info(start: int, n_epochs: int) -> dict:
    """Omvang van het losse einde, voor het resultaat en de melding."""
    n = n_epochs - start
    return {"start_epoch": start, "n_epochs": n, "minutes": n * EPOCH_S / 60,
            "pct": round(100 * n / n_epochs, 1)}


def find_dead_tail(raw, eeg_ch, eog_ch, emg_ch=None) -> dict | None:
    """Omvang van het losse einde van deze opname, of None."""
    start = dead_tail_start(raw, eeg_ch, eog_ch, emg_ch)
    if start is None:
        return None
    return dead_tail_info(start, int(raw.n_times / float(raw.info["sfreq"]) // EPOCH_S))


def used_epochs(hypno, dead_tail: dict | None) -> int:
    """Aantal epochs waarop slaapefficiëntie en artefactaandeel rusten: de opname zonder los einde.

    Staat er slaap in dat einde (manueel gescoord, of de terugval op N2), dan telt de hele opname.
    """
    n = len(hypno)
    start = (dead_tail or {}).get("start_epoch")
    if start is None or any(s != "W" for s in hypno[start:]):
        return n
    return min(start, n)


def tail_warning(info: dict) -> dict:
    """De melding over het losse einde.

    Een eigen code: onder `recording_dead_tail` (0.40.12) telde het einde nog als waak, en een
    verslag van toen moet dat blijven zeggen.
    """
    params = {"minutes": f"{info['minutes']:.0f}", "pct": f"{info['pct']:.1f}"}
    return {"code": "recording_dead_tail_excluded", "severity": "info",
            "message": _TAIL_MESSAGE.format(**params), "params": params}


def flat_channel_warnings(raw, eeg_ch, eog_ch, emg_ch) -> list[dict]:
    """`analysis_warnings` over de stadiëringskanalen.

    Eén melding per kanaal dat meer dan 20 % van de gebruikte tijd geen signaal geeft, en één voor
    een weggeknipt einde. Een ontbrekend kanaal hoort bij `tasks._validate_channels`. Een fout in
    deze controle houdt de analyse niet tegen.
    """
    warnings: list[dict] = []
    info = find_dead_tail(raw, eeg_ch, eog_ch, emg_ch)
    if info is not None:
        if info["pct"] > TAIL_PCT_REPORT:
            warnings.append(tail_warning(info))
        raw = raw.copy().crop(0, info["start_epoch"] * EPOCH_S, include_tmax=False)
    for role, channel in (("eeg", eeg_ch), ("eog", eog_ch), ("emg", emg_ch)):
        if not channel or channel not in raw.ch_names:
            continue
        try:
            from psgscoring.signal_quality_channels import assess_signal_quality
            quality = assess_signal_quality(raw, {role: channel})["channels"][role]
            pct = max(float(quality["flat_pct"]),
                      100.0 * float(np.mean(_dead_windows(
                          raw.get_data(picks=[channel])[0], float(raw.info["sfreq"]),
                          SIGNAL_FLOOR_V[role]))))
        except Exception as e:  # noqa: BLE001 — een controle mag de analyse niet stoppen
            logger.warning("Vlakheidscontrole van %s (%s) mislukt: %s: %s",
                           channel, role, type(e).__name__, e)
            continue
        if pct <= FLAT_PCT_MAX:
            continue
        params = {"channel": str(channel), "pct": f"{pct:.1f}"}
        logger.warning("%s-kanaal %s geeft in %s %% van de gebruikte opnametijd geen signaal",
                       role.upper(), channel, params["pct"])
        warnings.append({"code": f"{role}_channel_flat", "severity": "warning",
                         "message": _MESSAGES[role].format(**params), "params": params})
    return warnings
