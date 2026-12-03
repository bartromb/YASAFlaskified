"""De vorm die de worker voor een polygrafie schrijft liet lezers stranden (03-12-2026).

De polygrafietests zetten tot nu `is_polygraphy` op een PSG-fixture. De echte vorm mist `meta` en
alle EEG-blokken; `_als_worker` maakt die na, zoals de vier polygrafieën op productie eruitzagen.
"""
import copy
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from result_shape import EEG_BLOKKEN, normalize_results, recording_minutes  # noqa: E402
from test_pdf_review_fixes_20260907 import _render, _results  # noqa: E402


def _als_worker(n_epochs=1140, timeline=None):
    """Een polygrafie van 9,5 uur zoals de worker ze tot 0.40.2 opsloeg."""
    res = _results()
    for sleutel in ("meta", *EEG_BLOKKEN):
        res.pop(sleutel, None)
    res["is_polygraphy"] = True
    res["study_type"] = "diagnostic_pg"
    res["hypnogram_timeline"] = {"timeline": []} if timeline is None else timeline
    res["staging"] = {"success": False, "hypnogram": ["N2"] * n_epochs}
    res["sleep_statistics"] = {"success": False, "error": "polygrafie — geen EEG, geen staging",
                               "stats": {}}
    res["artifacts"] = {"success": False, "artifact_epochs": []}
    return res


def test_de_duur_komt_uit_het_hypnogram_als_meta_ontbreekt():
    assert recording_minutes(_als_worker(1140)) == 570.0
    assert normalize_results(_als_worker(1140))["meta"]["duration_min"] == 570.0


def test_normaliseren_verzint_geen_eeg_uitkomst():
    res = normalize_results(_als_worker())
    for blok in EEG_BLOKKEN:
        assert res[blok]["success"] is False and res[blok]["not_run"] is True


def test_normaliseren_laat_een_psg_ongemoeid():
    voor = _results(spindles=True)
    na = normalize_results(copy.deepcopy(voor))
    for sleutel in ("meta", "spindles", "pneumo"):
        assert na.get(sleutel) == voor.get(sleutel)


def test_het_polygrafieverslag_toont_de_duur(tmp_path):
    txt = _render(_als_worker(1140), tmp_path)
    assert "570 min" in txt


def test_het_overzicht_van_een_polygrafie_loopt_tot_het_einde_van_de_opname(tmp_path, monkeypatch):
    import generate_pdf_report as gpr
    gezien = []
    echt = gpr._ov_setup

    def _spion(*a, **k):
        gezien.append(a[1] if len(a) > 1 else k.get("dur_h"))
        return echt(*a, **k)

    monkeypatch.setattr(gpr, "_ov_setup", _spion)
    _render(_als_worker(1140), tmp_path)
    assert gezien and all(abs(d - 9.5) < 0.01 for d in gezien), gezien


# ── de resultatenpagina ─────────────────────────────────────────────────────────────────────────

@pytest.fixture()
def klant():
    from app import User, app, db
    from werkzeug.security import generate_password_hash
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        db.drop_all()
        db.create_all()
        db.session.add(User(username="admin", role="admin", site_id=None,
                            password=generate_password_hash("pw", method="pbkdf2:sha256")))
        db.session.commit()
    with app.test_client() as c:
        c.post("/login", data={"username": "admin", "password": "pw"})
        yield c, app.config["UPLOAD_FOLDER"]


def _zet(map_, job, res):
    os.makedirs(map_, exist_ok=True)
    with open(os.path.join(map_, f"{job}_results.json"), "w") as f:
        json.dump(res, f)


@pytest.mark.parametrize("naam, res", [
    ("polygrafie zoals de worker ze schreef", _als_worker()),
    ("polygrafie met de oude lijst-tijdlijn", _als_worker(timeline=[])),
])
def test_de_resultatenpagina_van_een_polygrafie_opent(klant, naam, res):
    c, map_ = klant
    job = "11111111-1111-4111-8111-111111111111"
    _zet(map_, job, res)
    r = c.get(f"/results/{job}")
    assert r.status_code == 200, naam


def test_zonder_recording_start_komt_de_opnamedatum_uit_de_edf_kop(tmp_path):
    res = _als_worker()
    res["pneumo"].setdefault("meta", {})["patient_info"] = {"recording_date": "01-02-2026"}
    txt = _render(res, tmp_path)
    kop = next(r for r in txt.splitlines() if "Opnamedatum" in r and "Naam" in r)
    assert "01-02-2026" in kop
