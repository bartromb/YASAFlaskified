"""
fhir_export.py — YASAFlaskified v0.8.37
===================================
Exporteert analyseresultaten als FHIR R4 DiagnosticReport (JSON).
Conform: https://www.hl7.org/fhir/diagnosticreport.html

Gebruik:
    from fhir_export import results_to_fhir
    fhir_json = results_to_fhir(results, job_id, site_config)
"""
from datetime import datetime, timezone

from version import __version__ as _APP_VERSION


def results_to_fhir(results: dict, job_id: str,
                    site_config: dict = None) -> dict:
    """
    Bouw een FHIR R4 DiagnosticReport van YASAFlaskified-resultaten.
    Geeft een Python-dict terug (serialiseer met json.dumps).
    """
    pat   = results.get("patient_info", {})
    stats = results.get("sleep_statistics", {}).get("stats", {})
    pneumo= results.get("pneumo", {})
    rsum  = pneumo.get("respiratory", {}).get("summary", {})
    meta  = results.get("meta", {})
    site  = site_config or {}
    # Een polygrafie heeft geen staging. Tot 0.40.2 ging ze naar buiten als "Polysomnography"
    # met een AHI en met slaapstadia van 0,0 % — waarden die er echt uitzien.
    is_pg = bool(results.get("is_polygraphy"))
    idx_kort = "REI" if is_pg else "AHI"

    now_iso = datetime.now(timezone.utc).isoformat()
    # De datum van het ONDERZOEK. Tot 0.40.6 stond hier de analysedatum: een heranalyse verzette
    # de onderzoeksdatum. Zonder opnamestart blijft het veld weg (het is niet verplicht).
    rec_date = _iso_date(meta.get("recording_start"))

    # ── Patiënt-resource (contained) ──────────────────────────
    patient = {
        "resourceType": "Patient",
        "id": f"pat-{job_id[:8]}",
        "identifier": [{
            "system": "urn:yasaflaskified:patient-id",
            "value":  str(pat.get("patient_id", "unknown"))
        }],
        "name": [{
            "family": pat.get("patient_name", "Unknown"),
            "given":  [pat.get("patient_firstname", "")] if pat.get("patient_firstname") else []
        }],
        "gender": {"M": "male", "V": "female"}.get(
            str(pat.get("sex", "")).upper(), "unknown"),
        "birthDate": _fmt_date(pat.get("dob")),
    }

    # ── Observaties ───────────────────────────────────────────
    obs = []

    def _obs(code, display, value, unit, system="http://loinc.org"):
        # Zonder code: alleen tekst. Beter geen codering dan de code van een andere grootheid.
        obs.append({
            "resourceType": "Observation",
            "id": f"obs-{(code or display).replace(' ','-').lower()}-{job_id[:6]}",
            "status": "final",
            "code": ({"coding": [{"system": system, "code": code, "display": display}]}
                     if code else {"text": display}),
            "subject": {"reference": f"#pat-{job_id[:8]}"},
        })
        if rec_date:
            obs[-1]["effectiveDateTime"] = rec_date
        getal = _to_float(value)
        if getal is not None:
            obs[-1]["valueQuantity"] = {"value": getal, "unit": unit,
                                        "system": "http://unitsofmeasure.org", "code": unit}
        else:
            # Geen getal is geen getal: tot 0.40.6 stond hier een `valueQuantity` met een
            # streepje als tekst, wat geen geldige FHIR is.
            obs[-1]["dataAbsentReason"] = {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                "code": "not-performed" if value in (None, "—", "") else "error"}]}

    if not is_pg:
        # Slaaparchitectuur (LOINC codes conform AASM/HL7)
        _obs("93832-4", "Total sleep time",          stats.get("TST"),   "min")
        _obs("93830-8", "Sleep efficiency",           stats.get("SE"),    "%")
        _obs("93828-2", "Sleep onset latency",        stats.get("SOL"),   "min")
        _obs("93829-0", "Wake after sleep onset",     stats.get("WASO"),  "min")
        # v0.8.37: convert stage durations (minutes) to % of TST
        _tst = _to_float(stats.get("TST"))

        def _pct(stadium):
            minuten = _to_float(stats.get(stadium))
            return round(minuten / _tst * 100, 1) if (_tst and minuten is not None) else None
        _obs("93833-2", "N1 sleep %",   _pct("N1"),  "%")
        _obs("93834-0", "N2 sleep %",   _pct("N2"),  "%")
        _obs("93835-7", "N3 sleep %",   _pct("N3"),  "%")
        _obs("93836-5", "REM sleep %",  _pct("REM"), "%")

    # Respiratoir
    ahi = rsum.get("ahi_total")
    if is_pg:
        _obs(None, "Respiratory Event Index (REI)", ahi, "/h")
        _obs(None, "Obstructive Respiratory Event Index", rsum.get("oahi"), "/h")
    else:
        _obs("69990-0", "Apnea-Hypopnea Index (AHI)", ahi,               "/h")
        _obs("70954-2", "Obstructive AHI (OAHI)",      rsum.get("oahi"),  "/h")
    _obs("59408-5", "Oxygen saturation mean",       pneumo.get("spo2",{}).get("summary",{}).get("mean_spo2"), "%")
    _obs("59417-6", "Oxygen saturation nadir",      pneumo.get("spo2",{}).get("summary",{}).get("min_spo2"),  "%")

    # PLM
    plm_sum = pneumo.get("plm", {}).get("summary", {})
    if plm_sum:
        _obs("80487-3", "PLM index", plm_sum.get("plm_index"), "/h")

    # ── Conclusie ──────────────────────────────────────────────
    # Dezelfde beschrijvende zin als op het PDF-verslag, uit dezelfde functie. Tot 0.40.6
    # stelde deze export een eigen conclusie op, met behandeladvies (CPAP, CGT-i,
    # cardiologie) op eigen drempels: een nacht die het verslag "geen significante slaapapneu"
    # noemde, ging naar buiten met een verwijzing naar de cardioloog. Het verslag zelf noemt
    # zich "beschrijvend, geen medisch advies"; de export doet nu hetzelfde.
    from generate_pdf_report import _is_central_dominant, descriptive_conclusion
    from result_shape import split_state
    from study_type import is_titration as _is_titr
    is_titr = _is_titr(results.get("study_type"))
    auto = descriptive_conclusion(results, "en")

    conclusion = (
        f"Automated {'polygraphy' if is_pg else 'PSG'} analysis "
        f"(YASAFlaskified v{_APP_VERSION}, AASM), descriptive, no medical advice. {auto} "
    )
    # Het interval blijft (beslissing 06-08-2026): min/max van drie profielen veronderstelt geen
    # volgorde en is dus een eerlijke spreidingsmaat.
    _interval = (pneumo.get("ahi_interval") or {}).get("interval") or [None, None]
    if _interval[0] is not None and _interval[1] is not None:
        conclusion += f"{idx_kort} interval [{_interval[0]:.1f} – {_interval[1]:.1f}] /h. "
    if not is_pg:
        conclusion += (
            f"TST = {_fmt_val(stats.get('TST'))} min, "
            f"SE = {_fmt_val(stats.get('SE'))} %. "
        )
    conclusion = " ".join(conclusion.split())
    besluit = str(pat.get("diagnosis") or "").strip()
    if besluit:
        conclusion += f" Physician's conclusion: {besluit}"

    # Een code alleen waar het verslag zelf "OSAS" zegt: een diagnostische PSG met een
    # berekenbare AHI van minstens 5, niet centraal-dominant, geen split-night. Een normale of
    # ontbrekende AHI krijgt geen code (tot 0.40.6: "No diagnosis"), en een centrale nacht, een
    # REI of een residuele AHI onder CPAP geen obstructieve.
    snomed = None
    if not (is_pg or is_titr or _is_central_dominant(rsum) or split_state(pneumo) is not None
            or (pneumo.get("respiratory") or {}).get("success") is False):
        snomed = _osa_snomed(ahi)

    # ── DiagnosticReport ──────────────────────────────────────
    report = {
        "resourceType": "Bundle",
        "id": f"bundle-{job_id[:8]}",
        "type": "collection",
        "timestamp": now_iso,
        "entry": [
            {"resource": patient},
            {
                "resource": {
                    "resourceType": "DiagnosticReport",
                    "id": f"dr-{job_id[:8]}",
                    "contained": [patient] + obs,
                    "status": "final",
                    "category": [{
                        "coding": [{
                            "system": "http://terminology.hl7.org/CodeSystem/v2-0074",
                            "code": "SLP",
                            "display": "Sleep Studies"
                        }]
                    }],
                    "code": ({"text": "Polygraphy (cardiorespiratory sleep study, no EEG)"}
                             if is_pg else {
                        "coding": [{
                            "system": "http://loinc.org",
                            "code":   "59282-4",
                            "display":"Polysomnography"
                        }]
                    }),
                    "subject": {"reference": f"#pat-{job_id[:8]}"},
                    "issued": now_iso,
                    "performer": [{
                        "display": site.get("name", "SleepAI") +
                                   (f"  ·  {site['email']}" if site.get("email") else "")
                    }],
                    "result": [
                        {"reference": f"#{o['id']}"} for o in obs
                    ],
                    "conclusion": conclusion,
                    "extension": [{
                        "url": "https://sleepai.be/fhir/StructureDefinition/yasaflaskified-job-id",
                        "valueString": job_id
                    }]
                }
            },
        ] + [{"resource": o} for o in obs]
    }

    rapport = report["entry"][1]["resource"]
    if rec_date:
        rapport["effectiveDateTime"] = rec_date
    if snomed:
        rapport["conclusionCode"] = [{"coding": [snomed]}]
    return report


