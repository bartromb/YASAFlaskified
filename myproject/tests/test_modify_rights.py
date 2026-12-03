"""Wie mag een studie verwijderen, en wat mag een job-id zijn (03-12-2026).

`_can_modify_job` vertrouwde het vrije tekstveld `patient_info.scorer`. Wie een studie mag
inzien, mag dat veld via het verslagformulier invullen: een collega van dezelfde site kon zo
zichzelf als scorer zetten en daarna de studie van een ander verwijderen.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import Site, User, app, db  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

JOB = "33333333-3333-4333-8333-333333333333"
ANDER = "44444444-4444-4444-8444-444444444444"


@pytest.fixture()
def env():
    up = app.config["UPLOAD_FOLDER"]
    os.makedirs(up, exist_ok=True)
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        db.drop_all()
        db.create_all()
        s = Site(name="A")
        db.session.add(s)
        db.session.commit()
        for naam, rol, site in (("admin", "admin", None), ("eigenaar", "user", s.id),
                                ("collega", "user", s.id)):
            db.session.add(User(username=naam, role=rol, site_id=site,
                                password=generate_password_hash("pw", method="pbkdf2:sha256")))
        db.session.commit()
        site_id = s.id
    for job in (JOB, ANDER):
        with open(os.path.join(up, f"{job}_results.json"), "w") as f:
            json.dump({"owner_username": "eigenaar", "site_id": site_id,
                       "patient_info": {"scorer": "collega"}, "pneumo": {}}, f)
    yield up
    for job in (JOB, ANDER):
        try:
            os.remove(os.path.join(up, f"{job}_results.json"))
        except OSError:
            pass


def _login(c, wie):
    return c.post("/login", data={"username": wie, "password": "pw"})


def test_het_scorerveld_geeft_geen_recht_om_te_verwijderen(env):
    with app.test_client() as c:
        _login(c, "collega")
        c.post(f"/results/{JOB}/delete")
    assert os.path.exists(os.path.join(env, f"{JOB}_results.json"))


def test_de_eigenaar_mag_zijn_studie_verwijderen(env):
    with app.test_client() as c:
        _login(c, "eigenaar")
        c.post(f"/results/{JOB}/delete")
    assert not os.path.exists(os.path.join(env, f"{JOB}_results.json"))


@pytest.mark.parametrize("job_id", ["*", "3333*", "?" * 36, "[0-9]*"])
def test_een_jokerteken_als_job_id_verwijdert_niets(env, job_id):
    with app.test_client() as c:
        _login(c, "admin")
        c.post("/studies/bulk", data={"action": "delete", "job_ids": [job_id]})
    assert os.path.exists(os.path.join(env, f"{JOB}_results.json"))
    assert os.path.exists(os.path.join(env, f"{ANDER}_results.json"))
