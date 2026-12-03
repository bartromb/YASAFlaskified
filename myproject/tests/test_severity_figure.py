"""De ernstfiguur (AHI × hypoxic burden) in het verslag.

De figuur zet de studie tegen een referentiewolk van de eigen kliniek. Die wolk
is afgeleid van patiëntopnames en staat daarom NIET in de repository: het
verslag leest ze uit ``instance/severity_reference.json`` (host-lokaal). Zonder
wolk is er geen figuur: één punt op een as zegt niets. De wolk en de studie
moeten dezelfde burden-definitie dragen, anders vergelijkt de figuur twee
verschillende maten (psgscoring/docs/hypoxic_burden_bevinding.md).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generate_pdf_report as g  # noqa: E402
from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402

pytest.importorskip("psgscoring.phenotype_plot")


def _ref(tmp_path, monkeypatch, method="azarbarzin", n=60, inhoud=None):
    p = tmp_path / "severity_reference.json"
    if inhoud is None:
        inhoud = json.dumps({"method": method, "source": "test",
                             "points": [[float(i), float(1.5 * i)] for i in range(n)]})
    p.write_text(inhoud, encoding="utf-8")
    monkeypatch.setattr(g, "_SEVERITY_REF_PATHS", (str(p),))
    return p


def _basis(hb=31.2, method="azarbarzin"):
    return _results(hypoxic_burden=hb, hb_method=method)


def test_figure_appears_with_a_matching_reference(tmp_path, monkeypatch):
    _ref(tmp_path, monkeypatch)
    r = _basis()
    fl = g._severity_figure_flowables(r["pneumo"], "nl")
    inhoud = [x for f in fl for x in getattr(f, "_content", [f])]
    assert any(type(x).__name__ == "Image" for x in inhoud)
    txt = _render(r, tmp_path)
    assert "n = 60" in txt and "eigen kliniek" in txt


def test_no_reference_no_figure(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "_SEVERITY_REF_PATHS", (str(tmp_path / "bestaat_niet.json"),))
    r = _basis()
    assert g._severity_figure_flowables(r["pneumo"], "nl") == []
    assert "eigen kliniek" not in _render(r, tmp_path)


def test_a_different_burden_definition_is_not_compared(tmp_path, monkeypatch):
    _ref(tmp_path, monkeypatch, method="azarbarzin")
    r = _basis(method="percentile")
    assert g._severity_figure_flowables(r["pneumo"], "nl") == []


def test_no_burden_no_point(tmp_path, monkeypatch):
    _ref(tmp_path, monkeypatch)
    r = _basis(hb=None)
    assert g._severity_figure_flowables(r["pneumo"], "nl") == []


@pytest.mark.parametrize("inhoud", ["{niet json", json.dumps({"method": "azarbarzin", "points": [[1, 2]] * 5}),
                                    json.dumps({"method": "azarbarzin", "points": "x"}),
                                    json.dumps([1, 2, 3])])
def test_a_broken_or_too_small_reference_never_breaks_the_report(tmp_path, monkeypatch, inhoud):
    _ref(tmp_path, monkeypatch, inhoud=inhoud)
    r = _basis()
    assert g._severity_figure_flowables(r["pneumo"], "nl") == []
    assert "AHI" in _render(r, tmp_path)


@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_every_language_has_its_wording(tmp_path, monkeypatch, lang):
    _ref(tmp_path, monkeypatch)
    from i18n import t
    for key in ("pdf_sevmap_title", "pdf_sevmap_caption", "pdf_sevmap_x", "pdf_sevmap_y",
                "pdf_sevmap_classes", "pdf_sevmap_ref", "pdf_sevmap_study"):
        assert t(key, lang) != key, (key, lang)
    assert len(t("pdf_sevmap_classes", lang).split("|")) == 4
    assert g._severity_figure_flowables(_basis()["pneumo"], lang)


# ── Voetnoot bij een leeg burden-veld (psgscoring 0.40.1: signaaltoets) ─────

def test_de_voetnoot_noemt_het_aandeel_onbruikbaar_signaal():
    import generate_pdf_report as g
    ss = {"hypoxic_burden": None,
          "hypoxic_burden_unreliable": "14.8 % van de slaaptijd ...",
          "hypoxic_burden_spo2_bad_fraction": 0.148}
    nl = g._burden_none_note(ss, "nl")
    assert "14,8 %" in nl and "10 %" in nl
    assert "14.8 %" in g._burden_none_note(ss, "en")
    for lang in ("fr", "de"):
        assert "14,8" in g._burden_none_note(ss, lang)


def test_zonder_aandeel_blijft_de_algemene_voetnoot():
    """Resultaten van voor 0.40.1, of een leeg veld om een andere reden."""
    import generate_pdf_report as g
    from i18n import t
    for ss in ({"hypoxic_burden": None},
               {"hypoxic_burden": None, "hypoxic_burden_spo2_bad_fraction": 0.02},
               {"hypoxic_burden": None, "hypoxic_burden_unreliable": "boven plafond"}):
        assert g._burden_none_note(ss, "nl") == t("pdf_burden_none_note", "nl")


# ── 0.40.2: de wolk bestaat uit diagnostische nachten ─────────────────────────
@pytest.mark.parametrize("study_type, verwacht", [
    ("diagnostic_psg", True), ("diagnostic_pg", False), (None, True),
    ("titration_psg_cpap", False), ("titration_pg_cpap", False), ("titration_pg_mra", False),
])
def test_figuur_alleen_bij_diagnostische_studies(tmp_path, monkeypatch, study_type, verwacht):
    """De wolk bestaat uit diagnostische PSG's: geen titratie en (sinds 0.40.3) geen polygrafie."""
    _ref(tmp_path, monkeypatch)
    fl = g._severity_figure_flowables(_basis()["pneumo"], "nl", study_type=study_type)
    assert bool(fl) is verwacht


def test_verslag_van_een_titratie_draagt_de_figuur_niet(tmp_path, monkeypatch):
    _ref(tmp_path, monkeypatch)
    diag = _basis(); diag["study_type"] = "diagnostic_psg"
    titr = _basis(); titr["study_type"] = "titration_psg_cpap"
    assert "eigen kliniek" in _render(diag, tmp_path)
    assert "eigen kliniek" not in _render(titr, tmp_path)
