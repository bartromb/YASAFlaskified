from __future__ import annotations

"""
event_api.py — YASAFlaskified v0.8.37
===================================
Server-side event beheer: laden, opslaan, herberekenen AHI.

Event-formaat (één event):
  {
    "id":       "uuid4-string",
    "type":     "OA" | "CA" | "MA" | "H" | "AR" | "RERA",
    "t_start":  float,   # seconden vanaf begin opname
    "t_end":    float,
    "duration": float,   # t_end - t_start
    "epoch":    int,     # 30s-epoch index
    "source":   "ai" | "manual",
    "scorer":   str,
    "modified_at": iso-str,
  }

Events worden opgeslagen in {job_id}_events.json.
Bij opslaan wordt AHI/OAHI automatisch herberekend.
"""

import json
import logging
import os
import uuid
from datetime import datetime, timezone

from job_store import job_lock, write_json_atomic

logger = logging.getLogger("yasaflaskified.event_api")

# ── Event-types ────────────────────────────────────────────────────────────
EVENT_TYPES = {
    "OA":   {"label": "Obstructief apnea",  "color": "#e74c3c", "min_dur": 10.0},
    "CA":   {"label": "Centraal apnea",     "color": "#3498db", "min_dur": 10.0},
    "MA":   {"label": "Gemengd apnea",      "color": "#9b59b6", "min_dur": 10.0},
    "H":    {"label": "Hypopnea",           "color": "#f39c12", "min_dur": 10.0},
    "AR":   {"label": "Arousal",            "color": "#2ecc71", "min_dur":  3.0},
    "RERA": {"label": "RERA",               "color": "#1abc9c", "min_dur": 10.0},
}

# Apnea-types die meetellen voor AHI
AHI_TYPES  = {"OA", "CA", "MA", "H"}
# OAHI = obstructieve apneas + hypopneas (excl. centraal, gemengd)
OAHI_TYPES = {"OA", "H"}


# ── Hulpfuncties ─────────────────────────────────────────────────────────────

def _events_path(job_id: str, upload_folder: str) -> str:
    return os.path.join(upload_folder, f"{job_id}_events.json")


def _results_path(job_id: str, upload_folder: str) -> str:
    return os.path.join(upload_folder, f"{job_id}_results.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_id() -> str:
    return str(uuid.uuid4())


# ── Laden ─────────────────────────────────────────────────────────────────────

def load_events(job_id: str, upload_folder: str) -> list[dict]:
    """
    Laad events voor job_id.
    1. Probeer {job_id}_events.json (manueel gecorrigeerd)
    2. Extraheer uit results.json (AI-gegenereerd)
    3. Geef lege lijst terug als niets gevonden
    """
    path = _events_path(job_id, upload_folder)
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)
        return data.get("events", [])

    # Fallback: extraheer AI-events uit results.json
    return _extract_ai_events(job_id, upload_folder)


def _extract_ai_events(job_id: str, upload_folder: str) -> list[dict]:
    """
    Zet YASA pneumo-resultaten om naar event-lijst.
    Vult t_start/t_end op basis van epoch-index (30s rasters).
    """
    res_path = _results_path(job_id, upload_folder)
    if not os.path.exists(res_path):
        return []

    with open(res_path) as f:
        results = json.load(f)
    events = _ai_events_from(results)
    logger.info("AI-events geëxtraheerd voor %s: %d events", job_id, len(events))
    return events


