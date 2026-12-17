"""
generate_edfplus.py — YASAFlaskified v0.8.37
==========================================
Snelle, geheugenefficiënte EDF+ export met slaapstaging en events.

v0.8.11 fixes:
  - edfio header-kopie: veilig via try/except per attribuut (geen crash
    op read-only attrs of ontbrekende attrs in verschillende edfio versies)
  - MNE fallback: raw.export() ipv mne.export.export_raw() (MNE >=1.6)
  - Robuustere signaal-kopie: vangt digital_min/max uitzonderingen op
  - Annotatie-beschrijving: strip non-ASCII karakters die edfio weigert
  - pyedflib als ultieme fallback
  - Logging verbeterd

v14 verbeteringen (behouden):
  - edfio als primaire engine (geen MNE preload -> <10s ipv ~3 min)
  - Correcte physical_dimension per kanaal (uit origineel EDF)
  - Inline in pipeline (niet meer als aparte achtergrondtaak)
  - PLM, positie en snurk-annotaties toegevoegd
  - Confidencescore per event in annotatie

Gebruik:
    from generate_edfplus import generate_edfplus
    generate_edfplus(edf_path, results, output_path)
"""

import logging
import os

import numpy as np
from signal_io import read_raw_signal

logger = logging.getLogger("yasaflaskified.edfplus")


def generate_edfplus(edf_path: str, results: dict, output_path: str) -> str:
    """
    Genereer EDF+ bestand met annotaties uit analyseresultaten.

    Drie routes, in volgorde: pyedflib (kopieert kanalen en bemonstering van de bron), MNE (leest
    de hele opname in en herbemonstert) en edfio. De eerste die een bestand met een EDF+-kop
    oplevert wint. Mislukken ze alle drie, dan blijft er geen bestand op `output_path` liggen.
    """
    logger.info("EDF+ genereren: %s -> %s", os.path.basename(edf_path), output_path)

    annotations = _collect_annotations(results)
    logger.info("Totaal %d annotaties verzameld", len(annotations))

    # Maak output-directory aan indien nodig
    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    # Elke route schrijft naar een tijdelijk bestand dat pas na de controle de plaats van het
    # resultaat inneemt. `has_edfplus` in de webapp is `os.path.exists`: een half geschreven of
    # verouderd bestand mag daar dus nooit blijven liggen.
    basis, ext = os.path.splitext(output_path)
    tmp_path = f"{basis}.part{ext or '.edf'}"
    routes = (
        ("pyedflib", _export_via_pyedflib_from_file),   # behoudt kanalen en bemonstering
        ("MNE", _export_via_mne),                       # traag: leest de hele opname in
        ("edfio", _export_via_edfio),
    )
    fouten = []
    for naam, route in routes:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            route(edf_path, annotations, tmp_path)
            if not _is_edfplus(tmp_path):
                raise RuntimeError(f"{naam} schreef geen EDF+ (reserved-veld zonder 'EDF+')")
            os.replace(tmp_path, output_path)
            logger.info("EDF+ opgeslagen via %s: %s", naam, output_path)
            return output_path
        except Exception as exc:
            fouten.append(f"{naam}: {exc}")
            logger.warning("EDF+-export via %s mislukt: %s", naam, exc)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    if os.path.exists(output_path):
        os.remove(output_path)
    logger.error("Alle EDF+-exports mislukt: %s", "; ".join(fouten))
    raise RuntimeError("EDF+ export mislukt. " + ". ".join(fouten))


def _is_edfplus(path: str) -> bool:
    """Staat er "EDF+C" of "EDF+D" in het reserved-veld van de kop (byte 192–236)?

    Het versieveld (de eerste acht bytes) is bij EDF en EDF+ allebei "0" en zegt hier niets over.
    Tot 0.40.2 las de controle dat veld en keurde ze elk geldig EDF+-bestand af.
    """
    with open(path, "rb") as f:
        kop = f.read(256)
    return len(kop) == 256 and kop[192:197] in (b"EDF+C", b"EDF+D", b"BDF+C", b"BDF+D")


def _is_bdf(path: str) -> bool:
    """Een BDF begint met byte 0xFF gevolgd door "BIOSEMI"; een EDF met "0"."""
    with open(path, "rb") as f:
        return f.read(8) == b"\xffBIOSEMI"


def scored_extension(path: str) -> str:
    """Extensie waaronder het gescoorde bestand gedownload hoort te worden.

    Het bestand heet op de server altijd `{job_id}_scored.edf`. Van een 24-bits BDF-bron is de
    inhoud BDF+ (in 16-bits EDF+ zou een EEG 8 µV per stap krijgen), en een lezer die op de
    extensie afgaat moet dat weten.
    """
    return ".bdf" if _is_bdf(path) else ".edf"


