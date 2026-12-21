"""Standaardbesluiten en parametertekst voor het besluitveld.

De besluiten volgen de standaardbesluiten van de kliniek (21-12-2026): tien besluiten met
ICD-10-code, aangevuld met de twee bouwstenen die er al waren (insomnie, gewichtsreductie).
Het zijn keuzes naast het tekstvak; de arts voegt ze in en past ze aan. Het automatische
voorstel blijft de beschrijvende zin van het verslag (`descriptive_conclusion`).

Vertalingen FR, EN en DE zijn niet door een moedertaalspreker nagelezen.
"""
from __future__ import annotations

from result_shape import rem_latency_from_onset, split_state
from study_type import is_polygraphy, is_titration

_OSAS = "G47.33"

STANDARD_CONCLUSIONS: dict[str, dict] = {
    "normal": {
        "icd10": None,
        "title": {"nl": "Normale polysomnografie", "fr": "Polysomnographie normale",
                  "en": "Normal polysomnography", "de": "Normale Polysomnographie"},
        "text": {
            "nl": "De polysomnografie toont een normale slaaparchitectuur en normale respiratoire parameters. Totale slaapduur, slaapefficiëntie, slaaplatentie, REM-latentie, arousal-index, verdeling van de slaapstadia, AHI (< 5/u), zuurstofsaturatie en PLM-index (< 15/u) vallen binnen de referentiewaarden. Geen aanwijzingen voor obstructieve of centrale slaapapneu, periodieke beenbewegingen of een andere relevante slaapstoornis.",
            "fr": "La polysomnographie montre une architecture du sommeil normale et des paramètres respiratoires normaux. La durée totale de sommeil, l'efficacité du sommeil, la latence d'endormissement, la latence du sommeil paradoxal, l'index de micro-éveils, la répartition des stades, l'IAH (< 5/h), la saturation en oxygène et l'index de MPJ (< 15/h) se situent dans les valeurs de référence. Pas d'argument pour une apnée du sommeil obstructive ou centrale, des mouvements périodiques des jambes ou un autre trouble du sommeil pertinent.",
            "en": "Polysomnography shows normal sleep architecture and normal respiratory parameters. Total sleep time, sleep efficiency, sleep latency, REM latency, arousal index, sleep stage distribution, AHI (< 5/h), oxygen saturation and PLM index (< 15/h) are within reference values. No evidence of obstructive or central sleep apnea, periodic limb movements or another relevant sleep disorder.",
            "de": "Die Polysomnographie zeigt eine normale Schlafarchitektur und normale respiratorische Parameter. Gesamtschlafzeit, Schlafeffizienz, Einschlaflatenz, REM-Latenz, Arousal-Index, Verteilung der Schlafstadien, AHI (< 5/h), Sauerstoffsättigung und PLM-Index (< 15/h) liegen im Referenzbereich. Kein Hinweis auf eine obstruktive oder zentrale Schlafapnoe, periodische Beinbewegungen oder eine andere relevante Schlafstörung.",
        },
    },
    "mild_osas": {
        "icd10": _OSAS,
        "title": {"nl": "Mild obstructief slaapapneusyndroom", "fr": "SAOS léger",
                  "en": "Mild obstructive sleep apnea syndrome", "de": "Leichtes obstruktives Schlafapnoe-Syndrom"},
        "text": {
            "nl": "Mild obstructief slaapapneusyndroom (AHI 5–15/u): herhaalde obstructieve apneus en hypopneus met behouden ademhalingsinspanning en incidentele desaturaties. Klinisch relevant bij klachten (slaperigheid, vermoeidheid, snurken) of comorbiditeit. Behandeling: leefstijladvies, positietherapie of een mandibulair repositieapparaat (MRA); CPAP bij aanhoudende klachten.",
            "fr": "Syndrome d'apnées obstructives du sommeil léger (IAH 5–15/h) : apnées et hypopnées obstructives répétées avec effort respiratoire conservé et désaturations occasionnelles. Cliniquement pertinent en cas de plaintes (somnolence, fatigue, ronflement) ou de comorbidité. Traitement : conseils d'hygiène de vie, thérapie positionnelle ou orthèse d'avancée mandibulaire (OAM) ; CPAP en cas de plaintes persistantes.",
            "en": "Mild obstructive sleep apnea syndrome (AHI 5–15/h): repeated obstructive apneas and hypopneas with preserved respiratory effort and occasional desaturations. Clinically relevant with symptoms (sleepiness, fatigue, snoring) or comorbidity. Treatment: lifestyle advice, positional therapy or a mandibular advancement device (MAD); CPAP if symptoms persist.",
            "de": "Leichtes obstruktives Schlafapnoe-Syndrom (AHI 5–15/h): wiederholte obstruktive Apnoen und Hypopnoen bei erhaltener Atemanstrengung und gelegentlichen Entsättigungen. Klinisch relevant bei Beschwerden (Schläfrigkeit, Müdigkeit, Schnarchen) oder Komorbidität. Therapie: Lebensstilberatung, Lagetherapie oder Unterkieferprotrusionsschiene (UPS); CPAP bei anhaltenden Beschwerden.",
        },
    },
    "moderate_osas": {
        "icd10": _OSAS,
        "title": {"nl": "Matig obstructief slaapapneusyndroom", "fr": "SAOS modéré",
                  "en": "Moderate obstructive sleep apnea syndrome", "de": "Mittelschweres obstruktives Schlafapnoe-Syndrom"},
        "text": {
            "nl": "Matig obstructief slaapapneusyndroom (AHI 15–30/u): herhaalde obstructieve apneus en hypopneus met relevante desaturaties. Behandeling is aanbevolen bij klachten of risicofactoren: CPAP als eerste keuze, een mandibulair repositieapparaat (MRA) bij CPAP-intolerantie, met leefstijladvies en positietherapie als aanvulling.",
            "fr": "Syndrome d'apnées obstructives du sommeil modéré (IAH 15–30/h) : apnées et hypopnées obstructives répétées avec désaturations pertinentes. Un traitement est recommandé en cas de plaintes ou de facteurs de risque : CPAP en premier choix, orthèse d'avancée mandibulaire (OAM) en cas d'intolérance à la CPAP, avec conseils d'hygiène de vie et thérapie positionnelle en complément.",
            "en": "Moderate obstructive sleep apnea syndrome (AHI 15–30/h): repeated obstructive apneas and hypopneas with relevant desaturations. Treatment is recommended with symptoms or risk factors: CPAP as first choice, a mandibular advancement device (MAD) if CPAP is not tolerated, with lifestyle advice and positional therapy as adjuncts.",
            "de": "Mittelschweres obstruktives Schlafapnoe-Syndrom (AHI 15–30/h): wiederholte obstruktive Apnoen und Hypopnoen mit relevanten Entsättigungen. Eine Therapie wird bei Beschwerden oder Risikofaktoren empfohlen: CPAP als erste Wahl, Unterkieferprotrusionsschiene (UPS) bei CPAP-Unverträglichkeit, ergänzt durch Lebensstilberatung und Lagetherapie.",
        },
    },
    "severe_osas": {
        "icd10": _OSAS,
        "title": {"nl": "Manifest obstructief slaapapneusyndroom", "fr": "SAOS sévère",
                  "en": "Severe obstructive sleep apnea syndrome", "de": "Schweres obstruktives Schlafapnoe-Syndrom"},
        "text": {
            "nl": "Manifest obstructief slaapapneusyndroom (AHI > 30/u): frequente obstructieve apneus en hypopneus met significante desaturaties. Behandeling met CPAP is geïndiceerd; bij intolerantie een alternatief in overleg (MRA, KNO-evaluatie).",
            "fr": "Syndrome d'apnées obstructives du sommeil sévère (IAH > 30/h) : apnées et hypopnées obstructives fréquentes avec désaturations significatives. Un traitement par CPAP est indiqué ; en cas d'intolérance, une alternative à discuter (OAM, évaluation ORL).",
            "en": "Severe obstructive sleep apnea syndrome (AHI > 30/h): frequent obstructive apneas and hypopneas with significant desaturations. CPAP treatment is indicated; if not tolerated, an alternative to be discussed (MAD, ENT evaluation).",
            "de": "Schweres obstruktives Schlafapnoe-Syndrom (AHI > 30/h): häufige obstruktive Apnoen und Hypopnoen mit signifikanten Entsättigungen. Eine CPAP-Therapie ist indiziert; bei Unverträglichkeit eine Alternative nach Absprache (UPS, HNO-Evaluation).",
        },
    },
    "plms": {
        "icd10": "G47.61",
        "title": {"nl": "Periodieke beenbewegingen (PLMS/RLS)", "fr": "Mouvements périodiques des jambes (MPJS/SJSR)",
                  "en": "Periodic limb movements (PLMS/RLS)", "de": "Periodische Beinbewegungen (PLMS/RLS)"},
        "text": {
            "nl": "Frequente periodieke beenbewegingen tijdens de slaap (PLM-index ≥ 15/u), mogelijk in het kader van een restless legs syndroom; klinische correlatie is nodig. Suggestie: ijzerstatus (ferritine) controleren en bij ferritine < 75 µg/L ijzersuppletie; bij aanhoudende klachten medicamenteuze behandeling overwegen.",
            "fr": "Mouvements périodiques des jambes fréquents pendant le sommeil (index de MPJ ≥ 15/h), possiblement dans le cadre d'un syndrome des jambes sans repos ; une corrélation clinique est nécessaire. Suggestion : contrôler le statut en fer (ferritine) et supplémenter si ferritine < 75 µg/L ; en cas de plaintes persistantes, envisager un traitement médicamenteux.",
            "en": "Frequent periodic limb movements during sleep (PLM index ≥ 15/h), possibly in the context of restless legs syndrome; clinical correlation is needed. Suggestion: check iron status (ferritin) and supplement if ferritin < 75 µg/L; consider pharmacotherapy if symptoms persist.",
            "de": "Häufige periodische Beinbewegungen im Schlaf (PLM-Index ≥ 15/h), möglicherweise im Rahmen eines Restless-Legs-Syndroms; eine klinische Korrelation ist erforderlich. Empfehlung: Eisenstatus (Ferritin) prüfen und bei Ferritin < 75 µg/L substituieren; bei anhaltenden Beschwerden eine medikamentöse Therapie erwägen.",
        },
    },
    "bruxism": {
        "icd10": "G47.63",
        "title": {"nl": "Bruxisme", "fr": "Bruxisme", "en": "Bruxism", "de": "Bruxismus"},
        "text": {
            "nl": "Episodes van slaapgebonden bruxisme, gekenmerkt door verhoogde masseter-EMG-activiteit tijdens de slaap (ICSD-3-TR). Klinische correlatie met klachten en risicofactoren is nodig.",
            "fr": "Épisodes de bruxisme lié au sommeil, caractérisés par une activité EMG massétérine accrue pendant le sommeil (ICSD-3-TR). Une corrélation clinique avec les plaintes et les facteurs de risque est nécessaire.",
            "en": "Episodes of sleep-related bruxism, characterised by increased masseter EMG activity during sleep (ICSD-3-TR). Clinical correlation with symptoms and risk factors is needed.",
            "de": "Episoden von schlafbezogenem Bruxismus, gekennzeichnet durch erhöhte Masseter-EMG-Aktivität im Schlaf (ICSD-3-TR). Eine klinische Korrelation mit Beschwerden und Risikofaktoren ist erforderlich.",
        },
    },
    "cpap_controlled": {
        "icd10": f"{_OSAS}, status na behandeling",
        "icd10_note": {"nl": "status na behandeling", "fr": "état après traitement",
                       "en": "status post treatment", "de": "Zustand nach Behandlung"},
        "title": {"nl": "Goede controle van OSAS onder CPAP", "fr": "SAOS bien contrôlé sous CPAP",
                  "en": "OSAS well controlled on CPAP", "de": "OSAS unter CPAP gut kontrolliert"},
        "text": {
            "nl": "Controlepolysomnografie onder CPAP: residuele AHI < 5/u, geen significante apneus, hypopneus of desaturaties en een normale slaaparchitectuur. Dit wijst op een goede controle van het obstructief slaapapneusyndroom.",
            "fr": "Polysomnographie de contrôle sous CPAP : IAH résiduel < 5/h, pas d'apnées, d'hypopnées ni de désaturations significatives et une architecture du sommeil normale. Cela indique un bon contrôle du syndrome d'apnées obstructives du sommeil.",
            "en": "Control polysomnography on CPAP: residual AHI < 5/h, no significant apneas, hypopneas or desaturations and normal sleep architecture. This indicates good control of the obstructive sleep apnea syndrome.",
            "de": "Kontroll-Polysomnographie unter CPAP: residualer AHI < 5/h, keine signifikanten Apnoen, Hypopnoen oder Entsättigungen und eine normale Schlafarchitektur. Dies spricht für eine gute Kontrolle des obstruktiven Schlafapnoe-Syndroms.",
        },
    },
    "tecsa": {
        "icd10": "G47.31 of G47.39",
        "icd10_or": {"nl": "of", "fr": "ou", "en": "or", "de": "oder"},
        "title": {"nl": "Centrale apneus onder CPAP (TECSA)", "fr": "Apnées centrales sous CPAP (TECSA)",
                  "en": "Central apneas on CPAP (TECSA)", "de": "Zentrale Apnoen unter CPAP (TECSA)"},
        "text": {
            "nl": "Tijdens de controlepolysomnografie onder CPAP treden centrale apneus op (centrale index ≥ 5/u, minstens de helft van de events centraal). Dit beeld past bij treatment-emergent central sleep apnea (TECSA).",
            "fr": "Pendant la polysomnographie de contrôle sous CPAP, des apnées centrales apparaissent (index central ≥ 5/h, au moins la moitié des événements centraux). Ce tableau correspond à une apnée centrale du sommeil émergente sous traitement (TECSA).",
            "en": "During control polysomnography on CPAP, central apneas occur (central index ≥ 5/h, at least half of the events central). This picture fits treatment-emergent central sleep apnea (TECSA).",
            "de": "Während der Kontroll-Polysomnographie unter CPAP treten zentrale Apnoen auf (zentraler Index ≥ 5/h, mindestens die Hälfte der Ereignisse zentral). Dieses Bild passt zu einer therapiebedingten zentralen Schlafapnoe (TECSA).",
        },
    },
    "csa": {
        "icd10": "G47.31",
        "title": {"nl": "Centrale slaapapneu", "fr": "Apnée centrale du sommeil",
                  "en": "Central sleep apnea", "de": "Zentrale Schlafapnoe"},
        "text": {
            "nl": "Centrale slaapapneu: minstens 5 centrale apneus of hypopneus per uur slaap, waarbij centrale events minstens de helft van het totaal uitmaken, zonder ademhalingsinspanning tijdens de apneus. De ernst hangt af van de frequentie, de desaturaties en de slaapfragmentatie. Oorzaak verder uit te klaren (onder meer hartfalen met Cheyne-Stokes-ademhaling, R06.3, en opioïdgebruik, G47.37).",
            "fr": "Apnée centrale du sommeil : au moins 5 apnées ou hypopnées centrales par heure de sommeil, les événements centraux représentant au moins la moitié du total, sans effort respiratoire pendant les apnées. La sévérité dépend de la fréquence, des désaturations et de la fragmentation du sommeil. Cause à préciser (notamment insuffisance cardiaque avec respiration de Cheyne-Stokes, R06.3, et prise d'opioïdes, G47.37).",
            "en": "Central sleep apnea: at least 5 central apneas or hypopneas per hour of sleep, with central events making up at least half of the total, without respiratory effort during the apneas. Severity depends on frequency, desaturations and sleep fragmentation. Cause to be clarified (including heart failure with Cheyne-Stokes breathing, R06.3, and opioid use, G47.37).",
            "de": "Zentrale Schlafapnoe: mindestens 5 zentrale Apnoen oder Hypopnoen pro Stunde Schlaf, wobei zentrale Ereignisse mindestens die Hälfte ausmachen, ohne Atemanstrengung während der Apnoen. Der Schweregrad hängt von Häufigkeit, Entsättigungen und Schlaffragmentierung ab. Ursache weiter abzuklären (unter anderem Herzinsuffizienz mit Cheyne-Stokes-Atmung, R06.3, und Opioidgebrauch, G47.37).",
        },
    },
    "mslt": {
        "icd10": "G47.41 / G47.42",
        "title": {"nl": "MSLT bij vermoeden van narcolepsie", "fr": "TILE en cas de suspicion de narcolepsie",
                  "en": "MSLT for suspected narcolepsy", "de": "MSLT bei Verdacht auf Narkolepsie"},
        "text": {
            "nl": "Bij vermoeden van narcolepsie volgt na de nachtelijke polysomnografie een Multiple Sleep Latency Test (MSLT): vijf slaapmomenten van 20 minuten met telkens 2 uur ertussen. Diagnostisch zijn een gemiddelde slaaplatentie ≤ 8 minuten en minstens 2 sleep-onset REM-periodes (SOREMP's); een SOREMP in de voorafgaande polysomnografie telt als één ervan. De test vraagt voldoende voorafgaande slaap en geen REM-onderdrukkende medicatie. Narcolepsie met kataplexie G47.41, zonder kataplexie G47.42.",
            "fr": "En cas de suspicion de narcolepsie, la polysomnographie nocturne est suivie d'un test itératif de latence d'endormissement (TILE) : cinq siestes de 20 minutes à 2 heures d'intervalle. Sont diagnostiques une latence moyenne d'endormissement ≤ 8 minutes et au moins 2 endormissements en sommeil paradoxal (SOREMP) ; un SOREMP lors de la polysomnographie précédente compte pour l'un d'eux. Le test exige un sommeil préalable suffisant et l'absence de médicaments supprimant le sommeil paradoxal. Narcolepsie avec cataplexie G47.41, sans cataplexie G47.42.",
            "en": "For suspected narcolepsy, the overnight polysomnography is followed by a Multiple Sleep Latency Test (MSLT): five 20-minute nap opportunities at 2-hour intervals. Diagnostic are a mean sleep latency ≤ 8 minutes and at least 2 sleep-onset REM periods (SOREMPs); a SOREMP in the preceding polysomnography counts as one of them. The test requires sufficient prior sleep and no REM-suppressing medication. Narcolepsy with cataplexy G47.41, without cataplexy G47.42.",
            "de": "Bei Verdacht auf Narkolepsie folgt auf die nächtliche Polysomnographie ein Multipler Schlaflatenztest (MSLT): fünf Schlafgelegenheiten von 20 Minuten im Abstand von 2 Stunden. Diagnostisch sind eine mittlere Schlaflatenz ≤ 8 Minuten und mindestens 2 Sleep-Onset-REM-Perioden (SOREMP); eine SOREMP in der vorangehenden Polysomnographie zählt als eine davon. Der Test erfordert ausreichend vorherigen Schlaf und keine REM-unterdrückende Medikation. Narkolepsie mit Kataplexie G47.41, ohne Kataplexie G47.42.",
        },
    },
    "insomnia": {
        "icd10": None,
        "title": {"nl": "Aanwijzingen voor insomnie", "fr": "Signes d'insomnie",
                  "en": "Indicators of insomnia", "de": "Hinweise auf Insomnie"},
        "text": {
            "nl": "Aanwijzingen voor insomnie. Verminderde slaapkwaliteit. Suggestie: Cognitieve gedragstherapie voor insomnie (CGT-i) is eerste keuze. Evaluatie slaaphygiëne. Medicamenteuze behandeling enkel op korte termijn.",
            "fr": "Signes d'insomnie. Qualité de sommeil réduite. Suggestion : la thérapie cognitivo-comportementale de l'insomnie (TCC-i) est le premier choix. Évaluation de l'hygiène du sommeil. Traitement médicamenteux uniquement à court terme.",
            "en": "Indicators of insomnia. Reduced sleep quality. Suggestion: Cognitive behavioral therapy for insomnia (CBT-I) is first-line. Sleep hygiene evaluation. Pharmacotherapy only short-term.",
            "de": "Hinweise auf Insomnie. Verminderte Schlafqualität. Empfehlung: Kognitive Verhaltenstherapie bei Insomnie (KVT-I) ist Erstlinientherapie. Beurteilung der Schlafhygiene. Medikamentöse Behandlung nur kurzfristig.",
        },
    },
    "weight_loss": {
        "icd10": None,
        "title": {"nl": "Gewichtsreductie", "fr": "Perte de poids", "en": "Weight reduction", "de": "Gewichtsreduktion"},
        "text": {
            "nl": "Gewichtsreductie sterk aanbevolen. Vermagering kan de ernst van OSAS significant verminderen.",
            "fr": "Perte de poids fortement recommandée. La perte de poids peut réduire significativement la sévérité du SAOS.",
            "en": "Weight reduction strongly recommended. Weight loss can significantly reduce OSAS severity.",
            "de": "Gewichtsreduktion dringend empfohlen. Eine Gewichtsabnahme kann die Schwere des OSAS signifikant verringern.",
        },
    },
}


