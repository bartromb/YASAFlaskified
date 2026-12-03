"""
tasks.py — RQ worker voor YASAFlaskified v0.8.37
Integreert: YASA slaapanalyse + pneumologische scoring + PSG-rapport

Fixes t.o.v. v8.0:
  - STAGING gebruikt aparte raw met enkel EEG+EOG+EMG (3 kanalen max)
    YASA SleepStaging gebruikt intern enkel 1 EEG kanaal — extra kanalen
    in de raw vertragen de feature-berekening enorm (minuten ipv seconden)
  - ANALYSE gebruikt raw met alle extra EEG kanalen (spindles/bandpower)
  - PNEUMO gebruikt aparte raw met enkel respiratoire kanalen
  - Alle EDF-loads via exclude-parameter (geen resampling van onnodige kanalen)
  - prefetched_hypno parameter in run_full_analysis() om dubbele staging te vermijden
"""

import matplotlib

matplotlib.use("Agg")

import json
import logging
import os
import traceback
from collections import Counter
from datetime import datetime

import mne
import numpy as np
import pandas as pd

# from generate_psg_report import generate_psg_report  # PSG = PDF (portrait)
from generate_edfplus import generate_edfplus
from generate_excel_report import generate_excel_report
from generate_pdf_report import generate_pdf_report
from pneumo_analysis import detect_channels as pneumo_detect_channels
from pneumo_analysis import run_pneumo_analysis
from result_shape import normalize_results, report_language
from yasa_analysis import run_full_analysis, run_sleep_staging