def _ai_events_from(results: dict) -> list[dict]:
    """De eventlijst van de analyse zelf, in het formaat van de editor."""
    pneumo = results.get("pneumo") or {}
    resp   = pneumo.get("respiratory") or {}
    events = []

    # Respiratoire events (als gedetailleerde lijst aanwezig)
    for ev in resp.get("events", []):
        t_start = float(ev.get("t_start", ev.get("onset_s", 0)))
        dur     = float(ev.get("duration", ev.get("duration_s", 10)))
        ev_type = _map_yasa_type(ev.get("type", "OA"))
        events.append({
            "id":          _make_id(),
            "type":        ev_type,
            "t_start":     t_start,
            "t_end":       t_start + dur,
            "duration":    dur,
            "epoch":       int(t_start // 30),
            "source":      "ai",
            "scorer":      "YASA",
            "modified_at": _now_iso(),
        })

    # Arousals
    arous = pneumo.get("arousal") or {}
    for ev in arous.get("events", []):
        t_start = float(ev.get("t_start", ev.get("onset_s", 0)))
        dur     = float(ev.get("duration", 5.0))
        events.append({
            "id":          _make_id(),
            "type":        "AR",
            "t_start":     t_start,
            "t_end":       t_start + dur,
            "duration":    dur,
            "epoch":       int(t_start // 30),
            "source":      "ai",
            "scorer":      "YASA",
            "modified_at": _now_iso(),
        })

    return events


def _map_yasa_type(yasa_type: str) -> str:
    """Zet YASA event-type om naar interne code."""
    m = {
        "obstructive": "OA", "central": "CA", "mixed": "MA",
        "hypopnea": "H", "apnea": "OA", "rera": "RERA",
        "arousal": "AR",
        # Directe codes (al in intern formaat)
        "oa": "OA", "ca": "CA", "ma": "MA", "h": "H",
        "ar": "AR",
    }
    key = str(yasa_type).strip().lower()
    if key.startswith("hypopnea"):
        # hypopnea_central, hypopnea_obstructive, hypopnea_uncertain: tot 0.40.2 vielen ze op de
        # standaard en heetten ze in de editor obstructieve apneu.
        return "H"
    return m.get(key, "OA")


# ── Opslaan ───────────────────────────────────────────────────────────────────

def _save_events(job_id: str, upload_folder: str,
                events: list[dict], scorer: str = "manueel") -> dict:
    """
    Sla gecorrigeerde event-lijst op en herbereken AHI/OAHI/RDI.
    Retourneert bijgewerkte statistieken.
    """
    path = _events_path(job_id, upload_folder)

    # Bereken duur opname voor AHI-noemer
    tst_h = _get_tst_hours(job_id, upload_folder)

    stats = _calc_stats(events, tst_h)

    payload = {
        "job_id":       job_id,
        "events":       events,
        "stats":        stats,
        "scorer":       scorer,
        "n_manual":     sum(1 for e in events if e.get("source") == "manual"),
        "saved_at":     _now_iso(),
    }

    write_json_atomic(path, payload, indent=2)

    # Sync naar results.json
    _sync_to_results(job_id, upload_folder, stats, events)

    logger.info("Events opgeslagen voor %s: %d events, AHI=%.1f",
                job_id, len(events), stats.get("ahi_total", 0))
    return stats



def save_events(job_id: str, upload_folder: str, *args, **kwargs):
    """Sla de eventlijst op en werk results.json bij, onder het slot van de studie."""
    with job_lock(upload_folder, job_id):
        return _save_events(job_id, upload_folder, *args, **kwargs)


def _get_tst_hours(job_id: str, upload_folder: str) -> float:
    """De noemer van de index, in uren; 0.0 als er geen bekend is.

    Eerst de noemer waarmee de bibliotheek zelf rekende (`index_denominator_h`: slaaptijd zonder
    artefact bij een PSG, analysetijd bij een polygrafie), dan de TST, dan de opnameduur. Tot
    0.40.2 stond de TST voorop en viel een polygrafie op één uur terug.
    """
    try:
        with open(_results_path(job_id, upload_folder)) as f:
            data = json.load(f)
    except Exception:
        return 0.0
    return _denominator_hours(data) or 0.0


def _denominator_hours(data: dict) -> float | None:
    resp = (data.get("pneumo") or {}).get("respiratory") or {}
    bron = resp.get("summary_before_manual_edit") or resp.get("summary") or {}
    tst = ((data.get("sleep_statistics") or {}).get("stats") or {}).get("TST")
    duur = (data.get("meta") or {}).get("duration_min")
    kandidaten = [
        bron.get("index_denominator_h"),
        tst / 60.0 if isinstance(tst, (int, float)) else None,
        duur / 60.0 if isinstance(duur, (int, float)) else None,
    ]
    for k in kandidaten:
        try:
            if k and float(k) > 0:
                return float(k)
        except (TypeError, ValueError):
            continue
    return None


def _calc_stats(events: list[dict], tst_h: float) -> dict:
    """Herbereken AHI, OAHI, arousal index en RDI vanuit event-lijst."""
    if tst_h <= 0:
        tst_h = 1.0

    counts = {t: 0 for t in EVENT_TYPES}
    for ev in events:
        t = ev.get("type", "OA")
        if t in counts:
            counts[t] += 1

    n_ahi  = sum(counts[t] for t in AHI_TYPES)
    n_oahi = sum(counts[t] for t in OAHI_TYPES)
    n_ar   = counts["AR"]
    n_rera = counts["RERA"]

    ahi  = round(n_ahi  / tst_h, 2)
    oahi = round(n_oahi / tst_h, 2)
    ai   = round(n_ar   / tst_h, 2)
    rdi  = round((n_ahi + n_rera) / tst_h, 2)

    def sev(v):
        if v < 5:  return "Normaal"
        if v < 15: return "Mild OSA"
        if v < 30: return "Matig OSA"
        return "Ernstig OSA"

    return {
        "n_oa":         counts["OA"],
        "n_ca":         counts["CA"],
        "n_ma":         counts["MA"],
        "n_hypopnea":   counts["H"],
        "n_arousal":    counts["AR"],
        "n_rera":       counts["RERA"],
        "n_ah_total":   n_ahi,
        "ahi_total":    ahi,
        "oahi":         oahi,
        "arousal_index":ai,
        "rdi":          rdi,
        "severity":     sev(ahi),
        "oahi_severity":sev(oahi),
        "tst_h":        round(tst_h, 2),
        "manually_corrected": True,
    }


def _type_counts(events: list[dict]) -> dict:
    counts = {t: 0 for t in EVENT_TYPES}
    for ev in events:
        if ev.get("type") in counts:
            counts[ev["type"]] += 1
    return counts


#: Welk telveld van de bibliotheeksamenvatting bij welk editortype hoort.
_TELVELD = {"OA": "n_obstructive", "CA": "n_central", "MA": "n_mixed", "H": "n_hypopnea"}

_EDIT_CODE = "events_manually_edited"


def _sync_to_results(job_id: str, upload_folder: str, stats: dict,
                     events: list[dict] | None = None):
    """Verwerk de manuele correctie in results.json zonder de samenvatting te vervangen.

    De samenvatting van de bibliotheek blijft staan. Alleen wat de gebruiker toevoegde of
    weghaalde telt: het verschil per type tussen de gecorrigeerde lijst en de lijst uit de
    analyse, gedeeld door de noemer van de bibliotheek. Zo verandert een toegevoegde arousal
    de AHI niet, en verschuift een eventtype dat de editor anders noemt de telling niet.

    Tot 0.40.2 werd de hele samenvatting vervangen door `stats`: AHI = alle events gedeeld door
    de TST (bij polygrafie door één uur), en `ahi_rem`, de fenotypes en de noemer waren weg.
    """
    try:
        res_path = _results_path(job_id, upload_folder)
        with open(res_path) as f:
            data = json.load(f)
        resp = data.setdefault("pneumo", {}).setdefault("respiratory", {})
        origineel = resp.get("summary_before_manual_edit")
        if origineel is None:
            origineel = dict(resp.get("summary") or {})
            resp["summary_before_manual_edit"] = dict(origineel)

        nu = _type_counts(events if events is not None
                          else load_events(job_id, upload_folder))
        basis = _type_counts(_ai_events_from(data))
        delta = {t: nu[t] - basis[t] for t in EVENT_TYPES}
        d_ahi = sum(delta[t] for t in AHI_TYPES)
        d_oahi = sum(delta[t] for t in OAHI_TYPES)
        den = _denominator_hours(data)

        nieuw = dict(origineel)
        for t, veld in _TELVELD.items():
            if isinstance(origineel.get(veld), (int, float)):
                nieuw[veld] = origineel[veld] + delta[t]
        if isinstance(origineel.get("n_ah_total"), (int, float)):
            nieuw["n_ah_total"] = origineel["n_ah_total"] + d_ahi

        def _schuif(veld, d):
            oud = origineel.get(veld)
            if d and den and isinstance(oud, (int, float)):
                nieuw[veld] = round(max(oud + d / den, 0.0), 1)

        _schuif("ahi_total", d_ahi)
        _schuif("oahi", d_oahi)
        _schuif("rdi", d_ahi + delta["RERA"])
        _schuif("hypopnea_index", delta["H"])
        _schuif("obstructive_index", delta["OA"])
        _schuif("central_index", delta["CA"])
        _schuif("mixed_index", delta["MA"])
        resp["summary"] = nieuw
        resp["manually_corrected"] = True

        waarsch = [w for w in (data.get("analysis_warnings") or [])
                   if w.get("code") != _EDIT_CODE]
        if any(delta.values()):
            wat = ", ".join(f"{EVENT_TYPES[t]['label']} {delta[t]:+d}"
                            for t in EVENT_TYPES if delta[t])
            waarsch.append({
                "code": _EDIT_CODE, "severity": "info",
                "message": (
                    f"Events zijn manueel gecorrigeerd ({wat}). "
                    + ("De AHI, de OAHI en de RDI zijn daarop aangepast"
                       if den else
                       "De indexen zijn NIET aangepast: er is geen noemer bekend")
                    + "; de indexen per slaapstadium en houding, de arousal-index, de "
                    "fenotypes en de hypoxic burden dateren van vóór de correctie."),
            })
        data["analysis_warnings"] = waarsch

        write_json_atomic(res_path, data, indent=2)
        if den:
            # Wat de editor terugkrijgt moet hetzelfde getal zijn als wat het verslag toont.
            for veld in ("ahi_total", "oahi", "rdi"):
                if isinstance(nieuw.get(veld), (int, float)):
                    stats[veld] = nieuw[veld]
            stats["tst_h"] = round(den, 2)
    except Exception as e:
        logger.warning("Sync naar results.json mislukt: %s", e)


def _onder_slot(func):
    """Lezen, wijzigen en terugschrijven van de events als één geheel per studie.

    Zonder slot las een tweede klik (dubbelklik, twee tabbladen) dezelfde lijst en schreef de
    ene wijziging de andere weg; hetzelfde gold tegenover een worker die results.json schrijft.
    """
    import functools

    @functools.wraps(func)
    def wrapper(job_id, upload_folder, *args, **kwargs):
        with job_lock(upload_folder, job_id):
            return func(job_id, upload_folder, *args, **kwargs)
    return wrapper


@_onder_slot
def add_event(job_id: str, upload_folder: str,
              ev_type: str, t_start: float,
              duration: float, scorer: str = "manueel") -> dict:
    """Voeg één event toe en sla op."""
    if ev_type not in EVENT_TYPES:
        raise ValueError(f"Ongeldig event-type: {ev_type}")
    events = load_events(job_id, upload_folder)
    new_ev = {
        "id":          _make_id(),
        "type":        ev_type,
        "t_start":     round(t_start, 2),
        "t_end":       round(t_start + duration, 2),
        "duration":    round(duration, 2),
        "epoch":       int(t_start // 30),
        "source":      "manual",
        "scorer":      scorer,
        "modified_at": _now_iso(),
    }
    events.append(new_ev)
    events.sort(key=lambda e: e["t_start"])
    stats = _save_events(job_id, upload_folder, events, scorer)
    return {"event": new_ev, "stats": stats}


@_onder_slot
def remove_event(job_id: str, upload_folder: str,
                 event_id: str, scorer: str = "manueel") -> dict:
    """Verwijder event op ID en sla op."""
    events = load_events(job_id, upload_folder)
    before = len(events)
    events = [e for e in events if e.get("id") != event_id]
    if len(events) == before:
        raise KeyError(f"Event {event_id} niet gevonden")
    stats = _save_events(job_id, upload_folder, events, scorer)
    return {"removed": event_id, "stats": stats}


@_onder_slot
def toggle_event_at(job_id: str, upload_folder: str,
                    ev_type: str, t_click: float,
                    default_duration: float,
                    scorer: str = "manueel") -> dict:
    """
    Toggle: als er al een event van dit type binnen ±5s bestaat → verwijder het.
    Anders → voeg nieuw event toe op t_click.
    """
    events = load_events(job_id, upload_folder)
    TOLERANCE = 5.0  # seconden

    # Zoek bestaand event binnen tolerantie
    existing = None
    for ev in events:
        if ev.get("type") == ev_type:
            mid = (ev["t_start"] + ev["t_end"]) / 2
            if abs(mid - t_click) <= TOLERANCE:
                existing = ev
                break
            # Ook checken of klik binnen het event valt
            if ev["t_start"] - 1 <= t_click <= ev["t_end"] + 1:
                existing = ev
                break

    if existing:
        events = [e for e in events if e["id"] != existing["id"]]
        action = "removed"
        ev_ref = existing
    else:
        t_start_ev = max(0.0, round(t_click - default_duration / 2, 2))
        t_end_ev   = round(t_start_ev + default_duration, 2)
        ev_ref = {
            "id":          _make_id(),
            "type":        ev_type,
            "t_start":     t_start_ev,
            "t_end":       t_end_ev,
            "duration":    round(default_duration, 2),
            "epoch":       int(t_click // 30),
            "source":      "manual",
            "scorer":      scorer,
            "modified_at": _now_iso(),
        }
        events.append(ev_ref)
        events.sort(key=lambda e: e["t_start"])
        action = "added"

    stats = _save_events(job_id, upload_folder, events, scorer)
    return {"action": action, "event": ev_ref, "stats": stats}


# ── Export voor FHIR/EDF+ ────────────────────────────────────────────────────

def events_for_epoch(job_id: str, upload_folder: str,
                     epoch_idx: int) -> list[dict]:
    """Geeft alle events terug die overlappen met een specifieke epoch."""
    t0 = epoch_idx * 30.0
    t1 = t0 + 30.0
    return [
        e for e in load_events(job_id, upload_folder)
        if e["t_start"] < t1 and e["t_end"] > t0
    ]