# ═══════════════════════════════════════════════════════════════
# ANNOTATIE VERZAMELING
# ═══════════════════════════════════════════════════════════════

def _safe_str(text: str, max_len: int = 80) -> str:
    """Maak annotatie-tekst veilig voor EDF+: strip non-ASCII, limiteer lengte."""
    if not text:
        return ""
    # EDF+ annotaties: alleen printbare ASCII (32-126)
    cleaned = "".join(c if 32 <= ord(c) <= 126 else "?" for c in str(text))
    return cleaned[:max_len]


def _collect_annotations(results: dict) -> list[dict]:
    """Verzamel alle annotaties uit analyseresultaten."""
    annots = []

    # 1. Sleep staging (per 30s epoch)
    hypno = results.get("staging", {}).get("hypnogram", [])
    stage_labels = {
        "W": "Sleep stage W", "N1": "Sleep stage N1",
        "N2": "Sleep stage N2", "N3": "Sleep stage N3",
        "R": "Sleep stage R",
    }
    if results.get("is_polygraphy"):
        # Geen EEG, dus geen staging: dit hypnogram is het analysevenster ("N2" erbinnen, "W"
        # erbuiten). Als "Sleep stage N2" zou een viewer het als gescoorde slaap tonen. Wat hier
        # wél informatie is: welke stukken buiten de analyse vielen.
        start = None
        for i, stage in enumerate(list(hypno) + ["N2"]):
            if stage == "W" and start is None:
                start = i
            elif stage != "W" and start is not None:
                annots.append({
                    "onset": start * 30.0, "duration": (i - start) * 30.0,
                    "description": "Outside analysis window",
                })
                start = None
    else:
        for i, stage in enumerate(hypno):
            annots.append({
                "onset": i * 30.0, "duration": 30.0,
                "description": stage_labels.get(stage, f"Sleep stage {stage}"),
            })

    # 2. Respiratoire events
    type_labels = {
        "obstructive": "Obstructive apnea", "central": "Central apnea",
        "mixed": "Mixed apnea", "hypopnea": "Hypopnea",
        "hypopnea_central": "Central hypopnea",
        "hypopnea_obstructive": "Obstructive hypopnea",
    }
    for e in results.get("pneumo", {}).get("respiratory", {}).get("events", []):
        label = type_labels.get(e.get("type", ""), f"Resp ({e.get('type','')})")
        parts = [label]
        if e.get("desaturation_pct") is not None:
            parts.append(f"desat={e['desaturation_pct']}%")
        if e.get("confidence") is not None:
            parts.append(f"conf={e['confidence']}")
        annots.append({
            "onset": float(e.get("onset_s", 0)),
            "duration": float(e.get("duration_s", 10)),
            "description": " ".join(parts),
        })

    # 3. SpO2 desaturaties (max 200)
    for d in results.get("pneumo", {}).get("spo2", {}).get("desaturations", [])[:200]:
        annots.append({
            "onset": float(d.get("onset_s", 0)),
            "duration": float(d.get("duration_s", 5)),
            "description": f"SpO2 desaturation {d.get('drop_pct', '?')}%",
        })

    # 4. Arousals
    for a in results.get("pneumo", {}).get("arousal", {}).get("events", []):
        atype = a.get("type", "spontaneous")
        label = {"respiratory": "Arousal (respiratory)",
                 "rera": "RERA", "plm": "Arousal (PLM)"}.get(atype, "Arousal")
        annots.append({
            "onset": float(a.get("onset_s", 0)),
            "duration": float(a.get("duration_s", 3)),
            "description": label,
        })

    # 5. PLM events
    for lm in results.get("pneumo", {}).get("plm", {}).get("events", []):
        if lm.get("is_plm"):
            desc = "PLM" + (" (resp-assoc)" if lm.get("resp_associated") else "")
            annots.append({
                "onset": float(lm.get("onset_s", 0)),
                "duration": float(lm.get("duration_s", 2)),
                "description": desc,
            })

    # 6. Artefact epochs
    arts = results.get("artifacts", {})
    if arts.get("success"):
        for ep in [*(e.get("epoch", 0) for e in arts.get("artifact_epochs", [])),
                   *arts.get("tail_artifact_epochs", [])]:
            annots.append({
                "onset": ep * 30.0,
                "duration": 30.0, "description": "Artifact",
            })

    # 7. Positie-veranderingen (v0.8.11: arrow -> ASCII-safe)
    for change in results.get("pneumo", {}).get("position", {}).get("position_changes", []):
        annots.append({
            "onset": float(change.get("time_s", 0)),
            "duration": 0.0,
            "description": f"Position -> {change.get('to', '?')}",
        })

    # 8. Cheyne-Stokes
    csr = results.get("pneumo", {}).get("cheyne_stokes", {})
    if csr.get("csr_detected"):
        annots.append({
            "onset": 0.0, "duration": 0.0,
            "description": f"CSR detected (period={csr.get('periodicity_s','?')}s)",
        })

    annots.sort(key=lambda a: a["onset"])
    return annots