logger = logging.getLogger("yasaflaskified.worker")
logging.basicConfig(
    force=True,
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

UPLOAD_FOLDER = os.environ.get(
    "YASAFLASKIFIED_UPLOAD_FOLDER",
    os.environ.get("UPLOAD_FOLDER", "/data/slaapkliniek/uploads")
)

# ── Redis voortgang ──────────────────────────────────────────
import redis as _redis
from signal_io import (
    apply_dc_highpass,
    read_raw_signal,
    source_candidates,
)

_progress_redis = None

def _get_progress_redis():
    global _progress_redis
    if _progress_redis is None:
        host = os.environ.get("YASAFLASKIFIED_REDIS_HOST", "redis")
        port = int(os.environ.get("YASAFLASKIFIED_REDIS_PORT", 6379))
        _progress_redis = _redis.Redis(host=host, port=port)
    return _progress_redis

def _set_progress(job_id: str, step: int, total: int, label: str):
    """Schrijf voortgang naar Redis zodat de frontend het kan tonen."""
    try:
        r = _get_progress_redis()
        r.hset(f"job:{job_id}:progress", mapping={
            "step": step, "total": total, "label": label
        })
        r.expire(f"job:{job_id}:progress", 3600)
    except Exception:
        pass  # niet-kritiek


# ─────────────────────────────────────────────
# EDF LADEN
# ─────────────────────────────────────────────

#: Wat de DC-hoogdoorlaat per laadstap deed. Module-globaal omdat `_load_edf`
#: op drie plekken wordt aangeroepen (staging, analyse, pneumo) en het rapport
#: één verslag hoort te tonen, niet drie losse. Wordt per taak gewist.
_dc_rapport: dict = {}


def _dc_samenvatting() -> dict:
    """Eén verslag over alle laadstappen heen: welke kanalen, welke offsets."""
    kanalen: dict = {}
    cutoff = None
    for verslag in _dc_rapport.values():
        if verslag.get("applied"):
            kanalen.update(verslag.get("channels") or {})
            cutoff = verslag.get("cutoff_hz")
    if not kanalen:
        return {"applied": False, "channels": {}}
    return {"applied": True, "cutoff_hz": cutoff, "channels": kanalen,
            "n_channels": len(kanalen),
            "max_offset_uv": max(abs(v) for v in kanalen.values())}


def _load_edf(edf_path: str, needed_channels: list,
              label: str = "EDF") -> mne.io.BaseRaw:
    """
    Laad EDF met enkel de benodigde kanalen via exclude-parameter.
    MNE leest uitgesloten kanalen nooit in en hersampled ze niet.
    """
    logger.info("[%s] laden: %s", label, needed_channels)
    try:
        raw_hdr   = read_raw_signal(edf_path, preload=False, verbose=False)
        all_ch    = raw_hdr.ch_names
        available = set(all_ch)
        to_keep   = list(dict.fromkeys(
            ch for ch in needed_channels if ch and ch in available
        ))
        if not to_keep:
            raise ValueError(f"Geen kanalen gevonden van: {needed_channels[:5]}")
        to_exclude = [ch for ch in all_ch if ch not in set(to_keep)]
        logger.info("[%s] %d kanalen laden, %d uitsluiten",
                    label, len(to_keep), len(to_exclude))
        raw = read_raw_signal(
            edf_path, exclude=to_exclude, preload=True, verbose=False)
        logger.info("[%s] geladen: sfreq=%.0f Hz", label, raw.info["sfreq"])
        _dc_rapport[label] = apply_dc_highpass(raw)
        return raw
    except Exception as e:
        logger.warning("[%s] mislukt (%s) — fallback: alles laden", label, e)
        raw = read_raw_signal(edf_path, preload=True, verbose=False)
        _dc_rapport[label] = apply_dc_highpass(raw)
        return raw


def _pneumo_load_plan(pneumo_ch_list: list, eeg_ch: str | None,
                      emg_ch: str | None,
                      eeg_all: list | None = None,
                      eog_ch: str | None = None) -> list:
    """Welke kanalen de pneumo-raw moet dragen.

    Het EOG (26-10): psgscoring 0.37.0 zet het U-Net als standaard-
    arousaldetector en dat heeft EEG + EOG + kin-EMG nodig; zonder EOG in de
    raw valt het terug op de LGBM-keten (met reden in de provenance, maar
    stil voor wie het verslag niet leest). Het geconfigureerde `eog_ch` gaat
    daarom mee -- dezelfde fout als de kin-EMG hieronder, één kanaal verder
    (klinische controle 26-10: terugval op 20/20 eigen nachten).

    De kin-EMG stond hier NIET bij. Gevolg: `raw_pneumo` bevatte het kanaal per
    constructie niet, `channel_map_from_user` in psgscoring negeert stil elke
    naam die niet in `raw.ch_names` zit, en de LGBM-arousalclassifier draaide
    in productie structureel op een EMG-feature van constant nul -- terwijl de
    kalibratie die zijn werkpunt koos het EDF volledig inlas en het kanaal dus
    wel had.

    Alleen het EEG en de kin-EMG komen erbij; de rest van de montage blijft
    buiten de pneumo-raw. Dat is de reden dat die raw bestaat: een ongefilterde
    preload brengt elk kanaal naar de hoogste samplefrequentie en kost op een
    MESA-opname 5,1 GiB tegen een halve seconde voor de kanalen die tellen.
    """
    extra = []
    if eeg_all:
        # De arousalstap kiest zijn afleidingen uit wat er IN de raw zit.
        # `detect_channels` levert één kanaal per rol, dus op een klinische
        # montage kwamen daar C3 en C4 in -- twee kanalen uit DEZELFDE regio --
        # terwijl het EDF ook O1/O2 en F3/F4 droeg. Frontaal en occipitaal
        # bereikten de detector dus nooit.
        #
        # Gemeten op PSG-IPA (n=5, 12 scoorders): de union van drie regio's
        # geeft arousal-F1 0,514 tegen 0,439-0,442 voor de beste enkele, en
        # geen regio wint overal -- op SN4 is occipitaal de sterkste waar hij
        # gemiddeld de zwakste is. AASM V.A Note 1 schrijft alle drie voor.
        #
        # WELKE kanalen dat zijn beslist psgscoring, niet deze functie: laat
        # de app raden wat de picker straks kiest en het loopt mis zodra die
        # verandert. Dat is precies wat er met de SpO2-afleiding gebeurde.
        try:
            from psgscoring.pipeline import arousal_derivation_channels
            extra = arousal_derivation_channels(
                eeg_all, {"eeg": eeg_ch} if eeg_ch else None)
        except Exception as e:  # noqa: BLE001
            logger.warning("[task] arousal-afleidingen niet bepaald (%s); "
                           "alleen het stagings-EEG gaat mee", e)
    return list(dict.fromkeys(
        c for c in list(pneumo_ch_list) + [eeg_ch, emg_ch, eog_ch] + list(extra)
        if c))


def _position_code_map(cfg: dict | None) -> dict | None:
    """Codetabel van het houdingskanaal: per job (`position_code_map` in de
    jobconfig) of voor de hele installatie (env YASAFLASKIFIED_POSITION_CODE_MAP
    als JSON, bv. '{"1": "Upright", "2": "Supine", "3": "Left", "4": "Right",
    "6": "Prone"}'). None = psgscoring raadt de rangorde en zegt dat erbij
    (18-10-2026: op alle Somnomedics-nachten stond de methode op
    `percentile`; zonder tabel blijft het een gok, mét tabel wordt het `coded`)."""
    bron = (cfg or {}).get("position_code_map") or os.environ.get("YASAFLASKIFIED_POSITION_CODE_MAP")
    if not bron:
        return None
    try:
        d = json.loads(bron) if isinstance(bron, str) else dict(bron)
        return {int(k): str(v) for k, v in d.items()} or None
    except Exception as e:                                        # noqa: BLE001
        logger.warning("[task] position_code_map onleesbaar, genegeerd: %s", e)
        return None


def _pneumo_channel_map(pneumo_channels: dict | None, emg_ch: str | None,
                        raw, eog_ch: str | None = None) -> dict:
    """De respiratoire map plus de kin-EMG en het EOG, mits die er werkelijk in zitten.

    De sleutel "emg" ontbrak volledig: YASAFlaskified gaf de respiratoire map
    door en psgscoring's `ch.get("emg")` was dus altijd None vanuit de
    gebruikersconfig.

    Een naam meegeven die niet in de raw zit zou erger zijn dan hem weglaten:
    psgscoring valt dan terug op zijn eigen patroonzoektocht en de provenance
    zou een ander kanaal noemen dan de map.
    """
    m = dict(pneumo_channels or {})
    if emg_ch and emg_ch in getattr(raw, "ch_names", []):
        m["emg"] = emg_ch
    elif emg_ch:
        logger.warning(
            "[task] kin-EMG %r zit niet in de pneumo-raw; niet in de "
            "channel_map gezet (psgscoring zoekt zelf verder)", emg_ch)
    if eog_ch and eog_ch in getattr(raw, "ch_names", []):
        m["eog"] = eog_ch
    elif eog_ch:
        logger.warning(
            "[task] EOG %r zit niet in de pneumo-raw; niet in de channel_map "
            "gezet (psgscoring zoekt zelf verder; zonder EOG valt het U-Net "
            "terug op de LGBM-keten)", eog_ch)
    return m


_NEURO_ROLLEN = ("eeg", "eog", "emg")


def _without_neuro_channels(pneumo_channels: dict | None, ch_list: list,
                            header_names: list | None) -> tuple[dict, list, list]:
    """Kanaalmap en laadlijst zonder EEG, EOG en kin-EMG; plus de namen die wegvielen.

    Een kanaal dat óók een respiratoire rol of een beenrol draagt blijft: de rol "emg" zoekt op
    de substring "emg" en kan een been-EMG aanwijzen.
    """
    eigen = {k: v for k, v in (pneumo_channels or {}).items() if v}
    try:
        auto = pneumo_detect_channels(list(header_names or ch_list))
    except Exception:  # noqa: BLE001
        auto = {}
    samen = {**auto, **eigen}
    houden = {v for k, v in samen.items() if k not in _NEURO_ROLLEN}
    weg = [v for k, v in samen.items() if k in _NEURO_ROLLEN and v not in houden]
    return ({k: v for k, v in (pneumo_channels or {}).items() if k not in _NEURO_ROLLEN},
            [c for c in ch_list if c not in weg],
            [c for c in dict.fromkeys(weg) if c in ch_list])


def _detect_pneumo_channels(edf_path: str, pneumo_channels: dict) -> list:
    """Detecteer respiratoire kanalen via header (geen data)."""
    try:
        raw_hdr  = read_raw_signal(edf_path, preload=False, verbose=False)
        auto     = pneumo_detect_channels(raw_hdr.ch_names)
        merged   = {**auto, **{k: v for k, v in pneumo_channels.items() if v}}
        detected = list(dict.fromkeys(
            ch for ch in merged.values() if ch and ch in raw_hdr.ch_names
        ))
        logger.info("Pneumo kanalen: %s", detected)
        return detected
    except Exception as e:
        logger.warning("Pneumo detectie mislukt: %s", e)
        return []


# ─────────────────────────────────────────────
# HOOFD ANALYSETAAK
# ─────────────────────────────────────────────

def run_analysis_job(job_id: str, correction: dict | None = None) -> dict:
    """
    Volledige slaap + pneumo analyse pipeline.

    `correction` (alleen via `regenerate_with_corrections`): een manueel gecorrigeerd hypnogram
    (`{"hypnogram": [...], "n_changes": n, "scorer": naam}`). De automatische staging wordt dan
    overgeslagen en ALLES wat van het hypnogram afhangt draait opnieuw op het gecorrigeerde:
    slaapstatistieken, spindels en trage golven per stadium, AHI, ODI, arousal- en PLM-index,
    hypoxic burden. Tot 0.40.3 werden alleen de slaapstatistieken herrekend en stond de nieuwe
    slaaptijd naast indexen die door de oude gedeeld waren.

    3-staps EDF-laadstrategie:
      raw_staging : EEG + EOG + EMG (3 kanalen) → YASA staging (snel!)
      raw_analyse : alle extra EEG kanalen       → spindles, SW, bandpower
      raw_pneumo  : respiratoire kanalen          → AHI, SpO2, PLM, snurk
    """
    # Per taak wissen: de worker draait meerdere jobs achter elkaar in
    # hetzelfde proces, en een verslag van de vorige opname zou hier
    # als provenance van deze belanden.
    _dc_rapport.clear()

    started = datetime.utcnow()
    logger.info("▶ Job gestart: %s | UPLOAD_FOLDER: %s", job_id, UPLOAD_FOLDER)
    _set_progress(job_id, 1, 10, "Config laden...")

    # ── Config laden ──────────────────────────────────────────
    config_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_config.json")
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config niet gevonden: {config_path}")

    with open(config_path) as f:
        cfg = json.load(f)

    edf_path        = cfg["edf_path"]
    eeg_ch          = cfg["eeg_ch"]
    eog_ch          = cfg.get("eog_ch")
    emg_ch          = cfg.get("emg_ch")
    extra_eeg       = cfg.get("extra_eeg_ch") or [eeg_ch]
    recording_start = cfg.get("recording_start")
    pneumo_channels = cfg.get("pneumo_channels", {})
    patient_info    = cfg.get("patient_info", {})

    logger.info("EEG=%s EOG=%s EMG=%s extra_eeg=%s",
                eeg_ch, eog_ch, emg_ch, extra_eeg)

    if not os.path.exists(edf_path):
        raise FileNotFoundError(f"EDF niet gevonden: {edf_path}")

    _vorig: dict = {}
    _hypno_manueel = None
    if correction is not None:
        _hypno_manueel = list(correction.get("hypnogram") or [])
        if not _hypno_manueel:
            raise ValueError("correctie zonder hypnogram")
        _vorig_pad = os.path.join(UPLOAD_FOLDER, f"{job_id}_results.json")
        if os.path.exists(_vorig_pad):
            with open(_vorig_pad) as f:
                _vorig = json.load(f)
        _oud = (_vorig.get("staging") or {}).get("hypnogram") or []
        if _oud and len(_oud) != len(_hypno_manueel):
            # Een hypnogram van een andere lengte hoort bij een andere opname of een andere
            # epochindeling; erop rekenen zou elke index verschuiven zonder dat iemand het ziet.
            raise ValueError(
                f"gecorrigeerd hypnogram telt {len(_hypno_manueel)} epochs, de analyse {len(_oud)}")

    # ── Polygrafie: geen EEG, dus geen staging-EDF en geen YASA ───────────
    # Deze tak staat bewust VÓÓR het laden. Een polygrafie heeft geen
    # EEG-kanaal, dus is er niets om een staging-raw uit op te bouwen en niets
    # om YASA op te draaien. Stond hij erna, dan draaide de staging alsnog op
    # welk kanaal er ook meekwam — precies de keten die "REI 81000,0/u —
    # Ernstig SAS — therapie CPAP" opleverde bij 81 hypopnees.
    #
    # Alle epochs als "N2" tellen betekent: de noemer IS de registratietijd.
    # Dat is wat het rapport al beweerde te tonen ("events per uur
    # registratietijd (TIB) i.p.v. TST") maar nergens berekende.
    from study_type import is_polygraphy as _is_pg
    # De DATA beslist, niet alleen de keuzelijst. Zonder EEG-kanaal is dit een
    # polygrafie, welk studietype er ook is aangevinkt — en omgekeerd hoeft
    # niemand te onthouden het veld goed te zetten. Dat vergeten was precies
    # wat er gebeurde: het studietype stond op PSG, de neusdruk stond als EEG
    # voorgeselecteerd, en er kwam een hypnogram uit een flowsignaal.
    _pg_by_type = _is_pg(cfg.get("study_type"))
    _pg_by_data = not eeg_ch
    is_polygraphy = _pg_by_type or _pg_by_data
    if is_polygraphy and not _pg_by_type:
        logger.info("[task] Geen EEG-kanaal opgegeven — als polygrafie "
                    "behandeld ondanks studietype %r", cfg.get("study_type"))

    _rec_s = None
    _staging_warning = None
    if is_polygraphy:
        _set_progress(job_id, 3, 10, "Polygrafie — geen slaapstaging...")
        # De opnameduur komt uit de EDF-header; daar is geen kanaal voor nodig.
        _hdr = read_raw_signal(edf_path, preload=False, verbose="ERROR")
        # n_times/sfreq is de duur; times[-1] is één sample korter en liet op een opname van
        # een geheel aantal epochs het laatste epoch vallen.
        _rec_s = _hdr.n_times / _hdr.info["sfreq"]
        n_epochs = int(_rec_s // 30)
        del _hdr
        raw_staging = None
        hypno = ["N2"] * n_epochs
        staging_ok = False
        staging_result = {
            "success":   False,
            "skipped":   True,
            "hypnogram": hypno,
            "n_epochs":  n_epochs,
            "reason":    ("polygrafie — geen EEG, dus geen slaapstaging; "
                          "indices per uur registratietijd (REI)"),
        }
        logger.info("[task] Polygrafie: staging overgeslagen, %d epochs "
                    "registratietijd als noemer", n_epochs)
        if _hypno_manueel is not None:
            hypno = _manual_staging(staging_result, _vorig, _hypno_manueel, correction)
    elif _hypno_manueel is not None:
        # ── Manueel gecorrigeerd hypnogram: geen automatische staging ─────
        _set_progress(job_id, 2, 10, "EDF laden...")
        staging_needed = list(dict.fromkeys(
            ch for ch in [eeg_ch, eog_ch, emg_ch] if ch
        ))
        raw_staging = _load_edf(edf_path, staging_needed, label="STAGING")
        staging_result = dict(_vorig.get("staging") or {"success": True})
        hypno = _manual_staging(staging_result, _vorig, _hypno_manueel, correction)
        staging_ok = True
        logger.info("[task] Manueel hypnogram van %s (%s epochs gewijzigd): %s",
                    staging_result["manual_scorer"], staging_result["n_corrections"],
                    dict(Counter(hypno)))
    else:
        # ── Stap 1: Staging-raw laden (ENKEL primaire kanalen) ────
        _set_progress(job_id, 2, 10, "EDF laden voor staging...")
        staging_needed = list(dict.fromkeys(
            ch for ch in [eeg_ch, eog_ch, emg_ch] if ch
        ))
        logger.info("STAGING EDF laden (%d kanalen)...", len(staging_needed))
        raw_staging = _load_edf(edf_path, staging_needed, label="STAGING")

        # ── Stap 2: Staging uitvoeren (snel: 3 kanalen) ───────────
        _set_progress(job_id, 3, 10, "Slaapstaging (AI-model)...")
        logger.info("YASA staging starten...")
        staging_result = run_sleep_staging(raw_staging, eeg_ch, eog_ch, emg_ch)
        hypno          = staging_result.get("hypnogram", [])
        staging_ok     = bool(hypno) and any(s != "W" for s in hypno)
        _staging_warning = _staging_fallback_warning(staging_result, hypno)

        if staging_ok:
            logger.info("Staging OK: %d epochs — %s",
                        len(hypno), dict(Counter(hypno)))
        else:
            logger.warning("Staging mislukt: %s — fallback N2",
                           staging_result.get("error"))
            n_epochs = int(raw_staging.times[-1] / 30)
            hypno    = ["N2"] * n_epochs
            staging_result["hypnogram"] = hypno
            staging_result["fallback"]  = True

    # ── Stap 3: Analyse-raw laden (alle EEG kanalen) ──────────
    _set_progress(job_id, 4, 10, "EEG-kanalen laden voor analyse...")
    analyse_needed = list(dict.fromkeys(
        ch for ch in [eeg_ch, eog_ch, emg_ch] + extra_eeg if ch
    ))
    if is_polygraphy or not analyse_needed:
        # Geen EEG/EOG/EMG om te analyseren. Spindles, trage golven, REM en
        # bandpower hebben geen invoer, en een leeg artefactmasker is hier het
        # juiste antwoord: een EEG-artefactoordeel over een niet-EEG-kanaal
        # veegde eerder de hele noemer weg. De respiratoire analyse hieronder
        # draait op haar eigen kanalen en heeft hier niets van nodig.
        logger.info("[task] Polygrafie: EEG-analyse overgeslagen")
        raw_analyse  = None
        _channel_warnings: list[dict] = []
        yasa_results = {
            "staging":          staging_result,
            "sleep_statistics": {"success": False,
                                 "error": "polygrafie — geen EEG, geen staging",
                                 "stats": {}},
            "artifacts":        {"success": False, "artifact_epochs": []},
            "hypnogram_timeline": {"timeline": []},
            # Zonder `meta` toonde het verslag geen opnamedatum, geen duur en geen
            # analysedatum, en stond het overzicht op een vaste as van acht uur.
            "meta": {
                "eeg_channel": None, "eog_channel": None, "emg_channel": None,
                "all_eeg_channels": [],
                "duration_min": round((_rec_s or len(hypno) * 30) / 60, 1),
                "recording_start": recording_start,
                "analysis_timestamp": datetime.utcnow().isoformat(),
            },
        }
        yasa_results["is_polygraphy"] = True
        normalize_results(yasa_results)
    else:
        if set(analyse_needed) == set(staging_needed):
            logger.info("Analyse-raw = staging-raw")
            raw_analyse = raw_staging
        else:
            logger.info("ANALYSE EDF laden (%d kanalen)...", len(analyse_needed))
            raw_analyse = _load_edf(edf_path, analyse_needed, label="ANALYSE")

        _channel_warnings = _validate_channels(
            raw_analyse, eeg_ch, eog_ch, emg_ch, extra_eeg)

        # ── Stap 4: Volledige YASA analyse (met prefetched hypno) ─
        _set_progress(job_id, 5, 10, "Spindles, slow waves, bandpower...")
        logger.info("YASA volledige analyse starten...")
        yasa_results = run_full_analysis(
            raw              = raw_analyse,
            eeg_ch           = eeg_ch,
            eog_ch           = eog_ch,
            emg_ch           = emg_ch,
            all_eeg_channels = extra_eeg,
            recording_start  = recording_start,
            prefetched_hypno = hypno,
        )
        # Gebruik het reeds berekende staging-resultaat
        yasa_results["staging"] = staging_result

    # ── Stap 5: Pneumo-kanalen detecteren en laden ────────────
    _set_progress(job_id, 6, 10, "Pneumo-kanalen laden...")
    logger.info("Pneumo-kanalen detecteren...")
    pneumo_ch_list = _detect_pneumo_channels(edf_path, pneumo_channels)

    # De volledige headerlijst van het EDF — niet alleen voor het laadplan:
    # het rapport toonde tot 0.38.1 de pneumo-subset onder het kopje
    # "kanalen in EDF-bestand" en toetste er provenance-afwezigheidsclaims
    # tegen. Op rapport 91a67fa3 "ontbraken" daardoor F3, O1 en het EOG die
    # gewoon in het bestand zaten. Alleen namen uit de header, geen data.
    try:
        _hdr_names = list(read_raw_signal(
            edf_path, preload=False, verbose=False).ch_names)
    except Exception:                           # noqa: BLE001
        _hdr_names = None

    if is_polygraphy:
        # Een polygrafie op een bestand dat toch een EEG draagt (een PSG die als polygrafie
        # geanalyseerd wordt): tot 0.40.3 ging dat EEG mee in de pneumo-raw, scoorde psgscoring
        # er arousals op en telden hypopneeën met arousal mee in een REI die per uur
        # registratietijd gedeeld wordt. Een polygrafie kent geen EEG-arousals.
        pneumo_channels, pneumo_ch_list, _eeg_weg = _without_neuro_channels(
            pneumo_channels, pneumo_ch_list, _hdr_names)
        if eeg_ch or eog_ch or emg_ch or _eeg_weg:
            logger.info("[task] Polygrafie: EEG/EOG/kin-EMG blijven buiten de respiratoire "
                        "analyse (%s)", ", ".join(_eeg_weg) or "geen in de kanaallijst")
        eeg_ch_pneumo = eog_ch_pneumo = emg_ch_pneumo = None
    else:
        eeg_ch_pneumo, eog_ch_pneumo, emg_ch_pneumo = eeg_ch, eog_ch, emg_ch

    if pneumo_ch_list:
        pneumo_needed = _pneumo_load_plan(
            pneumo_ch_list, eeg_ch_pneumo, emg_ch_pneumo,
            eeg_all=None if is_polygraphy else _hdr_names, eog_ch=eog_ch_pneumo)
        logger.info("PNEUMO EDF laden (%d kanalen, kin-EMG=%s, EOG=%s)...",
                    len(pneumo_needed), emg_ch or "geen", eog_ch or "geen")
        try:
            raw_pneumo = _load_edf(edf_path, pneumo_needed, label="PNEUMO")
            _pneumo_bron = "PNEUMO"
        except Exception as e:
            # Tot v0.34.0 was dit foutpad het ENIGE pad waarop de arousalstap
            # een kin-EMG zag: raw_staging draagt hem wel. De classifier kreeg
            # zijn features dus alleen na een mislukte load. Nu is het verschil
            # weg; de logregel blijft, zodat achteraf leesbaar is welke raw
            # gescoord heeft.
            logger.warning("Pneumo EDF mislukt (%s) — gebruik staging-raw", e)
            raw_pneumo = raw_staging
            _pneumo_bron = "STAGING (terugval)"
    else:
        logger.info("Geen pneumo-kanalen — gebruik staging-raw")
        raw_pneumo = raw_staging
        _pneumo_bron = "STAGING (geen pneumo-kanalen)"

    # v0.39.0 — polygrafie: analysevenster op signaalgeldigheid in plaats van "N2" × epochs.
    # De hPG-simulatie (psgscoring docs/hpg_simulatie_20261026.md) mat dat de oude route 56 %
    # van haar events in waak scoort, twee derde ná het laatste slaapepoch, meestal op een losse
    # sensor. psgscoring 0.37.0 bouwt het venster; op een oudere pin of met
    # YASAFLASKIFIED_POLYGRAPHY_WINDOW=off komt de oude route terug mét reden in de provenance.
    if is_polygraphy and raw_pneumo is not None and _hypno_manueel is not None:
        # Het venster is door de gebruiker gezet; het automatische zou zijn correctie overschrijven.
        _n_w = sum(1 for st in hypno if st == "W")
        _aw = {
            **(_vorig.get("analysis_window") or {}),
            "method": "manual_hypnogram",
            "manually_corrected": True,
            "analysed_min": round((len(hypno) - _n_w) * 0.5, 1),
            "excluded_min": {"total": round(_n_w * 0.5, 1)},
        }
        staging_result["analysis_window"] = _aw
        yasa_results["analysis_window"] = _aw
    elif is_polygraphy and raw_pneumo is not None:
        from polygraphy_window import build_polygraphy_hypnogram
        hypno, _aw = build_polygraphy_hypnogram(
            raw_pneumo, _pneumo_channel_map(pneumo_channels, emg_ch_pneumo, raw_pneumo,
                                            eog_ch=eog_ch_pneumo),
            n_epochs=len(hypno), manual_window_s=cfg.get("analysis_window_s"))
        staging_result["hypnogram"] = hypno
        staging_result["analysis_window"] = _aw
        yasa_results["analysis_window"] = _aw
        logger.info("[task] Polygrafie: analysevenster %s — %s min geanalyseerd, %s min uitgesloten",
                    _aw.get("method"), _aw.get("analysed_min"),
                    (_aw.get("excluded_min") or {}).get("total"))
    logger.info("[task] respiratoire analyse draait op raw=%s (%d kanalen)",
                _pneumo_bron, len(getattr(raw_pneumo, "ch_names", []) or []))

    # ── Stap 6: Pneumo-analyse ────────────────────────────────
    _set_progress(job_id, 7, 10, "Respiratoire analyse (AHI, SpO2)...")
    logger.info("Pneumo-analyse starten...")
    # Verzamel artefact-epoch nummers voor exclusie uit AHI/OAHI
    art_epochs = []
    art_data = yasa_results.get("artifacts", {})
    if art_data.get("success"):
        art_epochs = [e["epoch"] for e in art_data.get("artifact_epochs", [])]

    # v0.8.11 FIX 4: Clipping-detectie → artefact-masker terugkoppeling
    # Ref: Gemini review — "Epochs with saturated signals should be masked
    # for AHI calculation so TST is not contaminated."
    try:
        from signal_quality import check_channel_quality
        eeg_ch_name = cfg.get("eeg_ch", "")
        if eeg_ch_name and eeg_ch_name in raw_pneumo.ch_names:
            eeg_sq = check_channel_quality(
                raw_pneumo.get_data(picks=[eeg_ch_name])[0],
                raw_pneumo.info["sfreq"], "eeg")
            if eeg_sq.get("clipping_pct", 0) > 2.0:
                # Hoge clipping: markeer epochs met extreme waarden als artefact
                eeg_data_sq = raw_pneumo.get_data(picks=[eeg_ch_name])[0]
                sf_sq = raw_pneumo.info["sfreq"]
                spe_sq = int(sf_sq * 30)
                clip_hi = np.percentile(eeg_data_sq, 99.5)
                clip_lo = np.percentile(eeg_data_sq, 0.5)
                n_epochs_sq = len(eeg_data_sq) // spe_sq
                clipping_epochs = []
                for ep_i in range(n_epochs_sq):
                    seg = eeg_data_sq[ep_i*spe_sq:(ep_i+1)*spe_sq]
                    clip_frac = np.sum((seg >= clip_hi) | (seg <= clip_lo)) / len(seg)
                    if clip_frac > 0.05:  # >5% van epoch is geclipped
                        clipping_epochs.append(ep_i)
                if clipping_epochs:
                    art_epochs = sorted(set(art_epochs + clipping_epochs))
                    logger.info("v0.8.11: %d clipping-epochs toegevoegd aan artefactmasker "
                               "(totaal: %d)", len(clipping_epochs), len(art_epochs))
    except Exception as e:
        logger.debug("Clipping-check mislukt (niet-kritiek): %s", e)

    # Blokkerende bevindingen die de gebruiker MOET zien, niet als voetnoot.
    analysis_warnings: list[dict] = list(_channel_warnings)
    if _staging_warning:
        analysis_warnings.append(_staging_warning)
    if _hypno_manueel is not None:
        analysis_warnings.append({
            "code": "hypnogram_manually_corrected", "severity": "info",
            "message": (
                f"Het hypnogram is manueel gecorrigeerd ({staging_result.get('n_corrections', 0)} "
                f"epochs, door {staging_result.get('manual_scorer', 'manueel')}). De analyse is "
                "opnieuw uitgevoerd op het gecorrigeerde hypnogram: slaapstatistieken, AHI, ODI, "
                "arousal-index, PLM-index en hypoxic burden volgen de correctie."),
        })
        if os.path.exists(os.path.join(UPLOAD_FOLDER, f"{job_id}_events.json")):
            analysis_warnings.append({
                "code": "event_edits_archived", "severity": "warning",
                "message": (
                    "Manuele eventcorrecties van vóór de hypnogramcorrectie zijn niet "
                    "overgenomen: de eventlijst is opnieuw berekend. Ze zijn bewaard en moeten "
                    "zo nodig opnieuw aangebracht worden."),
            })

    # DC-gekoppelde opname: de signalen zijn bewerkt vóór de analyse, en dat
    # hoort de lezer te weten. Zonder die hoogdoorlaat zou ELKE sample boven
    # de 500 µV-artefactregel liggen en was er geen uitkomst geweest; de
    # melding is dus een verklaring, geen excuus.
    # EEG-topografie: staan spindels en trage golven waar ze horen? Zo niet,
    # dan wijst dat op verwisselde labels of een andere referentie -- en de
    # staging draaide op een van die kanalen.
    try:
        from generate_pdf_report import _topography_warning
        _topo = _topography_warning(yasa_results)
        if _topo:
            analysis_warnings.append({
                "code": "atypical_topography",
                "severity": "warning",
                "message": (
                    "EEG-topografie atypisch: trage golven occipitaal "
                    f"({_topo['sw_occipital']}) tegen frontaal "
                    f"({_topo['sw_frontal']}), spindels frontaal "
                    f"({_topo['spindles_frontal']}) tegen centraal "
                    f"({_topo['spindles_central']}). Controleer de "
                    "kanaallabels en de montage."),
            })
    except Exception as e:  # noqa: BLE001
        # Niet-kritiek voor de analyse, maar wel op warning-niveau: op
        # debug verdween een NameError hier spoorloos, en de
        # topografiecheck is sindsdien geen enkele keer afgegaan.
        logger.warning("topografiecheck mislukt (%s): %s",
                       type(e).__name__, e)

    _dc = _dc_samenvatting()
    if _dc.get("applied"):
        _namen = ", ".join(sorted(_dc["channels"]))
        analysis_warnings.append({
            "code": "dc_highpass_applied",
            "severity": "info",
            "message": (
                f"{_dc['n_channels']} kanalen droegen een gelijkspannings"
                f"offset tot {_dc['max_offset_uv']:.0f} µV. Er is een "
                f"hoogdoorlaat van {_dc['cutoff_hz']:.2f} Hz toegepast vóór "
                f"de analyse, anders zou elke sample als artefact zijn "
                f"weggevallen. Kanalen: {_namen}."),
        })

    # ── Twee bewakingen op het artefactmasker ────────────────────────────
    #
    # (a) Bij polygrafie komt dit masker uit een EEG-artefactdetector die
    #     naar een niet-EEG-kanaal keek. Dat oordeel zegt niets over de
    #     ademhaling en mag de registratietijd niet wegvegen.
    if is_polygraphy and art_epochs:
        logger.info("[task] Polygrafie: %d EEG-artefact-epochs genegeerd — "
                    "dat oordeel komt niet van een EEG", len(art_epochs))
        art_epochs = []

    # (b) Keurt de detector ALLES af, dan is dat geen resultaat maar een
    #     mislukte analyse. Het masker blijft staan — psgscoring geeft dan
    #     indices als None terug met de reden erbij, en dat is eerlijker dan
    #     een getal uit een lege noemer. Maar het hoort wel zichtbaar te zijn
    #     in plaats van als voetnoot: op de opname die dit aan het licht
    #     bracht stond 100% artefact ergens onderaan het rapport terwijl de
    #     kop "Ernstig SAS" meldde.
    _n_ep = len(hypno) or 1
    _art_frac = len(set(art_epochs)) / _n_ep
    if _art_frac >= 1.0:
        logger.error("[task] ALLE %d epochs als artefact gemarkeerd — de "
                     "indices zijn niet berekenbaar. Kanaalkeuze controleren.",
                     _n_ep)
        analysis_warnings.append({
            "code": "all_epochs_artefact",
            "severity": "blocking",
            "message": (f"Alle {_n_ep} epochs zijn als artefact gemarkeerd. "
                        "Er blijft geen slaaptijd over om indices op te "
                        "baseren. Controleer of het opgegeven EEG-kanaal "
                        "werkelijk een EEG is."),
        })

    logger.info("Artefact-epochs voor pneumo exclusie: %d", len(art_epochs))

    # v0.9.8: per-job toggle for the ML arousal re-classifier. The
    # YASAFlaskified arousal_analysis module reads the env var once at
    # the top of detect_arousals(), so we set it right before the
    # psgscoring pipeline call (which transitively invokes
    # run_arousal_respiratory_analysis) and restore it afterwards so
    # that subsequent jobs in the same RQ worker process are not
    # affected.
    _arousal_lgbm = bool(cfg.get("arousal_lgbm", False))
    _saved_lgbm_env = os.environ.get("YASAFLASKIFIED_AROUSAL_LGBM")
    if _arousal_lgbm:
        os.environ["YASAFLASKIFIED_AROUSAL_LGBM"] = "1"
        logger.info("[task] Arousal LGBM re-classifier ENABLED for this job")
    try:
        pneumo_results = run_pneumo_analysis(
            raw              = _require_pneumo_raw(raw_pneumo, is_polygraphy),
            hypno            = hypno,
            channel_map      = _pneumo_channel_map(pneumo_channels, emg_ch_pneumo,
                                                   raw_pneumo, eog_ch=eog_ch_pneumo),
            artifact_epochs  = art_epochs,
            scoring_profile  = cfg.get("scoring_profile") or os.environ.get("YASAFLASKIFIED_DEFAULT_SCORING_PROFILE", "standard"),
            split_night      = cfg.get("split_night", "off"),
            split_night_breakpoint_s = cfg.get("split_night_breakpoint_s"),
            position_code_map = _position_code_map(cfg),
        )
    finally:
        if _saved_lgbm_env is None:
            os.environ.pop("YASAFLASKIFIED_AROUSAL_LGBM", None)
        else:
            os.environ["YASAFLASKIFIED_AROUSAL_LGBM"] = _saved_lgbm_env

    # ── Stap 7: Confidence review + signaal kwaliteit ────────
    _set_progress(job_id, 8, 10, "Kwaliteitscontrole...")

    # Confidence-based review stats
    try:
        from validation_metrics import compute_confidence_review_stats
        conf_review = compute_confidence_review_stats(
            hypno, staging_result.get("confidence", {}), threshold=0.70)
        logger.info("Confidence review: %d/%d low-confidence epochs (%.1f%%)",
                    conf_review["n_low_confidence"], conf_review["n_epochs"],
                    conf_review["pct_low_confidence"])
    except Exception as e:
        logger.warning("Confidence review mislukt: %s", e)
        conf_review = {"n_low_confidence": 0, "pct_low_confidence": 0}

    signal_quality = _signal_quality_report(raw_analyse)

    # ── Stap 8: Combineer en sla op ───────────────────────────
    _set_progress(job_id, 9, 10, "Resultaten opslaan...")
    combined = {
        **yasa_results,
        "pneumo":           pneumo_results,
        "analysis_warnings": analysis_warnings,
        "dc_highpass": _dc,
        # v0.38.2: de échte kanaallijst uit de EDF-header. Het rapportpaneel
        # "kanalen in EDF-bestand" en de provenance-afwezigheidsclaims lezen
        # deze lijst; pneumo.meta.all_channels is slechts de analyse-subset.
        "edf_channels":     _hdr_names,
        # Wat er WERKELIJK gedraaid heeft, niet wat er aangevinkt stond. Het
        # rapport moet "REI" boven een REI zetten, ook wanneer het studietype
        # per ongeluk op PSG bleef staan.
        "is_polygraphy":    is_polygraphy,
        # Na een hypnogramcorrectie de patiëntgegevens van het bestaande verslag: de
        # rapporteditor schrijft kop, logo en conclusie daarin, niet in de jobconfig.
        "patient_info":     (_vorig.get("patient_info") or patient_info),
        "job_id":           job_id,
        "edf_path":         edf_path,              # v0.8.22: voor epoch-plots in PDF
        "pneumo_channels":  pneumo_channels,        # v0.8.22: kanaalmap voor epoch-plots
        "confidence_review": conf_review,
        "signal_quality":    signal_quality,
        # v0.8.11: multi-site toegangscontrole
        "site_id":          cfg.get("site_id"),
        "owner_username":   cfg.get("owner_username", ""),
        "study_type":       cfg.get("study_type", "diagnostic_psg"),
        # De taal van dit verslag; elk opnieuw gemaakt verslag neemt ze over.
        "report_language":  (_vorig.get("report_language")
                             or cfg.get("language") or patient_info.get("lang") or "en"),
    }
    result_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_results.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2, default=_json_serializer)
    logger.info("JSON opgeslagen")
    if _hypno_manueel is not None:
        # Pas nu: strandt de heranalyse eerder, dan horen resultaat en eventcorrecties nog bij elkaar.
        _archive_event_edits(job_id)

    errors   = _collect_errors(combined)
    pdf_path = xlsx_path = psg_path = None

    _set_progress(job_id, 9, 10, "PDF & Excel rapporten genereren...")
    try:
        pdf_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_rapport.pdf")
        _lang = combined["report_language"]
        generate_pdf_report(combined, pdf_path, lang=_lang)
        logger.info("PDF opgeslagen (%s)", _lang)
    except Exception as e:
        logger.error("PDF mislukt: %s", e)
        errors.append(f"pdf: {e}")

    try:
        xlsx_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_rapport.xlsx")
        generate_excel_report(combined, xlsx_path)
        logger.info("Excel opgeslagen")
    except Exception as e:
        logger.error("Excel mislukt: %s", e)
        errors.append(f"xlsx: {e}")

    # PSG-rapport: niet apart gegenereerd — /psg redirect naar /pdf (portrait AASM)
    psg_path = pdf_path  # zelfde bestand

    # EDF+ generatie: nu INLINE in pipeline (v14 — edfio, <10s)
    edfplus_path = None
    try:
        if os.path.exists(edf_path):
            edfplus_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_scored.edf")
            generate_edfplus(edf_path, combined, edfplus_path)
            logger.info("EDF+ opgeslagen: %s", edfplus_path)
    except Exception as e:
        logger.warning("EDF+ generatie mislukt (niet-blokkerend): %s", e)
        errors.append(f"edfplus: {e}")
        edfplus_path = None

    _set_progress(job_id, 10, 10, "Voltooid!")
    if correction is None:
        _send_email_notification(job_id, combined)
    elapsed = (datetime.utcnow() - started).total_seconds()
    logger.info("✅ Job voltooid: %s (%.1f sec)", job_id, elapsed)

    # ── Studievergelijking inschakelen, op een APARTE wachtrij ──────────
    #
    # Nooit synchroon. Zeven profielen kosten gemeten 45:59 en slechts 3 %
    # daarvan is gedeeld werk, dus een vergelijking is per definitie een
    # batchtaak. Het klinische rapport hierboven is al geschreven en wacht
    # nergens op.
    #
    # De studieset is bij het uploaden opgelost door de weblaag, die de DB
    # heeft; een worker leest hier alleen wat er in de config staat. Dat houdt
    # de validatie (`validate_study_set`) op één plek in plaats van twee.
    #
    # Het hypnogram gaat MEE. Het is hierboven al berekend; opnieuw stagen
    # kost 90 s en riskeert een ánder hypnogram dan het klinische rapport
    # gebruikte, waarmee de vergelijking zou vergelijken met iets anders dan
    # wat er in het rapport staat.
    _study = cfg.get("study_profile_set") or {}
    _study_job_id = None
    if _study.get("comparison_profiles") and correction is None:
        try:
            from redis import Redis as _Redis
            from rq import Queue as _Queue
            _q = _Queue("study", connection=_Redis(
                host=os.environ.get("YASAFLASKIFIED_REDIS_HOST", "redis"),
                port=int(os.environ.get("YASAFLASKIFIED_REDIS_PORT", 6379))))
            _sj = _q.enqueue(
                "tasks.run_study_comparison",
                job_id, edf_path, UPLOAD_FOLDER,
                _study.get("comparison_profiles"),
                _study.get("primary_profile"),
                eeg_ch, eog_ch, emg_ch, pneumo_channels, hypno,
                job_timeout="6h")
            _study_job_id = _sj.id
            logger.info("[study] vergelijking ingeschakeld op wachtrij "
                        "'study': %s (%d profielen)", _sj.id,
                        len(_study["comparison_profiles"]))
        except Exception as e:                                   # noqa: BLE001
            # Een mislukte inschakeling mag het klinische resultaat niet raken,
            # maar moet wel zichtbaar zijn: stil niets doen leest als "er was
            # geen studie".
            logger.error("[study] inschakelen mislukt: %s", e)
            errors.append(f"studievergelijking niet ingeschakeld: {e}")

    return {
        "status":       "done",
        "job_id":       job_id,
        "elapsed_sec":  round(elapsed, 1),
        "study_job_id": _study_job_id,
        "result_json":  result_path,
        "result_pdf":   pdf_path,
        "result_excel": xlsx_path,
        "result_psg":   psg_path,
        "result_edfplus": edfplus_path,
        "errors":       errors,
    }


def _manual_staging(staging_result: dict, vorig: dict, hypno: list, correction: dict) -> list:
    """Zet een manueel gecorrigeerd hypnogram in het stagingresultaat; geeft het hypnogram terug.

    Het hypnogram van de automatische staging blijft bewaard als `hypnogram_ai`: na een tweede
    correctie is het anders niet meer terug te vinden.
    """
    oud = vorig.get("staging") or {}
    ai = oud.get("hypnogram_ai") or (None if oud.get("is_manually_corrected")
                                     else oud.get("hypnogram"))
    if ai:
        staging_result["hypnogram_ai"] = list(ai)
    staging_result["hypnogram"] = list(hypno)
    staging_result["manual_scorer"] = correction.get("scorer", "manueel")
    staging_result["n_corrections"] = int(correction.get("n_changes", 0) or 0)
    staging_result["is_manually_corrected"] = True
    staging_result.pop("fallback", None)
    return list(hypno)


def _archive_event_edits(job_id: str) -> str | None:
    """Zet manuele eventcorrecties opzij wanneer de eventlijst opnieuw berekend wordt.

    De editor bewaart de volledige gecorrigeerde lijst, afgeleid van de eventlijst van de vorige
    analyse. Naast een nieuwe eventlijst zou het verschil tussen beide als "manuele correctie"
    geteld worden. Het bestand wordt hernoemd, niet gewist.
    """
    pad = os.path.join(UPLOAD_FOLDER, f"{job_id}_events.json")
    if not os.path.exists(pad):
        return None
    doel = os.path.join(
        UPLOAD_FOLDER, f"{job_id}_events.voor_hypnogramcorrectie_"
                       f"{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}.json")
    os.replace(pad, doel)
    return doel


def _staging_fallback_warning(staging_result: dict, hypno: list) -> dict | None:
    """De melding bij een staging die door "alles N2" vervangen wordt, of None.

    De worker vervangt een mislukte staging en een hypnogram dat volledig waak is door N2 op elk
    epoch, zodat de ademhalingsanalyse kan draaien. Tot 0.40.2 gebeurde dat zonder een woord op
    het verslag: TST = opnameduur, slaapefficiëntie 100 %, en een AHI over de hele opname.
    """
    if hypno and any(s != "W" for s in hypno):
        return None
    if hypno and (staging_result or {}).get("success", True):
        return {
            "code": "staging_all_wake", "severity": "blocking",
            "message": ("De slaapstaging vond geen enkel slaapepoch. Om de ademhaling toch te "
                        "kunnen analyseren is elk epoch als N2 behandeld: de slaaptijd, de "
                        "slaapefficiëntie en de stadia in dit verslag zijn dus niet gemeten, "
                        "en de AHI is gedeeld door de volledige opnameduur. Controleer het "
                        "EEG-kanaal en de opname."),
        }
    return {
        "code": "staging_failed", "severity": "blocking",
        "message": ("De slaapstaging is mislukt"
                    + (f" ({staging_result.get('error')})"
                       if (staging_result or {}).get("error") else "")
                    + ". Elk epoch is als N2 behandeld: de slaaptijd, de slaapefficiëntie en "
                    "de stadia in dit verslag zijn niet gemeten, en de AHI is gedeeld door de "
                    "volledige opnameduur."),
    }


def _require_pneumo_raw(raw_pneumo, is_polygraphy: bool):
    """Geef de raw terug, of zeg wat er ontbreekt.

    Bij polygrafie is er geen staging-raw om op terug te vallen. Zonder herkend
    ademhalingskanaal kreeg de analyse `None` en strandde ze op "'NoneType' object has no
    attribute 'ch_names'", een melding waar een gebruiker niets mee kan.
    """
    if raw_pneumo is None:
        raise ValueError(
            "Geen ademhalingskanaal gevonden in de opname"
            + (" (polygrafie)" if is_polygraphy else "")
            + ". Kies de flow-, effort- en SpO2-kanalen handmatig en start de analyse opnieuw.")
    return raw_pneumo


def _signal_quality_report(raw_analyse) -> dict:
    """Kwaliteitscheck op de analyse-raw (EEG, EOG, EMG); leeg als die er niet is.

    Bij polygrafie is er geen analyse-raw. Tot 0.40.2 kreeg de check dan `None` en logde ze op
    elke polygrafie "Signaal-kwaliteitscheck mislukt: 'NoneType' object has no attribute
    'ch_names'" — een foutmelding over iets dat niet fout was.
    """
    if raw_analyse is None:
        logger.info("Signaal-kwaliteitscheck overgeslagen: geen EEG-analyse (polygrafie)")
        return {}
    try:
        from signal_quality import check_signal_quality
        sq = check_signal_quality(raw_analyse)
    except Exception as e:  # noqa: BLE001 — niet-kritiek voor het verslag
        logger.warning("Signaal-kwaliteitscheck mislukt: %s", e)
        return {}
    if sq.get("issues"):
        logger.warning("Signaal-kwaliteitsproblemen: %s", sq["issues"])
    else:
        logger.info("Signaal-kwaliteit: %s (%d goed, %d matig, %d slecht)",
                    sq["overall"], sq["n_good"], sq["n_moderate"], sq["n_poor"])
    return sq


# ─────────────────────────────────────────────
# STUDIEVERGELIJKING (WACHTRIJ `study`, LAGE PRIORITEIT)
# ─────────────────────────────────────────────

def run_study_comparison(job_id: str, edf_path: str, results_dir: str,
                         profiles: list, primary: str,
                         eeg_ch: str, eog_ch: str, emg_ch: str,
                         pneumo_channels: dict, hypno: list) -> dict:
    """Draai de profielvergelijking en zet er een profielrapport naast.

    Draait op de wachtrij `study`, waar hoogstens twee van de acht workers naar
    luisteren en dan nog pas als `default` leeg is. Zo kan een vergelijking van
    drie kwartier geen klinische opname laten wachten.

    Levert twee bestanden naast het klinische rapport:
      {job_id}_profielrapport.pdf   het onderzoeksdocument
      profile_comparison.json       de vergelijking, incl. overeenkomst
    """
    import time

    started = time.monotonic()
    logger.info("[study %s] start, %d profielen, primair %s",
                job_id, len(profiles or []), primary)
    try:
        comparison = run_profile_comparison(
            edf_path, results_dir,
            profiles=profiles, primary=primary,
            eeg_ch=eeg_ch, eog_ch=eog_ch, emg_ch=emg_ch,
            pneumo_channels=pneumo_channels, hypno=hypno)
    except Exception as e:                                       # noqa: BLE001
        logger.exception("[study %s] vergelijking mislukt", job_id)
        return {"status": "error", "job_id": job_id, "error": str(e)}

    # Het klinische resultaat is de bron voor de kop en de primair-assert.
    pneumo = {}
    try:
        with open(os.path.join(results_dir, f"{job_id}_results.json")) as f:
            pneumo = (json.load(f) or {}).get("pneumo") or {}
    except Exception as e:                                       # noqa: BLE001
        logger.warning("[study %s] klinisch resultaat niet leesbaar: %s",
                       job_id, e)

    pdf_path = os.path.join(results_dir, f"{job_id}_profielrapport.pdf")
    try:
        from generate_profile_report import generate_profile_report
        generate_profile_report(pneumo, comparison, pdf_path,
                                job_id=job_id, lang="nl")
    except Exception as e:                                       # noqa: BLE001
        logger.exception("[study %s] profielrapport mislukt", job_id)
        return {"status": "error", "job_id": job_id, "error": str(e),
                "result_json": os.path.join(results_dir,
                                            "profile_comparison.json")}

    elapsed = round(time.monotonic() - started, 1)
    logger.info("[study %s] klaar in %.1f s (%.1f min)",
                job_id, elapsed, elapsed / 60)
    return {
        "status": "done",
        "job_id": job_id,
        "elapsed_sec": elapsed,
        "result_pdf": pdf_path,
        "result_json": os.path.join(results_dir, "profile_comparison.json"),
        "profiles": list(profiles or []),
    }


# ─────────────────────────────────────────────
# EDF+ GENERATIE (ON-DEMAND, ACHTERGRONDTAAK)
# ─────────────────────────────────────────────

def generate_edfplus_job(job_id: str) -> dict:
    """
    Genereer EDF+ bestand met annotaties als achtergrondtaak.
    Wordt getriggerd via /results/<job_id>/edfplus button.

    v0.8.11 FIX: zoek EDF-pad op via config.json (zelfde logica als run_analysis_job),
    niet via hardcoded {job_id}.edf dat niet bestaat.
    """
    logger.info("EDF+ job starten: %s", job_id)

    result_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_results.json")
    output_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_scored.edf")

    # Zoek origineel EDF-bestand: config -> glob fallback
    edf_path = None
    config_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path) as f:
                edf_path = json.load(f).get("edf_path")
        except Exception:
            pass

    if not edf_path or not os.path.exists(edf_path):
        candidates = source_candidates(UPLOAD_FOLDER, job_id)
        edf_path = candidates[0] if candidates else None

    if not edf_path or not os.path.exists(edf_path):
        logger.error("EDF niet gevonden voor job %s", job_id)
        return {"status": "error", "error": "EDF-bestand niet gevonden"}

    if not os.path.exists(result_path):
        logger.error("Results niet gevonden: %s", result_path)
        return {"status": "error", "error": "Analyseresultaten niet gevonden"}

    try:
        with open(result_path, "r") as f:
            results = json.load(f)

        generate_edfplus(edf_path, results, output_path)
        logger.info("EDF+ klaar: %s", output_path)

        return {
            "status": "done",
            "job_id": job_id,
            "output_path": output_path,
        }

    except Exception as e:
        logger.error("EDF+ generatie mislukt: %s\n%s", e, traceback.format_exc())
        return {"status": "error", "error": str(e)}