# ── Helpers ────────────────────────────────────────────────────

def _to_float(v):
    try:    return round(float(v), 2)
    except: return None


def _fmt_val(v):
    try:    return f"{float(v):.1f}"
    except: return "—"


def _fmt_date(dob):
    """Zet dd-mm-yyyy of yyyy-mm-dd om naar FHIR-datumformaat yyyy-mm-dd."""
    if not dob: return None
    try:
        parts = str(dob).replace("/", "-").split("-")
        if len(parts) == 3:
            if len(parts[0]) == 4:          # yyyy-mm-dd
                return f"{parts[0]}-{parts[1]:>02}-{parts[2]:>02}"
            else:                           # dd-mm-yyyy
                return f"{parts[2]}-{parts[1]:>02}-{parts[0]:>02}"
    except Exception:
        pass
    return None


def _iso_date(waarde):
    """'yyyy-mm-dd' uit een ISO-tijdstip, of None."""
    import re
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(waarde or ""))
    return m.group(1) if m else None


def _osa_snomed(ahi):
    """SNOMED-CT-code voor de ernst van obstructieve slaapapneu, of None onder 5/u of zonder getal."""
    try:
        v = float(ahi)
    except (TypeError, ValueError):
        return None
    if v != v or v < 5:
        return None
    code, display = (("230493001", "Mild obstructive sleep apnea") if v < 15 else
                     ("230492006", "Moderate obstructive sleep apnea") if v < 30 else
                     ("230491004", "Severe obstructive sleep apnea"))
    return {"system": "http://snomed.info/sct", "code": code, "display": display}