# ═══════════════════════════════════════════════════════════════
# EXPORT VIA EDFIO (PRIMAIR — SNEL)
# ═══════════════════════════════════════════════════════════════

def _export_via_edfio(edf_path: str, annotations: list[dict], output_path: str):
    """Laatste terugval: edfio leest de bron en schrijft ze terug als EDF+C met annotaties.

    De signalen gaan ongewijzigd mee. edfio schrijft alleen EDF+ als de annotaties aan de
    constructor worden meegegeven; `append_annotation` en `set_filetype`, waar deze route tot
    0.40.2 op rekende, bestaan in edfio 0.4 niet.
    """
    import edfio

    if _is_bdf(edf_path):
        # edfio leest de 24-bits samples als 16-bits en schrijft dan ruis met een geldige kop.
        raise RuntimeError("edfio kan een BDF-bron niet lezen")

    original = edfio.read_edf(edf_path)
    kop = {}
    for attr in ("patient", "recording", "starttime"):
        try:
            kop[attr] = getattr(original, attr)
        except Exception as e:  # noqa: BLE001 — een afwijkende kop mag de export niet stoppen
            logger.debug("edfio: kopveld '%s' niet overgenomen: %s", attr, e)

    edf_out = edfio.Edf(
        list(original.signals),
        annotations=[
            edfio.EdfAnnotation(float(a["onset"]), float(a["duration"]),
                                _safe_str(a["description"]))
            for a in annotations
        ],
        **kop,
    )
    edf_out.write(output_path)
    logger.info("edfio: %d annotaties geschreven", len(annotations))


# ═══════════════════════════════════════════════════════════════
# EXPORT VIA MNE (FALLBACK)
# ═══════════════════════════════════════════════════════════════

def _export_via_mne(edf_path: str, annotations: list[dict], output_path: str):
    """Fallback: MNE export (trager, vereist preload)."""
    import mne

    raw = read_raw_signal(edf_path, preload=True, verbose=False)
    raw.set_annotations(mne.Annotations([], [], []))

    if annotations:
        annot = mne.Annotations(
            onset=[a["onset"] for a in annotations],
            duration=[a["duration"] for a in annotations],
            description=[_safe_str(a["description"]) for a in annotations],
            orig_time=raw.info.get("meas_date"),
        )
        raw.set_annotations(annot)

    # Clip extreme waarden (voorkomt EDF write-fouten)
    data = raw.get_data()
    clip_val = 9999999
    for i in range(data.shape[0]):
        ch_min, ch_max = float(data[i].min()), float(data[i].max())
        if ch_min < -clip_val or ch_max > clip_val:
            data[i] = data[i].clip(-clip_val, clip_val)
    raw._data = data

    # v0.8.11 FIX: raw.export() werkt in MNE >=1.1
    # mne.export.export_raw() is verwijderd/verplaatst in nieuwere versies
    try:
        raw.export(output_path, fmt="edf", overwrite=True)
        return
    except (AttributeError, TypeError):
        pass

    # MNE <1.1: probeer mne.export.export_raw
    try:
        mne.export.export_raw(output_path, raw, fmt="edf", overwrite=True)
        return
    except (AttributeError, ImportError):
        pass

    # Ultieme fallback: pyedflib
    _export_via_pyedflib(raw, annotations, output_path)


def _export_via_pyedflib(raw, annotations: list[dict], output_path: str):
    """Ultieme fallback via pyedflib als MNE export niet beschikbaar is."""
    try:
        import pyedflib
    except ImportError:
        raise RuntimeError("Geen werkende EDF+ export beschikbaar (edfio/MNE/pyedflib)")

    n_channels = len(raw.ch_names)
    sf = raw.info["sfreq"]

    f = pyedflib.EdfWriter(output_path, n_channels, file_type=pyedflib.FILETYPE_EDFPLUS)
    try:
        data = raw.get_data()
        for i, ch_name in enumerate(raw.ch_names):
            f.setLabel(i, ch_name)
            f.setSamplefrequency(i, sf)
            ch_data = data[i]
            phys_max = float(np.max(np.abs(ch_data))) + 1.0
            f.setPhysicalMaximum(i, phys_max)
            f.setPhysicalMinimum(i, -phys_max)
            f.setDigitalMaximum(i, 32767)
            f.setDigitalMinimum(i, -32768)
            f.setPhysicalDimension(i, "uV")

        f.writeSamples(data)

        for a in annotations:
            f.writeAnnotation(
                float(a["onset"]),
                float(a["duration"]),
                _safe_str(a["description"]),
            )
    finally:
        f.close()
    logger.info("EDF+ opgeslagen via pyedflib fallback: %s", output_path)