# ─────────────────────────────────────────────
# HULPFUNCTIES
# ─────────────────────────────────────────────

def _validate_channels(raw, eeg_ch, eog_ch, emg_ch, extra_eeg) -> list:
    """Controleer de gevraagde kanalen; geef terug wat de gebruiker moet zien.

    Ontbrekend EEG was al een harde fout. Ontbrekend EOG of EMG was alleen een
    `logger.warning` in de workerlog -- niets in `analysis_warnings`, niets in
    het rapport, niets in de UI. Precies daardoor bleef maandenlang onzichtbaar
    dat de LGBM-arousalclassifier zonder kin-EMG draaide en de arousal-index
    decimeerde. De teruggegeven lijst heeft dezelfde vorm als de andere
    `analysis_warnings`-entries.
    """
    available = set(raw.ch_names)
    if eeg_ch not in available:
        raise ValueError(f"EEG '{eeg_ch}' niet gevonden. Beschikbaar: {sorted(available)}")
    warnings: list[dict] = []
    if eog_ch and eog_ch not in available:
        logger.warning("EOG '%s' niet gevonden", eog_ch)
        warnings.append({
            "code": "eog_channel_missing",
            "severity": "warning",
            "message": (f"Het opgegeven EOG-kanaal '{eog_ch}' zit niet in dit "
                        f"EDF-bestand. De slaapstadiëring draait zonder "
                        f"oogbewegingen en is daardoor minder betrouwbaar."),
        })
    if emg_ch and emg_ch not in available:
        logger.warning("EMG '%s' niet gevonden", emg_ch)
        warnings.append({
            "code": "emg_channel_missing",
            "severity": "warning",
            "message": (f"Het opgegeven kin-EMG-kanaal '{emg_ch}' zit niet in "
                        f"dit EDF-bestand. REM-arousals zijn zonder kin-EMG "
                        f"niet AASM-conform scoorbaar en de ML-arousalstap "
                        f"wordt overgeslagen; de arousal-index komt uit de "
                        f"regelgebaseerde detectie."),
        })
    missing = [ch for ch in extra_eeg if ch not in available]
    if missing:
        logger.warning("Extra EEG overgeslagen: %s", missing)
        extra_eeg[:] = [ch for ch in extra_eeg if ch in available]
    if eeg_ch not in extra_eeg:
        extra_eeg.insert(0, eeg_ch)
    return warnings


