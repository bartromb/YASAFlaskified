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


# ── Eén bron voor "welke index, welk label, welke toestand" ──────────────────────────────────
# PDF, resultatenpagina, Excel en FHIR beantwoordden elk voor zich of een studie een polygrafie
# is, of de nacht in twee delen valt en of er een getal is. De pagina kende geen van de drie.

def position_is_coded(pneumo: dict | None) -> bool:
    """Is de houdingscodering herkend? Zo niet, dan is elke rug/niet-rug-uitspraak een gok."""
    samenvatting = ((pneumo or {}).get("position") or {}).get("summary") or {}
    return str(samenvatting.get("position_mapping_method") or "") == "coded"


def split_state(pneumo: dict | None) -> dict | None:
    """De toestand van een split-night, of None als de nacht niet gesplitst is.

    `reliable`: het diagnostische deel draagt een index. `diagnostic` en `therapeutic` zijn de
    AHI die het beeld draagt (inclusief ongetypeerde apneus zodra die een vijfde uitmaken).
    """
    sn = (pneumo or {}).get("split_night") or {}
    if not sn.get("detected"):
        return None
    seg = sn.get("segments") or {}

    def _beste(deel):
        d = seg.get(deel) or {}
        v = d.get("ahi_incl_uncertain") if (d.get("uncertain_fraction") or 0) >= 0.20 else d.get("ahi")
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    return {"reliable": bool((seg.get("diagnostic") or {}).get("reliable")),
            "diagnostic": _beste("diagnostic"), "therapeutic": _beste("therapeutic"),
            "breakpoint_s": sn.get("breakpoint_s")}


def _getal(v):
    import math
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def fmt_index(v, decimals: int = 1) -> str:
    """Een index als tekst: een streepje als hij ontbreekt, en 0,0 als hij nul is.

    `"%.1f" % (v or 0)` maakte van een niet-berekenbare AHI een groene 0,0; `v or "—"` maakte van
    een gemeten 0,0 een streepje.
    """
    f = _getal(v)
    return "—" if f is None else f"{f:.{decimals}f}"


def severity_tone(ahi) -> str:
    """Bootstrap-kleur bij een index; 'secondary' (grijs) als er geen getal is."""
    f = _getal(ahi)
    if f is None:
        return "secondary"
    return "danger" if f >= 30 else "warning" if f >= 15 else "info" if f >= 5 else "success"


def respiratory_view(results: dict | None) -> dict:
    """Wat de resultatenpagina over de ademhaling mag tonen, in dezelfde vorm als het verslag."""
    results = results or {}
    pneumo = results.get("pneumo") or {}
    resp = pneumo.get("respiratory") or {}
    rsum = resp.get("summary") or {}
    is_pg = bool(results.get("is_polygraphy"))
    split = split_state(pneumo)
    ahi = _getal(rsum.get("ahi_total")) if resp.get("success") is not False else None

    # De kop draagt het getal waarop de diagnose rust. Bij een split-night is dat het
    # diagnostische deel; is dat te kort, dan is er geen getal dat een ernstklasse mag dragen.
    kop, kop_soort = ahi, "night"
    if split is not None:
        if split["reliable"] and split["diagnostic"] is not None:
            kop, kop_soort = split["diagnostic"], "split_diagnostic"
        else:
            kop_soort = "split_short"
    classificeerbaar = kop is not None and kop_soort != "split_short"
    return {
        "is_polygraphy": is_pg,
        "idx": "REI" if is_pg else "AHI",
        "ahi": ahi, "ahi_txt": fmt_index(ahi),
        "headline": kop, "headline_txt": fmt_index(kop), "headline_kind": kop_soort,
        "tone": severity_tone(kop) if classificeerbaar else "secondary",
        "severity": (rsum.get("severity") if (classificeerbaar and kop_soort == "night") else None),
        "split": split,
        # Nachtoordelen zijn op een split-night oordelen over twee onvergelijkbare helften.
        "night_claims": split is None,
        "posa_claimable": position_is_coded(pneumo) and split is None,
        "reason": rsum.get("index_unavailable_reason") or resp.get("error"),
    }
