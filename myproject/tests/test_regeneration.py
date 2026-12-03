"""Een verslag dat opnieuw gemaakt wordt, moet hetzelfde verslag blijven (03-12-2026).

- De taal kwam uit de sessie van wie klikte (of viel op Engels terug), niet uit de analyse.
- Na een hypnogramcorrectie stond de nieuwe TST naast indexen van het oude hypnogram, zonder
  een woord erover, en bleef het gescoorde EDF+ het oude.
- Mislukte het opnieuw maken, dan kreeg de gebruiker het oude bestand alsof het vers was.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tasks  # noqa: E402
from result_shape import report_language  # noqa: E402
from test_pdf_review_fixes_20260907 import _pdf_text, _results  # noqa: E402

JOB = "55555555-5555-4555-8555-555555555555"


def _zet(map_, res, taal="nl", corr=None):
    with open(os.path.join(map_, f"{JOB}_results.json"), "w") as f:
        json.dump(res, f)
    with open(os.path.join(map_, f"{JOB}_config.json"), "w") as f:
        json.dump({"language": taal}, f)
    if corr is not None:
        with open(os.path.join(map_, f"{JOB}_corrections.json"), "w") as f:
            json.dump(corr, f)


def test_de_verslagtaal_komt_uit_het_resultaat_dan_uit_de_jobconfig(tmp_path):
    res = _results()
    res["patient_info"].pop("lang", None)
    _zet(str(tmp_path), res, taal="fr")
    assert report_language(res, str(tmp_path), JOB, default="en") == "fr"
    res["report_language"] = "de"
    assert report_language(res, str(tmp_path), JOB, default="en") == "de"
    assert report_language({}, str(tmp_path), "onbekend", default="en") == "en"


@pytest.fixture()
def gecorrigeerd(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(tasks, "_set_progress", lambda *a, **k: None)
    res = _results()
    res["patient_info"].pop("lang", None)
    res["staging"] = {"success": True, "hypnogram": ["N2"] * 800}
    hypno = ["W"] * 60 + ["N2"] * 740
    _zet(str(tmp_path), res, taal="nl",
         corr={"hypnogram": hypno, "n_changes": 60, "scorer": "tech"})
    uit = tasks.regenerate_with_corrections(JOB)
    with open(tmp_path / f"{JOB}_results.json") as f:
        return uit, json.load(f), tmp_path


def test_na_een_hypnogramcorrectie_zegt_het_verslag_wat_niet_herberekend_is(gecorrigeerd):
    uit, data, map_ = gecorrigeerd
    assert uit["errors"] == []
    w = [x for x in data["analysis_warnings"] if x["code"] == "hypnogram_manually_corrected"]
    assert len(w) == 1 and "oorspronkelijke hypnogram" in w[0]["message"]
    tekst = _pdf_text(map_ / f"{JOB}_rapport.pdf")
    assert "oorspronkelijke hypnogram" in " ".join(tekst.split())


def test_na_een_hypnogramcorrectie_blijft_het_verslag_in_de_taal_van_de_analyse(gecorrigeerd):
    _, _, map_ = gecorrigeerd
    tekst = _pdf_text(map_ / f"{JOB}_rapport.pdf")
    assert "Slaaprapport" in tekst and "Sleep Report" not in tekst


def test_een_correctie_op_een_resultaat_zonder_staging_strandt_niet(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(tasks, "_set_progress", lambda *a, **k: None)
    res = _results()
    res.pop("staging", None)
    _zet(str(tmp_path), res, corr={"hypnogram": ["N2"] * 100, "n_changes": 1})
    assert tasks.regenerate_with_corrections(JOB)["status"] == "done"


def test_een_verouderd_gescoord_bestand_verdwijnt_na_de_correctie(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setattr(tasks, "_set_progress", lambda *a, **k: None)
    (tmp_path / f"{JOB}_scored.edf").write_bytes(b"oude staging")
    res = _results()
    res["staging"] = {"hypnogram": ["N2"] * 100}
    _zet(str(tmp_path), res, corr={"hypnogram": ["W"] * 100, "n_changes": 100})
    tasks.regenerate_with_corrections(JOB)
    assert not (tmp_path / f"{JOB}_scored.edf").exists(), \
        "zonder bronbestand kan het niet opnieuw gemaakt worden; het oude mag niet blijven liggen"


def test_een_mislukte_hergeneratie_levert_niet_het_oude_bestand():
    from app import app
    bron = Path(app.root_path, "app.py").read_text(encoding="utf-8")
    blok = bron[bron.index("def _serve_fresh_report"):bron.index("def download_pdf")]
    assert "abort(500" in blok.split("except Exception")[1].split("return")[0]


def test_de_edfplus_download_maakt_een_verouderd_bestand_opnieuw():
    from app import app
    bron = Path(app.root_path, "app.py").read_text(encoding="utf-8")
    blok = bron[bron.index("def download_edfplus"):bron.index("def api_edfplus_status")]
    assert "_verouderd" in blok and "if os.path.exists(scored_path) and not _verouderd:" in blok