def _collect_errors(results: dict) -> list:
    errors = []
    for mod in ["staging", "sleep_statistics", "spindles", "slow_waves",
                "rem", "bandpower", "sleep_cycles", "artifacts"]:
        d = results.get(mod, {})
        if d.get("not_run"):
            continue            # niet uitgevoerd (polygrafie) is geen fout
        if not d.get("success", True) and d.get("error"):
            errors.append(f"{mod}: {d['error']}")
    for mod in ["respiratory", "spo2", "position", "heart_rate", "snore", "plm"]:
        d = results.get("pneumo", {}).get(mod, {})
        if not d.get("success", True) and d.get("error"):
            errors.append(f"pneumo.{mod}: {d['error']}")
    return errors


def _extract_patient_info(raw, config_pat: dict,
                           recording_start: str = None) -> dict:
    """
    Extraheer patiëntgegevens uit EDF header + handmatige invoer.
    raw mag None zijn (bijv. bij regenerate_with_corrections).
    """
    subject_info = {}
    meas_date    = None
    dur_str      = "—"
    if raw is not None:
        subject_info = raw.info.get("subject_info") or {}
        meas_date    = raw.info.get("meas_date")
        dur_s        = raw.times[-1]
        dur_str      = f"{int(dur_s//3600):02d}:{int((dur_s%3600)//60):02d}:00"
    tib_start    = meas_date.strftime("%d-%m-%Y %H:%M:%S") if meas_date else "—"
    rec_date     = recording_start or (
        meas_date.strftime("%d-%m-%Y") if meas_date else "—")

    # EDF patiëntgegevens: MNE slaat op in subject_info
    edf_name = subject_info.get("his_id", "")
    edf_id   = str(subject_info.get("id", ""))
    edf_sex  = subject_info.get("sex", None)  # 1=male, 2=female in MNE
    edf_bday = subject_info.get("birthday", None)
    edf_hand = subject_info.get("hand", None)

    # Geslacht mapping
    sex_map = {1: "M", 2: "V", None: "—"}
    sex_str = sex_map.get(edf_sex, "—")

    # Geboortedatum
    dob_str = "—"
    if edf_bday:
        try:
            from datetime import date
            if isinstance(edf_bday, date):
                dob_str = edf_bday.strftime("%d-%m-%Y")
            else:
                dob_str = str(edf_bday)
        except Exception:
            dob_str = str(edf_bday)

    # Handmatige invoer overschrijft EDF (als niet leeg)
    def pick(manual_key, edf_val, default="—"):
        manual = config_pat.get(manual_key, "").strip()
        if manual:
            return manual
        return edf_val if edf_val else default

    return {
        "patient_name":      pick("patient_name", edf_name, "Unknown"),
        "dob":               pick("dob", dob_str),
        "sex":               pick("sex", sex_str),
        "patient_id":        pick("patient_id", edf_id),
        "bmi":               config_pat.get("bmi", "—"),
        "weight_kg":         config_pat.get("weight_kg", "—"),
        "height_cm":         config_pat.get("height_cm", "—"),
        "recording_date":    rec_date,
        "recording_start":   tib_start,
        "recording_end":     "—",
        "tib_start":         tib_start,
        "tib_end":           "—",
        "tib_artefact":      "—",
        "tib_duration":      dur_str,
        "duration_recorded": dur_str,
        "diagnosis":         config_pat.get("diagnosis", ""),
        "comments":          config_pat.get("comments", ""),
        "scorer":            config_pat.get("scorer", ""),
        "institution":       config_pat.get("institution", ""),
        # v0.8.37: klinische velden
        "ess":               config_pat.get("ess") or None,
        "indication":        config_pat.get("indication", ""),
        "referring_physician": config_pat.get("referring_physician", ""),
    }