def _export_via_pyedflib_from_file(edf_path: str, annotations: list[dict], output_path: str):
    """
    v0.8.11: Primaire EDF+ export via pyedflib.EdfReader + EdfWriter.

    Leest het originele EDF direct met pyedflib (niet via MNE) en schrijft
    EDF+C met behoud van originele signaalmetadata (physical dimensions,
    transducer types, prefiltering, physical/digital ranges).

    pyedflib is de enige library die betrouwbaar EDF+C schrijft met
    annotaties die zichtbaar zijn in EDFbrowser.
    """
    import pyedflib

    # Lees origineel
    reader = pyedflib.EdfReader(edf_path)
    try:
        n_channels = reader.signals_in_file
        logger.info("pyedflib: %d kanalen lezen uit %s", n_channels, os.path.basename(edf_path))

        # Schrijf EDF+C; van een 24-bits BDF-bron BDF+C, anders past het digitale bereik niet.
        is_bdf = reader.filetype in (pyedflib.FILETYPE_BDF, pyedflib.FILETYPE_BDFPLUS)
        writer = pyedflib.EdfWriter(
            output_path, n_channels,
            file_type=pyedflib.FILETYPE_BDFPLUS if is_bdf else pyedflib.FILETYPE_EDFPLUS)
        try:
            # Kopieer header-metadata
            try:
                writer.setPatientName(reader.getPatientName() or "")
            except Exception:
                pass
            try:
                writer.setRecordingAdditional(reader.getRecordingAdditional() or "")
            except Exception:
                pass
            try:
                writer.setStartdatetime(reader.getStartdatetime())
            except Exception:
                pass

            # Kopieer signaal-metadata per kanaal
            for i in range(n_channels):
                label = reader.getLabel(i)
                writer.setLabel(i, label)
                writer.setSamplefrequency(i, reader.getSampleFrequency(i))

                # Physical dimensions (units)
                try:
                    dim = reader.getPhysicalDimension(i)
                    if dim:
                        writer.setPhysicalDimension(i, dim)
                except Exception:
                    writer.setPhysicalDimension(i, "uV")

                # Physical/digital ranges
                try:
                    writer.setPhysicalMaximum(i, reader.getPhysicalMaximum(i))
                    writer.setPhysicalMinimum(i, reader.getPhysicalMinimum(i))
                    writer.setDigitalMaximum(i, reader.getDigitalMaximum(i))
                    writer.setDigitalMinimum(i, reader.getDigitalMinimum(i))
                except Exception:
                    # Fallback: bereken uit data
                    pass

                # Optionele metadata
                try:
                    writer.setTransducer(i, reader.getTransducer(i) or "")
                except Exception:
                    pass
                try:
                    writer.setPrefilter(i, reader.getPrefilter(i) or "")
                except Exception:
                    pass

            # Kopieer signaaldata
            # pyedflib.EdfWriter.writeSamples verwacht een lijst van arrays
            data_list = []
            for i in range(n_channels):
                data_list.append(reader.readSignal(i))

            writer.writeSamples(data_list)
            logger.info("pyedflib: %d kanalen geschreven", n_channels)

            # Annotaties toevoegen
            n_added = 0
            eerste_fout = None
            for a in annotations:
                try:
                    writer.writeAnnotation(
                        float(a["onset"]),
                        float(a["duration"]),
                        _safe_str(a["description"]),
                    )
                    n_added += 1
                except Exception as e:  # noqa: BLE001
                    if eerste_fout is None:
                        eerste_fout = e

            if eerste_fout is not None:
                logger.warning("pyedflib: %d van %d annotaties niet geschreven (eerste fout: %s)",
                               len(annotations) - n_added, len(annotations), eerste_fout)
            logger.info("pyedflib: %d/%d annotaties geschreven", n_added, len(annotations))

        finally:
            writer.close()
    finally:
        reader.close()

    if annotations and n_added == 0:
        raise RuntimeError(f"pyedflib schreef geen enkele van de {len(annotations)} annotaties")
