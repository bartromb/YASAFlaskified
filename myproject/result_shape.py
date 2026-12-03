"""Eén vorm voor opgeslagen resultaten, wat de worker er ook in schreef.

Een polygrafie doorloopt de EEG-analyse niet. Tot 0.40.2 schreef de worker dan alleen `staging`,
`sleep_statistics`, `artifacts` en `hypnogram_timeline`; `meta`, `spindles`, `slow_waves`, `rem`,
`bandpower` en `sleep_cycles` ontbraken. Elke lezer die een PSG verwachtte strandde of viel stil
terug op een standaardwaarde: de resultatenpagina gaf een foutpagina, het verslag toonde geen duur
en tekende het overzicht op een vaste as van acht uur.

`normalize_results` vult die sleutels aan met wat ze betekenen ("niet uitgevoerd"), zonder iets te
verzinnen. De worker roept ze aan vóór het opslaan, de lezers bij het laden, zodat ook oudere
bestanden op schijf dezelfde vorm krijgen.
"""
from __future__ import annotations

from hypno_timeline import timeline_of

#: Analyses die alleen op een EEG draaien.
EEG_BLOKKEN = ("spindles", "slow_waves", "rem", "bandpower", "sleep_cycles")

GEEN_EEG = "polygrafie — geen EEG"


def recording_minutes(results: dict | None) -> float | None:
    """Opnameduur in minuten: uit `meta`, anders uit het aantal epochs van het hypnogram."""
    results = results or {}
    duur = (results.get("meta") or {}).get("duration_min")
    if isinstance(duur, (int, float)) and duur > 0:
        return float(duur)
    hypno = (results.get("staging") or {}).get("hypnogram") or []
    n = len(hypno) or len(timeline_of(results))
    return n * 0.5 if n else None


def normalize_results(results: dict | None) -> dict:
    """Vul ontbrekende blokken aan (in place) en geef dezelfde dict terug. Idempotent."""
    if not isinstance(results, dict):
        return {}
    meta = results.get("meta")
    if not isinstance(meta, dict):
        meta = results["meta"] = {}
    if not isinstance(meta.get("duration_min"), (int, float)):
        duur = recording_minutes(results)
        if duur is not None:
            meta["duration_min"] = duur

    results["hypnogram_timeline"] = {"timeline": timeline_of(results)}

    reden = GEEN_EEG if results.get("is_polygraphy") else "niet beschikbaar in dit resultaat"
    for blok in EEG_BLOKKEN:
        if not isinstance(results.get(blok), dict):
            results[blok] = {"success": False, "error": reden, "not_run": True}
    results["bandpower"].setdefault("per_stage", {})

    stats = results.get("sleep_statistics")
    if not isinstance(stats, dict):
        stats = results["sleep_statistics"] = {"success": False, "error": reden}
    if not isinstance(stats.get("stats"), dict):
        stats["stats"] = {}
    if not isinstance(results.get("pneumo"), dict):
        results["pneumo"] = {}
    return results


def report_language(results: dict | None, upload_folder: str | None = None,
                    job_id: str | None = None, default: str = "en") -> str:
    """De taal waarin het verslag van deze analyse gemaakt is.

    Volgorde: `report_language` in het resultaat (de worker schrijft het sinds 0.40.3), dan
    `language` in de jobconfig, dan `patient_info.lang`, dan `default`. Tot 0.40.2 nam elk
    opnieuw gemaakt verslag de taal van de sessie van wie klikte, of viel het op Engels terug:
    een Nederlands verslag kwam na een hypnogramcorrectie in het Engels terug.
    """
    import json
    import os

    results = results or {}
    taal = results.get("report_language")
    if not taal and upload_folder and job_id:
        try:
            with open(os.path.join(upload_folder, f"{job_id}_config.json")) as f:
                taal = (json.load(f) or {}).get("language")
        except (OSError, ValueError):
            taal = None
    return taal or (results.get("patient_info") or {}).get("lang") or default


def rem_latency_from_onset(stats: dict | None):
    """REM-latentie volgens de AASM: van het inslapen tot het eerste REM-epoch, in minuten.

    YASA's `Lat_REM` telt vanaf het begin van de opname en bevat dus de inslaaplatentie. Tot
    0.40.4 stond dat getal als "REM-latentie" op het verslag, naast de norm "< 120 min" die voor
    de AASM-definitie geldt. None als een van beide ontbreekt (geen REM, geen slaap).
    """
    import math
    try:
        lat = float((stats or {}).get("Lat_REM"))
        sol = float((stats or {}).get("SOL"))
    except (TypeError, ValueError):
        return None
    if math.isnan(lat) or math.isnan(sol):
        return None
    return round(max(lat - sol, 0.0), 1)


def with_rem_latency(stats: dict | None) -> dict:
    """De statistieken met `Lat_REM_onset` direct na `Lat_REM`; het origineel blijft ongewijzigd."""
    uit = {}
    for k, v in (stats or {}).items():
        if k == "Lat_REM_onset":
            continue
        uit[k] = v
        if k == "Lat_REM":
            uit["Lat_REM_onset"] = rem_latency_from_onset(stats)
    return uit