def _json_serializer(obj):
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    return str(obj)


# ═══════════════════════════════════════════════════════════════
# v10: HERBEREKENING NA MANUELE STAGING-CORRECTIES
# ═══════════════════════════════════════════════════════════════

def regenerate_with_corrections(job_id: str) -> dict:
    """
    Herbereken slaapstatistieken en rapporten na manueel gecorrigeerd hypnogram.
    1. Laad corrections.json (manueel hypnogram)
    2. Herbereken YASA sleep_statistics
    3. Overschrijf results.json
    4. Regenereer PDF, Excel, PSG
    """
    logger.info("▶ Herberekening gestart: %s", job_id)
    _set_progress(job_id, 1, 6, "Correcties laden...")

    corr_path   = os.path.join(UPLOAD_FOLDER, f"{job_id}_corrections.json")
    result_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_results.json")

    if not os.path.exists(corr_path):
        raise FileNotFoundError(f"Corrections niet gevonden: {corr_path}")
    if not os.path.exists(result_path):
        raise FileNotFoundError(f"Results niet gevonden: {result_path}")

    with open(corr_path)   as f: corr    = json.load(f)
    with open(result_path) as f: results = json.load(f)

    hypno_str = corr["hypnogram"]
    n_changes = corr.get("n_changes", 0)
    scorer    = corr.get("scorer", "manueel")

    # Eerst de volledige weg: de analyse opnieuw op het gecorrigeerde hypnogram. Alleen als het
    # bronbestand weg is (of de heranalyse strandt) blijft de oude, gedeeltelijke weg over, en
    # dan zegt het verslag wat niet herberekend is en waarom.
    _reden = _full_reanalysis_blocker(job_id)
    if _reden is None:
        try:
            uit = run_analysis_job(job_id, correction=corr)
            logger.info("✅ Heranalyse op gecorrigeerd hypnogram klaar: %s (%d correcties)",
                        job_id, n_changes)
            return {"status": "done", "job_id": job_id, "reanalysed": True,
                    "errors": uit.get("errors", [])}
        except Exception as e:  # noqa: BLE001 — de correctie mag niet verloren gaan
            logger.error("Heranalyse op gecorrigeerd hypnogram mislukt: %s", e, exc_info=True)
            _reden = f"de heranalyse is mislukt ({type(e).__name__}: {e})"
            with open(result_path) as f:
                results = json.load(f)

    _set_progress(job_id, 2, 6, "Slaapstatistieken herberekenen...")

    import yasa
    try:
        if results.get("is_polygraphy"):
            # Het polygrafie-hypnogram is een analysevenster, geen staging: er vallen geen
            # slaapstatistieken uit te berekenen.
            raise ValueError("polygrafie — geen slaapstatistieken")
        hypno_int = yasa.hypno_str_to_int(hypno_str)
        sf_hyp    = 1 / 30
        new_stats = yasa.sleep_statistics(hypno_int, sf_hyp=sf_hyp)
        results["sleep_statistics"] = {
            "success": True,
            "stats": {k: (float(v) if v is not None else None)
                      for k, v in new_stats.items()},
        }
    except Exception as e:
        logger.error("Herberekening sleep_statistics mislukt: %s", e)

    # Hypnogram timeline bijwerken
    results["hypnogram_timeline"] = {
        "timeline": [{"epoch": i, "stage": s, "onset_s": i*30}
                     for i, s in enumerate(hypno_str)]
    }
    # Een resultaat zonder `staging` liet de taak hier stranden, ná het opslaan van de
    # correctie: de editor toonde dan het nieuwe hypnogram, het verslag het oude.
    _st = results.get("staging")
    if not isinstance(_st, dict):
        _st = results["staging"] = {}
    _st["hypnogram"]              = hypno_str
    _st["manual_scorer"]          = scorer
    _st["n_corrections"]          = n_changes
    _st["is_manually_corrected"]  = True

    # De ademhalingsanalyse is niet opnieuw gedraaid. Dat hoort op het verslag te staan: de
    # nieuwe TST staat anders naast een AHI die door de oude slaaptijd gedeeld is.
    _code = "hypnogram_manually_corrected"
    _w = [w for w in (results.get("analysis_warnings") or []) if w.get("code") != _code]
    _w.append({
        "code": _code, "severity": "warning",
        "message": (
            f"Het hypnogram is manueel gecorrigeerd ({n_changes} epochs, door {scorer}). De "
            "slaaptijd, de slaapefficiëntie en de stadia volgen de correctie. De AHI, de ODI, "
            "de arousal-index, de PLM-index en de hypoxic burden zijn berekend op het "
            f"oorspronkelijke hypnogram en zijn niet herberekend: {_reden}."),
    })
    results["analysis_warnings"] = _w

    _set_progress(job_id, 3, 6, "Resultaten opslaan...")
    with open(result_path, "w") as f:
        json.dump(results, f, indent=2, default=_json_serializer)

    errors = []

    _set_progress(job_id, 4, 6, "PDF hergeneren...")
    try:
        pdf_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_rapport.pdf")
        from generate_pdf_report import generate_pdf_report
        _lang = report_language(results, UPLOAD_FOLDER, job_id, default="en")
        generate_pdf_report(results, pdf_path, lang=_lang)
        logger.info("PDF hergenereert (%s)", _lang)
    except Exception as e:
        logger.error("PDF herberekening mislukt: %s", e)
        errors.append(f"pdf: {e}")

    _set_progress(job_id, 5, 6, "Excel hergeneren...")
    try:
        from generate_excel_report import generate_excel_report
        generate_excel_report(results,
            os.path.join(UPLOAD_FOLDER, f"{job_id}_rapport.xlsx"))
    except Exception as e:
        errors.append(f"excel: {e}")

    # Het gescoorde EDF+ draagt de slaapstadia als annotaties. Lukt het opnieuw maken niet
    # (bronbestand weg), dan mag het oude niet blijven liggen: de download bood het aan als
    # het huidige.
    _scored = os.path.join(UPLOAD_FOLDER, f"{job_id}_scored.edf")
    try:
        _edf = generate_edfplus_job(job_id)
        if _edf.get("status") != "done":
            raise RuntimeError(_edf.get("error") or "onbekende fout")
    except Exception as e:  # noqa: BLE001 — het EDF+ is een bijproduct, het verslag niet
        logger.warning("EDF+ na correctie niet opnieuw gemaakt: %s", e)
        if os.path.exists(_scored):
            os.remove(_scored)

    _set_progress(job_id, 6, 6, "Voltooid!")
    logger.info("✅ Herberekening klaar: %s (%d correcties, %d fouten)",
                job_id, n_changes, len(errors))
    return {"status": "done", "job_id": job_id, "reanalysed": False, "errors": errors}


