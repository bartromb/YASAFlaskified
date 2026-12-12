"""
pdf_report_additions.py — New PDF sections for generate_pdf_report.py
=====================================================================
YASAFlaskified v0.8.37

Adds 5 sections missing vs Medatec:
  1. Position × stage cross-table (sleep time + events + mean duration)
  2. Snoring × position × stage cross-table
  3. Stage-specific sleep latencies (N1, N2, N3, REM)
  4. ESS input field + OSAS score (if ESS provided)
  5. Conclusion/clinical notes placeholder

Integration:
  Import these functions in generate_pdf_report.py and call them
  at the appropriate point in the PDF build sequence.

  from pdf_report_additions import (
      draw_position_stage_table,
      draw_snoring_crosstab,
      draw_stage_latencies,
      draw_ess_section,
      draw_conclusion_section,
  )
"""

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

# ═══════════════════════════════════════════════════════════════
# Shared styles (adapt to match existing generate_pdf_report.py)
# ═══════════════════════════════════════════════════════════════

NAVY = colors.HexColor('#1A3A8F')
DGRAY = colors.HexColor('#6B7A99')
LIGHT_BG = colors.HexColor('#F4F6FA')
WHITE = colors.white
BLACK = colors.black

def _heading_style():
    styles = getSampleStyleSheet()
    return ParagraphStyle(
        'SectionHeading', parent=styles['Heading2'],
        fontSize=11, textColor=NAVY, spaceAfter=4*mm,
        spaceBefore=6*mm,
    )

def _subheading_style():
    styles = getSampleStyleSheet()
    return ParagraphStyle(
        'SubHeading', parent=styles['Heading3'],
        fontSize=9.5, textColor=NAVY, spaceAfter=2*mm,
        spaceBefore=4*mm,
    )

def _body_style():
    styles = getSampleStyleSheet()
    return ParagraphStyle(
        'BodyText', parent=styles['Normal'],
        fontSize=8.5, leading=11, textColor=BLACK,
    )

def _cell_style(bold=False, align='center', size=8):
    return ParagraphStyle(
        'Cell', fontSize=size, leading=size+2,
        alignment={'left': TA_LEFT, 'center': TA_CENTER,
                   'right': TA_RIGHT}[align],
        fontName='Helvetica-Bold' if bold else 'Helvetica',
    )