def _lang(lang: str | None) -> str:
    return lang if lang in ("nl", "fr", "en", "de") else "en"


def standard_title(key: str, lang: str | None) -> str:
    return STANDARD_CONCLUSIONS[key]["title"][_lang(lang)]


def standard_text(key: str, lang: str | None) -> str:
    """De tekst die in het besluit komt: het besluit, met de ICD-10-code erachter."""
    b, taal = STANDARD_CONCLUSIONS[key], _lang(lang)
    code = b.get("icd10")
    if not code:
        return b["text"][taal]
    if "icd10_note" in b:
        code = f"{code.split(',')[0]}, {b['icd10_note'][taal]}"
    if "icd10_or" in b:
        code = code.replace(" of ", f" {b['icd10_or'][taal]} ")
    return f"{b['text'][taal]} ICD-10: {code}"


def _getal(w):
    try:
        g = float(str(w).replace("%", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
    return None if g != g else g


def _is_central_dominant(rsum: dict) -> bool:
    from generate_pdf_report import _is_central_dominant as f
    return f(rsum)


def applicable_conclusions(data: dict) -> list:
    """Welke standaardbesluiten als voorstel gemarkeerd staan.

    Een waarde die er niet is, is geen nul. Tot 0.40.2 werd een AHI die niet berekend kon
    worden (of een mislukte ademhalingsstap) hier 0, en kreeg de arts "Normaal polysomnogram.
    Geen aanwijzingen voor OSAS" voorgesteld. Een polygrafie heeft geen slaapefficiëntie en geen
    TST; die werden ook 0, zodat elk polygrafievoorstel met "aanwijzingen voor insomnie" eindigde.

    Bruxisme en MSLT worden nooit voorgesteld: de analyse meet ze niet.
    """
    pat = data.get("patient_info") or {}
    pneumo = data.get("pneumo") or {}
    stats = (data.get("sleep_statistics") or {}).get("stats") or {}
    resp = pneumo.get("respiratory") or {}
    rsum = resp.get("summary") or {}
    plm_sum = (pneumo.get("plm") or {}).get("summary") or {}

    ahi = None if resp.get("success") is False else _getal(rsum.get("ahi_total"))
    plmi = _getal(plm_sum.get("plm_index")) or 0.0
    se, tst = _getal(stats.get("SE")), _getal(stats.get("TST"))
    geen_staging = bool(data.get("is_polygraphy")) or se is None or tst is None

    # De standaardbesluiten over OSAS horen bij een diagnostische nacht met overwegend
    # obstructieve events. Tot 0.40.6 keek dit alleen naar de AHI: een nacht met 94 % centrale
    # apneus kreeg "obstructief slaapapneusyndroom … CPAP eerste keuze", en een split-night of
    # titratie kreeg het voorstel op het nachtgemiddelde of de residuele AHI.
    centraal = _is_central_dominant(rsum)
    titratie = is_titration(data.get("study_type"))
    gesplitst = split_state(pneumo) is not None
    obstructief_beeld = not (centraal or gesplitst or titratie)
    centrale_index = _getal(rsum.get("central_index"))

    applicable = []
    if ahi is not None and obstructief_beeld:
        if ahi < 5 and plmi < 15 and not geen_staging and se >= 85:
            applicable.append("normal")
        if 5 <= ahi < 15:
            applicable.append("mild_osas")
        if 15 <= ahi < 30:
            applicable.append("moderate_osas")
        if ahi >= 30:
            applicable.append("severe_osas")
    if plmi >= 15:
        applicable.append("plms")
    if ahi is not None and not gesplitst:
        centraal_beeld = centraal and centrale_index is not None and centrale_index >= 5
        if titratie and centraal_beeld:
            applicable.append("tecsa")
        elif titratie and ahi < 5:
            applicable.append("cpap_controlled")
        elif centraal_beeld and not titratie:
            applicable.append("csa")
    if not geen_staging and (se < 85 or tst < 360):
        applicable.append("insomnia")

    bmi = _getal(pat.get("bmi"))
    if bmi and bmi > 28 and ahi is not None and ahi >= 5 and obstructief_beeld:
        applicable.append("weight_loss")
    return applicable


# ── Parametertekst ──────────────────────────────────────────────────────────────────────────
# Een opsomming van de gemeten kenmerken, om in het besluit in te voegen. Opzet naar de
# tekstsjablonen van het scoringsprogramma van de kliniek; alleen wat de analyse levert.

_P = {
    "nl": dict(psg="Polysomnografische kenmerken", pg="Kenmerken van de cardiorespiratoire polygrafie", u="/u",
               tib="tijd in bed", tst="totale slaaptijd", se="slaapefficiëntie", sol="slaaplatentie",
               rem="REM-latentie", stadia="Slaapstadia (van de slaaptijd)", oai="obstructieve apneu-index",
               cai="centrale apneu-index", mai="gemengde apneu-index", hi="hypopneu-index",
               rug="in rugligging", nrug="niet in rugligging", odi="ODI (3 %)", basis="basale SpO2",
               laag="laagste SpO2", t90="tijd onder 90 %", ari="Arousal-index", plmi="PLM-index",
               bmi="BMI", resid="residuele"),
    "fr": dict(psg="Caractéristiques polysomnographiques", pg="Caractéristiques de la polygraphie cardiorespiratoire", u="/h",
               tib="temps au lit", tst="temps total de sommeil", se="efficacité du sommeil", sol="latence d'endormissement",
               rem="latence du sommeil paradoxal", stadia="Stades de sommeil (du temps de sommeil)", oai="index d'apnées obstructives",
               cai="index d'apnées centrales", mai="index d'apnées mixtes", hi="index d'hypopnées",
               rug="en décubitus dorsal", nrug="hors décubitus dorsal", odi="IDO (3 %)", basis="SpO2 de base",
               laag="SpO2 minimale", t90="temps sous 90 %", ari="Index de micro-éveils", plmi="Index de MPJ",
               bmi="IMC", resid="résiduel"),
    "en": dict(psg="Polysomnographic findings", pg="Findings of the cardiorespiratory polygraphy", u="/h",
               tib="time in bed", tst="total sleep time", se="sleep efficiency", sol="sleep latency",
               rem="REM latency", stadia="Sleep stages (of sleep time)", oai="obstructive apnea index",
               cai="central apnea index", mai="mixed apnea index", hi="hypopnea index",
               rug="supine", nrug="non-supine", odi="ODI (3 %)", basis="baseline SpO2",
               laag="lowest SpO2", t90="time below 90 %", ari="Arousal index", plmi="PLM index",
               bmi="BMI", resid="residual"),
    "de": dict(psg="Polysomnographische Befunde", pg="Befunde der kardiorespiratorischen Polygraphie", u="/h",
               tib="Zeit im Bett", tst="Gesamtschlafzeit", se="Schlafeffizienz", sol="Einschlaflatenz",
               rem="REM-Latenz", stadia="Schlafstadien (der Schlafzeit)", oai="obstruktiver Apnoe-Index",
               cai="zentraler Apnoe-Index", mai="gemischter Apnoe-Index", hi="Hypopnoe-Index",
               rug="in Rückenlage", nrug="außerhalb der Rückenlage", odi="ODI (3 %)", basis="Basis-SpO2",
               laag="niedrigste SpO2", t90="Zeit unter 90 %", ari="Arousal-Index", plmi="PLM-Index",
               bmi="BMI", resid="residualer"),
}


def _zin(delen: list) -> str | None:
    delen = [d for d in delen if d]
    if not delen:
        return None
    s = ", ".join(delen) + "."
    return s[0].upper() + s[1:]


def parameter_text(data: dict, lang: str | None = "nl") -> str:
    """De gemeten kenmerken als tekst voor het besluit. Wat ontbreekt, staat er niet."""
    L = _P[_lang(lang)]
    u = L["u"]
    pneumo = data.get("pneumo") or {}
    stats = (data.get("sleep_statistics") or {}).get("stats") or {}
    resp = pneumo.get("respiratory") or {}
    rsum = (resp.get("summary") or {}) if resp.get("success") is not False else {}
    spo2 = (pneumo.get("spo2") or {}).get("summary") or {}
    studie = data.get("study_type")
    is_pg = bool(data.get("is_polygraphy")) or is_polygraphy(studie)

    def v(bron, sleutel, eenheid="", label=None, n=1):
        g = _getal((bron or {}).get(sleutel))
        if g is None:
            return None
        return f"{label}: {g:.{n}f}{eenheid}" if label else f"{g:.{n}f}{eenheid}"

    regels = []
    if not is_pg:
        remlat = rem_latency_from_onset(stats)
        regels.append(_zin([
            v(stats, "TIB", " min", L["tib"], 0), v(stats, "TST", " min", L["tst"], 0),
            v(stats, "SE", " %", L["se"]), v(stats, "SOL", " min", L["sol"]),
            f"{L['rem']}: {remlat:.1f} min" if remlat is not None else None]))
        stadia = [f"{naam} {v(stats, sleutel, ' %')}" for naam, sleutel in
                  (("N1", "%N1"), ("N2", "%N2"), ("N3", "%N3"), ("REM", "%REM")) if v(stats, sleutel)]
        if stadia:
            regels.append(f"{L['stadia']}: {', '.join(stadia)}.")

    index = "REI" if is_pg else "AHI"
    if is_titration(studie):
        index = f"{L['resid']} {index}"
    ahi = v(rsum, "ahi_total", f" {u}", index)
    if ahi:
        # Rugligging alleen als het verslag er zelf een uitspraak over mag doen: herkende
        # houdingscodering, geen split-night (generate_pdf_report._posa_claimable).
        from generate_pdf_report import _posa_claimable, _split_confounded
        pos = ((rsum.get("phenotypes") or {}).get("positional_osa")) or {}
        if not _posa_claimable(pneumo) or _split_confounded(pneumo):
            pos = {}
        regels.append(_zin([
            ahi, v(rsum, "obstructive_index", "", L["oai"]), v(rsum, "central_index", "", L["cai"]),
            v(rsum, "mixed_index", "", L["mai"]), v(rsum, "hypopnea_index", "", L["hi"]),
            v(pos, "ahi_supine", f" {u}", L["rug"]), v(pos, "ahi_non_supine", f" {u}", L["nrug"])]))
    regels.append(_zin([
        v(spo2, "odi_3pct", f" {u}", L["odi"]), v(spo2, "baseline_spo2", " %", L["basis"]),
        v(spo2, "min_spo2", " %", L["laag"]), v(spo2, "pct_below_90", " %", L["t90"])]))
    if not is_pg:
        regels.append(_zin([
            v((pneumo.get("arousal") or {}).get("summary"), "arousal_index", f" {u}", L["ari"]),
            v((pneumo.get("plm") or {}).get("summary"), "plm_index", f" {u}", L["plmi"])]))
    regels.append(_zin([v(data.get("patient_info"), "bmi", "", L["bmi"])]))

    regels = [r for r in regels if r]
    if not regels:
        return ""
    return f"{L['pg'] if is_pg else L['psg']}:\n" + "\n".join(regels)


def conclusion_payload(data: dict, lang: str | None) -> dict:
    """Wat de besluitpagina over de standaardbesluiten nodig heeft."""
    return {
        "applicable": applicable_conclusions(data),
        "all_standards": {k: standard_text(k, lang) for k in STANDARD_CONCLUSIONS},
        "titles": {k: standard_title(k, lang) for k in STANDARD_CONCLUSIONS},
        "parameter_text": parameter_text(data, lang),
    }