def _full_reanalysis_blocker(job_id: str) -> str | None:
    """Waarom de volledige heranalyse niet kan; None als ze kan."""
    cfg_pad = os.path.join(UPLOAD_FOLDER, f"{job_id}_config.json")
    try:
        with open(cfg_pad) as f:
            cfg = json.load(f)
    except Exception:  # noqa: BLE001
        return "de instellingen van de analyse zijn niet meer beschikbaar"
    edf = cfg.get("edf_path")
    if not edf or not os.path.exists(edf):
        return "het bronbestand van de opname is niet meer beschikbaar"
    return None


# ═══════════════════════════════════════════════════════════════
# v10: E-MAIL NOTIFICATIE BIJ KLAAR ANALYSE
# ═══════════════════════════════════════════════════════════════

def _send_email_notification(job_id: str, results: dict):
    """
    Stuur e-mail bij klaar analyse.
    Configureer in config.json:
      "email": {
        "enabled": true,
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_user": "noreply@sleepai.be",
        "smtp_pass": "...",
        "from":      "SleepAI <noreply@sleepai.be>",
        "notify_to": ["slaaplabo@uzgent.be"]
      }
    """
    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.json")
        if not os.path.exists(cfg_path):
            cfg_path = "config.json"
        with open(cfg_path) as f:
            cfg = json.load(f)
        ecfg = cfg.get("email", {})
        if not ecfg.get("enabled"):
            return

        pat   = results.get("patient_info", {})
        pname = " ".join(filter(None, [pat.get("patient_name", ""),
                                        pat.get("patient_firstname", "")])) or "—"
        to_list = list(set(ecfg.get("notify_to", [])))
        if not to_list:
            return

        site_url   = cfg.get("site", {}).get("url", "https://sleepai.be")
        report_url = f"{site_url}/results/{job_id}"

        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"YASAFlaskified — Analyse klaar: {pname}"
        msg["From"]    = ecfg.get("from", "SleepAI <noreply@sleepai.be>")
        msg["To"]      = ", ".join(to_list)

        html = f"""<html><body style="font-family:sans-serif">
        <h3 style="color:#1a3a8f">✅ Analyse voltooid</h3>
        <table><tr><td style="padding:4px 12px 4px 0;color:#666">Patiënt:</td>
        <td><b>{pname}</b></td></tr>
        <tr><td style="padding:4px 12px 4px 0;color:#666">Job:</td>
        <td>{job_id[:8]}…</td></tr></table>
        <p style="margin-top:16px">
        <a href="{report_url}"
           style="background:#1a3a8f;color:white;padding:8px 18px;
                  border-radius:4px;text-decoration:none">Bekijk rapport</a></p>
        <p style="color:#999;font-size:12px">YASAFlaskified v0.8.37 · {site_url}<br>
        Screening-tool — geen medische diagnose.</p>
        </body></html>"""

        msg.attach(MIMEText(html, "html"))
        with smtplib.SMTP(ecfg["smtp_host"], int(ecfg.get("smtp_port", 587))) as s:
            s.ehlo(); s.starttls(); s.ehlo()
            s.login(ecfg["smtp_user"], ecfg["smtp_pass"])
            s.sendmail(msg["From"], to_list, msg.as_string())
        logger.info("E-mail verstuurd naar: %s", to_list)
    except Exception as e:
        logger.warning("E-mail mislukt: %s", e)