def _make_table(data, col_widths=None, header_rows=1):
    """Create a styled table with standard formatting."""
    t = Table(data, colWidths=col_widths, repeatRows=header_rows)
    style_cmds = [
        ('BACKGROUND', (0, 0), (-1, header_rows-1), NAVY),
        ('TEXTCOLOR', (0, 0), (-1, header_rows-1), WHITE),
        ('FONTNAME', (0, 0), (-1, header_rows-1), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('ALIGN', (0, 0), (0, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#C8D0E0')),
        ('ROWBACKGROUNDS', (0, header_rows), (-1, -1),
         [WHITE, LIGHT_BG]),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
    ]
    t.setStyle(TableStyle(style_cmds))
    return t


# ═══════════════════════════════════════════════════════════════
# 1. POSITION × STAGE CROSS-TABLE
# ═══════════════════════════════════════════════════════════════
#
# Tot 0.40.3 verscheen geen van de drie tabellen hieronder ooit: de aanroeper las
# `results["hypnogram"]`, een sleutel die niet bestaat, en de tabellen zelf lazen
# `position["epochs"]`, `snore["epochs"]` en `event["position"]`, die psgscoring niet levert.
# Ze lezen nu wat er werkelijk in het resultaat staat: `staging.hypnogram`,
# `position.pos_per_epoch` (codes; 2 = ruglig), `snore.rms_1s` en `event["epoch"]`.

SUPINE_CODE = 2          # psgscoring.ancillary: 0 Prone, 1 Left, 2 Supine, 3 Right, 4 Upright
_CELLEN = ('nrem_supine', 'nrem_nonsupine', 'rem_supine', 'rem_nonsupine')


def _is_ahi_event(ev) -> bool:
    """Apneus en hypopneeën, zoals `n_ah_total` van psgscoring ze telt."""
    soort = str(ev.get('type', '')).lower()
    return soort in ('obstructive', 'central', 'mixed') or soort.startswith('hypopnea')


def _cel(stage, pos):
    """Celsleutel voor een epoch, of None (waak, of houding onbekend)."""
    if stage not in ('N1', 'N2', 'N3', 'R'):
        return None
    try:
        code = int(pos)
    except (TypeError, ValueError):
        return None
    return ('rem' if stage == 'R' else 'nrem') + \
           ('_supine' if code == SUPINE_CODE else '_nonsupine')


def compute_position_stage_crosstab(events, hypno, pos_per_epoch,
                                    artifact_epochs=None, min_minutes=15.0):
    """Respiratoire events per NREM/REM × ruglig/niet-ruglig.

    De slaaptijd per cel telt slaapepochs zonder artefact, zoals de noemer van de AHI. Een event
    hoort bij het epoch waarin het begint. Onder `min_minutes` slaaptijd bestaat de index van een
    cel niet (None): één event in twee minuten is geen 30 per uur.
    """
    art = set(artifact_epochs or ())
    cellen = {k: {'epochs': 0, 'dur': []} for k in _CELLEN}
    per_epoch = {}
    for i, stage in enumerate(hypno):
        if i in art or i >= len(pos_per_epoch):
            continue
        k = _cel(stage, pos_per_epoch[i])
        if k:
            cellen[k]['epochs'] += 1
            per_epoch[i] = k
    for ev in events:
        if not _is_ahi_event(ev):
            continue
        try:
            ep = int(ev.get('epoch', float(ev.get('onset_s', -1)) // 30))
        except (TypeError, ValueError):
            continue
        k = per_epoch.get(ep)
        if k:
            cellen[k]['dur'].append(float(ev.get('duration_s', ev.get('duration', 0)) or 0))

    uit = {}
    for k, c in cellen.items():
        minuten = c['epochs'] * 0.5
        n = len(c['dur'])
        uit[k] = {
            'sleep_min': minuten,
            'n_events': n,
            'mean_dur': round(sum(c['dur']) / n, 1) if n else None,
            'ahi': round(n / (minuten / 60), 1) if minuten >= min_minutes else None,
        }
    return uit


def draw_position_stage_table(story, events, hypno, position_data,
                              artifact_epochs=None, unit_per_hour='/h', t=None):
    """Tabel houding × slaapstadium. Tekent niets als er geen houding per epoch is."""
    tr = t if t else lambda x, **kw: x
    pos = (position_data or {}).get('pos_per_epoch') or []
    if not pos or not hypno:
        return False
    drempel = float(((position_data or {}).get('summary') or {})
                    .get('min_minutes_for_index') or 15.0)
    ct = compute_position_stage_crosstab(events, hypno, pos, artifact_epochs, drempel)
    if not any(c['sleep_min'] for c in ct.values()):
        return False

    def _g(v, fmt='{:.1f}'):
        return fmt.format(v) if v is not None else '—'

    story.append(Paragraph(
        tr('pdf_pos_stage_title'),
        _subheading_style()))
    data = [['', tr('NREM supine'), tr('NREM non-supine'),
             tr('REM supine'), tr('REM non-supine')]]
    data.append([tr('Sleep time (min)')] + [_g(ct[k]['sleep_min'], '{:.0f}') for k in _CELLEN])
    data.append([tr('Respiratory events')] + [str(ct[k]['n_events']) for k in _CELLEN])
    data.append([tr('Mean duration (s)')] + [_g(ct[k]['mean_dur']) for k in _CELLEN])
    data.append([f"{tr('AHI')} ({unit_per_hour})"] + [_g(ct[k]['ahi']) for k in _CELLEN])

    col_w = [38*mm, 30*mm, 34*mm, 28*mm, 34*mm]
    story.append(KeepTogether([_make_table(data, col_widths=col_w)]))
    if any(c['ahi'] is None for c in ct.values()):
        story.append(Paragraph(
            tr('— : less than {n} min of sleep in this cell; no index.').format(n=f"{drempel:.0f}"),
            ParagraphStyle('CtNote', fontSize=7, leading=9, textColor=DGRAY)))
    story.append(Spacer(1, 3*mm))
    return True


# ═══════════════════════════════════════════════════════════════
# 2. SNORING CROSS-TABLE
# ═══════════════════════════════════════════════════════════════

def compute_snoring_crosstab(rms_1s, hypno, pos_per_epoch):
    """Aandeel van de slaaptijd met snurken per NREM/REM × ruglig/niet-ruglig.

    Zelfde definitie als `analyze_snore` in psgscoring: een seconde telt als snurken wanneer
    haar RMS boven het 60e percentiel van de hele opname ligt.
    """
    rms = [float(v) for v in (rms_1s or [])]
    if not rms:
        return None
    gesorteerd = sorted(rms)
    # lineaire interpolatie, zoals numpy.percentile
    pos60 = 0.6 * (len(gesorteerd) - 1)
    lo = int(pos60)
    hi = min(lo + 1, len(gesorteerd) - 1)
    drempel = gesorteerd[lo] + (gesorteerd[hi] - gesorteerd[lo]) * (pos60 - lo)

    cellen = {k: {'snore': 0, 'total': 0} for k in _CELLEN}
    for i, stage in enumerate(hypno):
        if i >= len(pos_per_epoch):
            break
        k = _cel(stage, pos_per_epoch[i])
        if not k:
            continue
        stuk = rms[i * 30:(i + 1) * 30]
        cellen[k]['total'] += len(stuk)
        cellen[k]['snore'] += sum(1 for v in stuk if v > drempel)
    return cellen


def draw_snoring_crosstab(story, snore_data, hypno, position_data, t=None):
    """Tabel snurken × houding × stadium. Tekent niets zonder snurksignaal of houding."""
    tr = t if t else lambda x, **kw: x
    pos = (position_data or {}).get('pos_per_epoch') or []
    cellen = compute_snoring_crosstab((snore_data or {}).get('rms_1s'), hypno, pos) \
        if pos and hypno else None
    if not cellen or not any(c['total'] for c in cellen.values()):
        return False

    def pct(*keys):
        tot = sum(cellen[k]['total'] for k in keys)
        if tot < 60:                      # minder dan een minuut: geen percentage
            return '—'
        return f"{sum(cellen[k]['snore'] for k in keys) / tot * 100:.0f} %"

    story.append(Paragraph(
        tr('Snoring by sleep stage and body position'),
        _subheading_style()))
    data = [
        ['', tr('Supine'), tr('Non-supine')],
        ['NREM', pct('nrem_supine'), pct('nrem_nonsupine')],
        ['REM', pct('rem_supine'), pct('rem_nonsupine')],
        ['TST', pct('nrem_supine', 'rem_supine'), pct('nrem_nonsupine', 'rem_nonsupine')],
    ]
    story.append(KeepTogether([_make_table(data, col_widths=[38*mm, 35*mm, 35*mm])]))
    story.append(Paragraph(
        tr('Share of sleep time with snoring.'),
        ParagraphStyle('SnNote', fontSize=7, leading=9, textColor=DGRAY)))
    story.append(Spacer(1, 3*mm))
    return True


# ═══════════════════════════════════════════════════════════════
# 3. STAGE-SPECIFIC SLEEP LATENCIES
# ═══════════════════════════════════════════════════════════════

def compute_stage_latencies(hypno):
    """Latentie tot het eerste epoch van elk stadium, in minuten.

    Per stadium twee getallen: vanaf het begin van de opname (zo rekent YASA `Lat_REM`, de
    REM-latentie in de AASM-tabel van het verslag) en vanaf het inslapen (de AASM-definitie van
    de REM-latentie). None als het stadium niet voorkomt.
    """
    onset = next((i for i, s in enumerate(hypno) if s in ('N1', 'N2', 'N3', 'R')), None)
    uit = {}
    for doel in ('N1', 'N2', 'N3', 'R'):
        eerste = next((i for i, s in enumerate(hypno) if s == doel), None)
        if eerste is None or onset is None:
            uit[doel] = None
        else:
            uit[doel] = {'from_start': round(eerste * 0.5, 1),
                         'from_onset': round((eerste - onset) * 0.5, 1)}
    return uit


def draw_stage_latencies(story, hypno, t=None):
    """Tabel met de latentie per stadium. Tekent niets als er geen slaap is."""
    tr = t if t else lambda x, **kw: x
    lats = compute_stage_latencies(hypno)
    if not any(lats.values()):
        return False

    story.append(Paragraph(tr('Sleep latencies'), _subheading_style()))
    data = [[tr('Stage'), tr('From recording start (min)'), tr('From sleep onset (min)')]]
    for stage, label in (('N1', 'N1'), ('N2', 'N2'), ('N3', 'N3'), ('R', 'REM')):
        v = lats[stage]
        data.append([label,
                     f"{v['from_start']:.1f}" if v else '—',
                     f"{v['from_onset']:.1f}" if v else '—'])
    story.append(KeepTogether([_make_table(data, col_widths=[30*mm, 45*mm, 45*mm])]))
    story.append(Spacer(1, 3*mm))
    return True


# ═══════════════════════════════════════════════════════════════
# 4. ESS + OSAS SCORE
# ═══════════════════════════════════════════════════════════════

def compute_osas_score(results, ess=None):
    """
    Compute the OSAS severity score from pipeline results.

    O = Oxygen deficit (hypoxic burden)
    S = Sleep disruption (arousal index)
    A = Apnea frequency (AHI)
    S = Symptoms (ESS)

    Returns:
        dict with O, S_sleep, A, S_symp, total, label, modifiers
    """
    # O — hypoxic burden
    hb = 0
    hb_data = results.get('hypoxic_burden', {})
    if isinstance(hb_data, dict):
        hb = hb_data.get('hypoxic_burden', 0) or 0
    if hb < 20:
        O = 0
    elif hb < 50:
        O = 1
    elif hb <= 73:
        O = 2
    else:
        O = 3

    # S — arousal index (lives in arousal.summary, NOT respiratory.summary)
    ari = 0
    arousal_data = results.get('arousal', {})
    arousal_summary = arousal_data.get('summary', {}) if isinstance(arousal_data, dict) else {}
    ari = float(arousal_summary.get('arousal_index', 0) or 0)
    if ari < 10:
        S_sleep = 0
    elif ari < 25:
        S_sleep = 1
    elif ari < 50:
        S_sleep = 2
    else:
        S_sleep = 3

    # A — AHI (lives in respiratory.summary)
    resp = results.get('respiratory', {})
    summary = resp.get('summary', {}) if isinstance(resp, dict) else {}
    ahi = float(summary.get('ahi_total', summary.get('ahi', 0)) or 0)
    if ahi < 5:
        A = 0
    elif ahi < 15:
        A = 1
    elif ahi < 30:
        A = 2
    else:
        A = 3

    # S — symptoms (ESS)
    S_symp = None
    if ess is not None:
        if ess < 8:
            S_symp = 0
        elif ess < 11:
            S_symp = 1
        elif ess < 16:
            S_symp = 2
        else:
            S_symp = 3

    # Modifiers
    modifiers = []
    sup_ahi = summary.get('ahi_supine', 0) or 0
    nonsup_ahi = summary.get('ahi_nonsupine', 0) or 0
    if nonsup_ahi > 0 and sup_ahi / nonsup_ahi >= 2.0:
        modifiers.append('p')

    rem_ahi = summary.get('ahi_rem', 0) or 0
    nrem_ahi = summary.get('ahi_nrem', 0) or 0
    if nrem_ahi > 0 and rem_ahi / nrem_ahi >= 2.0:
        modifiers.append('r')

    # Beide sleutels hierboven bestonden niet, dus deze modifier kon NOOIT
    # afgaan: `summary` kent `central_index`, niet `cahi`/`cai`, en
    # `csr_detected` leeft in results["cheyne_stokes"], niet in de summary.
    # De 'r'-modifier erboven werkt wel (ahi_rem/ahi_nrem bestaan), en dat is
    # waarom het niemand opviel. Dit blok rendert overigens niet: sinds v0.15.0
    # staat de OSAS-scoretabel default uit omdat ze niet gevalideerd is.
    cai = summary.get('central_index', 0) or 0
    csr = bool((results.get('cheyne_stokes') or {}).get('csr_detected', False))
    if cai > 5 or csr:
        modifiers.append('c')

    # Build label
    s_symp_str = str(S_symp) if S_symp is not None else '?'
    label = f"O{O}S{S_sleep}A{A}S{s_symp_str}"
    if modifiers:
        label += '-' + ','.join(modifiers)

    total = O + S_sleep + A + (S_symp if S_symp is not None else 0)
    total = total if S_symp is not None else None

    return {
        'O': O, 'S_sleep': S_sleep, 'A': A, 'S_symp': S_symp,
        'total': total,
        'label': label,
        'modifiers': modifiers,
        'hb_value': round(hb, 1),
        'ari_value': round(ari, 1),
        'ahi_value': round(ahi, 1),
        'ess_value': ess,
    }


def draw_ess_section(story, results, ess=None, t=None, include_severity_profile=False):
    """
    Draw ESS input and (optionally) the OSAS severity-profile score section.

    Args:
        ess: Epworth Sleepiness Scale score (0-24), or None if unknown
        include_severity_profile: v0.15.0 — the O-S-A-S "OSAS severity profile"
            score table is not a validated severity instrument and is OFF by
            default in the clinical PDF. Only the ESS line is rendered.
    """
    tr = t if t else lambda x, **kw: x

    story.append(Paragraph(
        tr('Symptom assessment (ESS)'),
        _heading_style()))

    # ESS
    if ess is not None:
        ess_text = f"<b>Epworth Sleepiness Score (ESS):</b> {ess}/24"
        if ess < 8:
            ess_text += f"  ({tr('normal')})"
        elif ess < 11:
            ess_text += f"  ({tr('mild sleepiness')})"
        elif ess < 16:
            ess_text += f"  ({tr('moderate sleepiness')})"
        else:
            ess_text += f"  ({tr('severe sleepiness')})"
    else:
        ess_text = f"<b>Epworth Sleepiness Score (ESS):</b> " \
                   f"{tr('not provided')}"

    story.append(Paragraph(ess_text, _body_style()))
    story.append(Spacer(1, 3*mm))

    # v0.15.0: OSAS severity-profile score table off by default (not validated).
    if not include_severity_profile:
        return

    # OSAS score
    score = compute_osas_score(results, ess=ess)

    story.append(Paragraph(
        tr('OSAS severity profile'),
        _subheading_style()))

    data = [
        [tr('Dimension'), tr('Metric'), tr('Value'),
         tr('Grade (0-3)')],
        ['O — ' + tr('Oxygen deficit'),
         tr('Hypoxic burden'), f"{score['hb_value']} %·min/h",
         str(score['O'])],
        ['S — ' + tr('Sleep disruption'),
         tr('Arousal index'), f"{score['ari_value']}/h",
         str(score['S_sleep'])],
        ['A — ' + tr('Apnea frequency'),
         'AHI', f"{score['ahi_value']}/h",
         str(score['A'])],
        ['S — ' + tr('Symptoms'),
         'ESS',
         f"{score['ess_value']}/24" if score['ess_value'] is not None
         else '?',
         str(score['S_symp']) if score['S_symp'] is not None else '?'],
    ]

    col_w = [40*mm, 32*mm, 32*mm, 25*mm]
    tbl = _make_table(data, col_widths=col_w)
    story.append(KeepTogether([tbl]))
    story.append(Spacer(1, 2*mm))

    # Score summary line
    mod_str = ''
    if score['modifiers']:
        mod_str = '  Modifiers: ' + ', '.join(
            {'p': tr('positional'), 'r': tr('REM-dominant'),
             'c': tr('central component')}[m]
            for m in score['modifiers']
        )

    # Score summary line — v0.8.37: N/A total when ESS missing
    if score['total'] is not None:
        _total_str = f"{score['total']}/12"
    else:
        _total_str = "N/A"

    story.append(Paragraph(
        f"<b>{tr('OSAS code')}: {score['label']}</b>  "
        f"({tr('total')}: {_total_str}){mod_str}",
        _body_style()))
    story.append(Spacer(1, 3*mm))


# ═══════════════════════════════════════════════════════════════
# 5. CONCLUSION / CLINICAL NOTES PLACEHOLDER
# ═══════════════════════════════════════════════════════════════

def draw_conclusion_section(story, clinical_notes=None, t=None):
    """
    Draw the conclusion section with optional pre-filled notes.

    In the web UI, this maps to the report editor fields.
    In the PDF, it provides structure for physician review.
    """
    tr = t if t else lambda x, **kw: x

    story.append(Paragraph(
        tr('Clinical assessment'),
        _heading_style()))

    sections = [
        ('a', tr('Overall assessment'), ''),
        ('b', tr('Conclusion'), ''),
        ('c', tr('Recommendations'), ''),
    ]

    for letter, label, default_text in sections:
        text = default_text
        if clinical_notes and isinstance(clinical_notes, dict):
            text = clinical_notes.get(label.lower(),
                   clinical_notes.get(letter, default_text))

        story.append(Paragraph(
            f"<b>{letter}. {label}:</b>", _body_style()))

        if text:
            story.append(Paragraph(text, _body_style()))
        else:
            # Empty lines for handwritten notes if printed
            story.append(Spacer(1, 12*mm))

        story.append(Spacer(1, 2*mm))

    # Signature lines
    story.append(Spacer(1, 8*mm))
    story.append(Paragraph(
        '___________________________________&nbsp;&nbsp;&nbsp;&nbsp;'
        '&nbsp;&nbsp;&nbsp;&nbsp;'
        '_______________',
        _body_style()))
    story.append(Paragraph(
        f'{tr("Physician signature")}'
        '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;'
        '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;'
        '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;'
        '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;'
        f'{tr("Date")}',
        ParagraphStyle('Sig', fontSize=7.5, textColor=DGRAY)))
    story.append(Spacer(1, 4*mm))


# ═══════════════════════════════════════════════════════════════
# 6. SpO2 SATURATION BANDS (detailed breakdown)
# ═══════════════════════════════════════════════════════════════

def draw_spo2_bands(story, spo2_summary, tib_min, t=None):
    """
    Draw time-in-saturation-bands table (like Medatec).

    Args:
        spo2_summary: dict from psgscoring SpO2 analysis
        tib_min: time in bed (minutes)
    """
    tr = t if t else lambda x, **kw: x

    story.append(Paragraph(
        tr('Time in saturation bands'),
        _subheading_style()))

    # Define bands
    bands = [
        ('95-100%', 'time_95_100_min', 'pct_95_100'),
        ('90-95%',  'time_90_95_min',  'pct_90_95'),
        ('80-90%',  'time_80_90_min',  'pct_80_90'),
        ('70-80%',  'time_70_80_min',  'pct_70_80'),
        ('<70%',    'time_below_70_min', 'pct_below_70'),
    ]

    # De pct_*-velden uit psgscoring zijn % van de SLAAPTIJD (spo2.py deelt
    # door total_sleep_s); het label zei "% of recording" en op rapport
    # 91a67fa3 telden de banden daardoor op tot 94% "van de opname" bij een
    # slaapefficiëntie van 49%. Label en fallback-noemer volgen nu de bron.
    data = [[tr('SpO₂ range'), tr('Duration (min)'),
             tr('% of sleep time (TST)')]]

    _tst_min = None
    try:
        _tst_s = spo2_summary.get('total_sleep_s')
        _tst_min = float(_tst_s) / 60.0 if _tst_s else None
    except (TypeError, ValueError):
        _tst_min = None

    for label, time_key, pct_key in bands:
        minutes = spo2_summary.get(time_key, 0)
        pct = spo2_summary.get(pct_key)
        if pct is None and _tst_min:
            pct = round(minutes / _tst_min * 100, 1)
        elif pct is None and tib_min > 0:
            # Oudere resultaten zonder total_sleep_s: TIB is dan de best
            # beschikbare noemer; iets te lage percentages, zelfde label.
            pct = round(minutes / tib_min * 100, 1)
        data.append([
            label,
            f"{minutes:.1f}" if minutes else '0.0',
            f"{pct:.1f}%" if pct is not None else '0.0%',
        ])

    col_w = [30*mm, 35*mm, 35*mm]
    tbl = _make_table(data, col_widths=col_w)
    story.append(KeepTogether([tbl]))
    story.append(Spacer(1, 3*mm))