# ═══════════════════════════════════════════════════════════════════════════
# v0.8.37: Scoring profile comparison
# ═══════════════════════════════════════════════════════════════════════════

def run_profile_comparison(edf_path: str, results_dir: str, *,
                           profiles: list[str] | None = None,
                           primary: str | None = None,
                           eeg_ch: str | None = None,
                           eog_ch: str | None = None,
                           emg_ch: str | None = None,
                           pneumo_channels: dict | None = None,
                           hypno: list | None = None) -> dict:
    """Score één opname onder meerdere profielen en schrijf de vergelijking weg.

    `profiles=None` houdt het oude gedrag (de hele registry) — backwards
    compatible. Geef een lijst om een studieprofiel-set te draaien.

    LET OP DE KOSTEN, EN WAAROM DIE HIER STAAN
    ------------------------------------------
    Deze functie is sinds v0.9.0 **nooit aangeroepen**: ze kwam in de codebase
    exact één keer voor, in haar eigen `def`, en `profile_comparison.json` is
    dus nooit geschreven. Wat het rapport tot v0.22.x als "profielvergelijking"
    toonde kwam uit psgscoring (`ahi_interval`, drie intervalarmen die de
    pijplijn toch al draait), niet hieruit.

    Dat is geen detail voor wie haar wél gaat aanroepen. Elk profiel is een
    volledige `run_pneumo_analysis`; op een opname van 12 h bij 256 Hz kost dat
    grofweg een halve tot twee minuten bovenop de gedeelde staging. De hele
    registry is nu 19 profielen. Draai dus een expliciete set, niet de default,
    zodra dit in een jobpad terechtkomt — en lees `_meta["wall_clock_s"]` om te
    zien wat het werkelijk kostte in plaats van het te schatten.

    Het primaire profiel draait MEE en wordt niet overgeslagen. Dat is een
    bewuste keuze uit de specificatie: de rapportlaag vergelijkt de primaire rij
    met het hoofdresultaat, en die assert is een gratis regressietest op
    determinisme. Een verschil tussen die twee paden is precies het soort bug
    (voorbewerkingscache, env-override, versieverschil) dat je wilt zien in
    plaats van verbergen.
    """
    import time

    import mne
    mne.set_log_level("ERROR")

    from pneumo_analysis import run_pneumo_analysis
    from yasa_analysis import run_sleep_staging

    # Kanalen komen van de aanroeper, net als in het klinische pad, waar ze uit
    # de jobconfig komen die de gebruiker op de kanaalpagina heeft ingevuld. Er
    # is in dit project geen EEG-autodetectie; er hier een verzinnen zou een
    # tweede waarheid maken naast de keuze van de gebruiker.
    #
    # `hypno` mag worden meegegeven door een aanroeper die al gestaged heeft —
    # het klinische pad heeft het hypnogram al. Dat is wat `hypnogram_shared`
    # in `_meta` behoort te betekenen: één staging, N profielen.
    if hypno is None:
        if not eeg_ch:
            raise ValueError(
                "run_profile_comparison heeft eeg_ch nodig om te kunnen stagen, "
                "of een kant-en-klaar hypno=. Zonder een van beide draaide deze "
                "functie op een TypeError bij haar derde regel.")
        _staging_needed = [c for c in (eeg_ch, eog_ch, emg_ch) if c]
        raw_staging = _load_edf(edf_path, _staging_needed, label="STAGING/cmp")
        hypno = run_sleep_staging(
            raw_staging, eeg_ch, eog_ch, emg_ch).get("hypnogram", [])

    # Alleen de respiratoire kanalen laden. Een ongefilterde `preload=True` leest
    # elk kanaal en laat MNE alles naar de hoogste samplefrequentie brengen: op
    # een MESA-opname 175 s en 5,1 GiB tegen 0,5 s voor de kanalen die tellen.
    # Bij acht RQ-workers is dat het verschil tussen ~40 GiB en een handvol.
    try:
        _cmp_names = read_raw_signal(
            edf_path, preload=False, verbose=False).ch_names
    except Exception:                           # noqa: BLE001
        _cmp_names = None
    _pneumo_needed = _pneumo_load_plan(
        _detect_pneumo_channels(edf_path, pneumo_channels or {}),
        eeg_ch, emg_ch, eeg_all=_cmp_names, eog_ch=eog_ch)
    # Zonder eeg_ch en emg_ch draaide de arousal/RDI-arm van ELK profielrapport
    # zonder kin-EMG en mogelijk zonder arousal-EEG. De studie-RDI was daardoor
    # niet vergelijkbaar met de klinische run -- terwijl vergelijkbaarheid het
    # enige doel van deze functie is.
    raw = _load_edf(edf_path, _pneumo_needed, label="PNEUMO/cmp")

    try:
        from psgscoring.profiles import PROFILES as _PSG_PROFILES
        _registry = list(_PSG_PROFILES.keys())
    except Exception:
        _PSG_PROFILES, _registry = {}, ["strict", "standard", "sensitive"]

    if profiles:
        _unknown = [p for p in profiles if _PSG_PROFILES and p not in _PSG_PROFILES]
        if _unknown:
            raise ValueError(
                f"onbekende profielen: {_unknown}. Stil overslaan zou een "
                f"vergelijking opleveren die minder profielen bevat dan de "
                f"studie denkt te draaien.")
        _profile_names = list(profiles)
    else:
        _profile_names = _registry

    comparison: dict = {}
    _wall: dict = {}
    _events: dict = {}
    _flow: dict = {}
    for profile in _profile_names:
        _t0 = time.monotonic()
        pneumo = run_pneumo_analysis(
            raw=raw, hypno=hypno,
            channel_map=_pneumo_channel_map(pneumo_channels, emg_ch, raw,
                                            eog_ch=eog_ch),
            scoring_profile=profile)
        _wall[profile] = round(time.monotonic() - _t0, 1)
        rsum = pneumo.get("respiratory", {}).get("summary", {})
        # De eventlijst zelf bewaren, niet alleen de samenvatting. Zonder deze
        # regel is elke vraag "zijn dit dezelfde events?" onbeantwoordbaar, en
        # dat is de vraag die een gelijke AHI oproept. Gemeten op 19-08-2026:
        # 810 events over zeven profielen is 0,76 MiB in RAM en 0,35 MiB op
        # schijf — 0,013 % van de piek, dus het volledige dict bewaren en niet
        # een projectie, die alleen velden kost die later nodig blijken.
        _events[profile] = list(
            (pneumo.get("respiratory") or {}).get("events") or [])
        # Sensorherkomst per profiel. De thermistorpoort beslist PER OPNAME of
        # apneus op thermistor of neusdruk gescoord worden, en keurt in de
        # praktijk de meeste montages af. Verschilt een profiel van het
        # primaire omdat die poort omsloeg, dan is dát de verklaring — en
        # zonder deze regel verzint de lezer er een. psgscoring zet het al
        # klaar in meta.flow_channels met het commentaar dat het "in het
        # rapport hoort te kunnen landen"; tot nu toe las niemand het.
        _flow[profile] = dict((pneumo.get("meta") or {}).get(
            "flow_channels") or {})
        comparison[profile] = {
            "ahi_total":    rsum.get("ahi_total"),
            "oahi":         rsum.get("oahi"),
            # Deze drie sleutels bestonden niet en kwamen dus als None terug:
            # `_compute_summary` levert 68 velden, maar niet `cahi`, `n_apneas`
            # of `n_hypopneas`. De matrixkolommen "CAHI" en "n events" bleven
            # daardoor voor ELK profiel leeg, en renderden als "—" — wat er
            # uitziet als "niet beschikbaar" terwijl het "verkeerde sleutel" is.
            #
            # `cahi` krijgt geen vervanger maar een correctie: de bibliotheek
            # kent alleen `central_index`, de centrale APNEU-index. Centrale
            # hypopneus (`n_hypopnea_central`) zitten er niet in, dus dat veld
            # als CAHI tonen onderschat de index. Het heet hier wat het is. Wie
            # CAHI wil, voegt hem toe aan `_compute_summary` in psgscoring —
            # niet als rekensom in de rapportagelaag, want dan heeft een index
            # twee definities.
            "central_index": rsum.get("central_index"),
            "n_apneas":      rsum.get("n_apnea_total"),
            "n_hypopneas":   rsum.get("n_hypopnea"),
            "n_ah_total":    rsum.get("n_ah_total"),
            "ahi_rem":      rsum.get("ahi_rem"),
            "ahi_nrem":     rsum.get("ahi_nrem"),
            "rera_index":   rsum.get("rera_index"),
            "rdi":          rsum.get("rdi"),
            "n_local_baseline_rejected": pneumo.get("respiratory", {}).get("n_local_baseline_rejected", 0),
        }

    # Severity classification per profile
    for profile, data in comparison.items():
        if profile == "_meta":
            continue
        ahi = data.get("ahi_total") or 0
        if ahi < 5:
            data["severity"] = "Normal"
        elif ahi < 15:
            data["severity"] = "Mild"
        elif ahi < 30:
            data["severity"] = "Moderate"
        else:
            data["severity"] = "Severe"

    # Kopblok. Oude bestanden van vóór v0.23.0 missen dit; de rapportlaag
    # behandelt `_meta` daarom als optioneel en zet er een regel bij dat de
    # vergelijking is gemaakt vóór studieconfiguratie bestond.
    try:
        import psgscoring
        _psgver = psgscoring.__version__
    except Exception:                                            # pragma: no cover
        _psgver = None
    # Paarsgewijze eventovereenkomst tegen het primaire profiel. Dit is wat een
    # indextabel principieel niet kan zeggen: of twee even grote verzamelingen
    # dezelfde verzameling zijn. De matcher leeft in psgscoring omdat het een
    # scoringsvraag is en de validatieharness hem zal willen.
    _agree_err = None
    if primary and primary in _events:
        try:
            from psgscoring.agreement import compare_event_sets
            for _p, _evs in _events.items():
                if _p == primary:
                    continue
                comparison[_p]["agreement_vs_primary"] = compare_event_sets(
                    _events[primary], _evs, label_a=primary, label_b=_p)
        except Exception as e:                                   # noqa: BLE001
            # Een mislukte vergelijking mag de vergelijking niet opeten; het
            # ontbreken ervan hoort wel zichtbaar te zijn in plaats van als
            # "geen verschillen" te lezen.
            _agree_err = str(e)
            logger.error("[cmp] eventovereenkomst mislukt: %s", e)

    comparison["_meta"] = {
        "primary_profile":   primary,
        "profiles_compared": list(_profile_names),
        "psgscoring_version": _psgver,
        "hypnogram_shared":  True,
        "wall_clock_s":      _wall,
        "n_events":          {k: len(v) for k, v in _events.items()},
        "flow_channels":     _flow,
        "agreement_error":   _agree_err,
    }

    # Save comparison JSON
    #
    # `json` en `os` worden hier lokaal geïmporteerd, en daarmee zijn ze voor
    # Python lokaal in de HELE functie. Een gebruik erboven is dus geen
    # NameError maar een UnboundLocalError, precies op het pad dat pas draait
    # als er iets weg te schrijven valt. Ruff (F823) ving dat; houd schrijfwerk
    # daarom hieronder.
    import json
    import os
    json_path = os.path.join(results_dir, "profile_comparison.json")
    with open(json_path, "w") as f:
        json.dump(comparison, f, indent=2, default=str)

    # De eventlijsten apart, zodat profile_comparison.json leesbaar blijft.
    # Gemeten 0,35 MiB voor zeven profielen; het is geen reden voor een
    # projectie, wel voor een eigen bestand.
    try:
        with open(os.path.join(results_dir, "profile_events.json"), "w") as _f:
            json.dump(_events, _f, default=str)
    except Exception as e:                                       # noqa: BLE001
        logger.warning("[cmp] eventlijsten niet weggeschreven: %s", e)

    return comparison
