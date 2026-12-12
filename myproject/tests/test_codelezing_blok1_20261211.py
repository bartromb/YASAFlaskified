"""
tests/test_codelezing_blok1_20261211.py — toegang en gegevensverlies (codelezing 11-12-2026).

De toegangscontrole hing aan routes met een <job_id> in de URL. Vier routes zonder job-id in de
URL vielen erbuiten, en langs /analyze kon een ingelogde gebruiker een studie van een andere
site overnemen of studies van anderen wissen. Dit bestand legt per bevinding het gedrag vast
dat hoort.

Run:
    pytest myproject/tests/test_codelezing_blok1_20261211.py -v
"""
import base64
import io
import json
import os

import app as app_module
import pytest
from app import FileUploadHandler, Job, User, app, db
from test_job_access import JOB_A, _assert_denied, _login, env  # noqa: F401
from werkzeug.datastructures import FileStorage
from werkzeug.security import generate_password_hash


class FakeRedis:
    """Net genoeg redis voor de routes: get, set (nx/ex), delete, exists."""

    def __init__(self):
        self.d = {}

    def get(self, key):
        v = self.d.get(key)
        if v is None:
            return None
        return v if isinstance(v, bytes) else str(v).encode()

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.d:
            return None
        self.d[key] = value
        return True

    def delete(self, *keys):
        for k in keys:
            self.d.pop(k, None)

    def exists(self, key):
        return int(key in self.d)


class FakeQueue:
    def __init__(self):
        self.jobs = []

    def enqueue(self, *args, **kwargs):
        self.jobs.append((args, kwargs))

        class _J:
            id = f"rq-{len(self.jobs)}"
        return _J()


@pytest.fixture()
def wereld(env, monkeypatch):  # noqa: F811
    """`env` van test_job_access plus nep-redis, nep-wachtrij en een bronbestand voor JOB_A."""
    r, q = FakeRedis(), FakeQueue()
    monkeypatch.setattr(app_module, "redis_conn", r)
    monkeypatch.setattr(app_module, "queue", q)
    bron = os.path.join(env["upload_dir"], "opname_alice.edf")
    with open(bron, "wb") as f:
        f.write(b"0" * 512)
    with open(os.path.join(env["upload_dir"], f"{JOB_A}_config.json"), "w") as f:
        json.dump({"job_id": JOB_A, "edf_path": bron, "owner_username": "alice",
                   "site_id": env["site_a"]}, f)
    env.update(redis=r, queue=q, bron=bron)
    return env


def _analyze(client, job_id):
    return client.post("/analyze", data={"job_id": job_id, "eeg_ch": "C3"})


def _job(job_id):
    with app.app_context():
        return Job.query.filter_by(job_id=job_id).first()


# ══════════════════════════════════════════════════════════════
#  1. /analyze
# ══════════════════════════════════════════════════════════════

def test_analyze_weigert_de_studie_van_een_andere_site(wereld):
    wereld["redis"].set(f"{JOB_A}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "bob")
        resp = _analyze(client, JOB_A)

    _assert_denied(resp, "POST /analyze")
    assert not wereld["queue"].jobs, "er is een analyse gestart op andermans studie"
    rij = _job(JOB_A)
    assert rij.owner_username == "alice" and rij.site_id == wereld["site_a"]
    with open(os.path.join(wereld["upload_dir"], f"{JOB_A}_config.json")) as f:
        assert json.load(f)["owner_username"] == "alice"


@pytest.mark.parametrize("slecht", ["a", "ab", "*", "../x", "a b c d e f", "x" * 65])
def test_analyze_weigert_een_job_id_van_de_verkeerde_vorm(wereld, slecht):
    """Een job-id van één teken werd na de analyse een wisopdracht voor alles dat ermee begint."""
    wereld["redis"].set(f"{slecht}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "bob")
        resp = _analyze(client, slecht)

    assert resp.status_code == 400
    assert not wereld["queue"].jobs
    assert _job(slecht) is None


def test_heranalyse_door_een_collega_verandert_de_eigenaar_niet(wereld):
    """carol (zelfde site) mag heranalyseren, maar wordt daarmee geen eigenaar."""
    wereld["redis"].set(f"{JOB_A}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "carol")
        resp = _analyze(client, JOB_A)

    assert resp.status_code in (301, 302) and "status" in resp.headers["Location"]
    assert len(wereld["queue"].jobs) == 1
    rij = _job(JOB_A)
    assert rij.owner_username == "alice"
    with open(os.path.join(wereld["upload_dir"], f"{JOB_A}_config.json")) as f:
        cfg = json.load(f)
    assert cfg["owner_username"] == "alice" and cfg["site_id"] == wereld["site_a"]


def test_collega_mag_na_heranalyse_niet_wissen(wereld):
    wereld["redis"].set(f"{JOB_A}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "carol")
        _analyze(client, JOB_A)
        # de worker neemt eigenaar en site over uit de config
        with open(os.path.join(wereld["upload_dir"], f"{JOB_A}_config.json")) as f:
            cfg = json.load(f)
        with open(wereld["results_path"], "w") as f:
            json.dump({"owner_username": cfg["owner_username"], "site_id": cfg["site_id"],
                       "patient_info": {}}, f)
        client.post(f"/results/{JOB_A}/delete")

    assert os.path.exists(wereld["results_path"])


def test_dubbele_indiening_start_maar_een_analyse(wereld, monkeypatch):
    monkeypatch.setattr(app_module, "_rq_status", lambda rq_id: "queued")
    wereld["redis"].set(f"{JOB_A}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "alice")
        _analyze(client, JOB_A)
        _analyze(client, JOB_A)

    assert len(wereld["queue"].jobs) == 1


# ══════════════════════════════════════════════════════════════
#  2. Upload: eigen naamruimte, eigen bestandsnaam
# ══════════════════════════════════════════════════════════════

def _upload(client, file_id, naam="nacht.edf", inhoud=b"x" * 64):
    return client.post("/upload_chunks", data={
        "file_id": file_id, "chunk_index": "0", "total_chunks": "1",
        "original_filename": naam,
        "edf_file": (io.BytesIO(inhoud), naam),
    }, content_type="multipart/form-data")


def test_upload_id_kan_geen_job_id_worden(wereld):
    """Een upload met een zelfgekozen file_id mag geen `{id}_filepath` voor /analyze opleveren."""
    with app.test_client() as client:
        _login(client, "bob")
        assert _upload(client, "kortid12").get_json()["success"]
        resp = _analyze(client, "kortid12")

    assert not wereld["queue"].jobs
    assert wereld["redis"].get("kortid12_filepath") is None
    assert resp.status_code in (301, 302, 400, 403, 404)


@pytest.fixture()
def leesbaar(monkeypatch):
    """Laat elk bestand als opname lezen. Zonder dit strandt /parse_file op de nepinhoud en
    geeft het 400 om de verkeerde reden: de toets slaagde dan ook op de oude code."""
    kanalen = {"eeg": ["C3"], "eog": [], "emg": [], "ecg": [], "others": [], "all": ["C3"]}
    monkeypatch.setattr(app_module.EDFProcessor, "parse_channels", lambda self, pad: kanalen)


def test_parse_file_aanvaardt_de_eigen_upload(wereld, leesbaar):
    with app.test_client() as client:
        _login(client, "alice")
        assert _upload(client, "upload-van-alice").get_json()["success"]
        resp = client.post("/parse_file", data={"file_id": "upload-van-alice"})

    assert resp.status_code == 200 and resp.get_json()["success"]
    rij = _job(resp.get_json()["job_id"])
    assert rij.owner_username == "alice" and rij.filename == "nacht.edf"
    assert "filepath" not in resp.get_json()


def test_parse_file_aanvaardt_alleen_de_eigen_upload(wereld, leesbaar):
    with app.test_client() as client:
        _login(client, "alice")
        assert _upload(client, "upload-van-alice").get_json()["success"]
    with app.test_client() as client:
        _login(client, "bob")
        resp = client.post("/parse_file", data={"file_id": "upload-van-alice"})

    assert resp.status_code == 400
    assert Job.query.count() == 1, "bob kreeg een job op het bestand van alice"


def test_parse_file_aanvaardt_geen_job_sleutel(wereld, leesbaar):
    """De sleutel `{job_id}_filepath` van een bestaande studie is geen upload."""
    wereld["redis"].set(f"{JOB_A}_filepath", wereld["bron"])
    with app.test_client() as client:
        _login(client, "bob")
        resp = client.post("/parse_file", data={"file_id": JOB_A})

    assert resp.status_code == 400


def test_twee_uploads_met_dezelfde_naam_overschrijven_elkaar_niet(wereld):
    with app.test_client() as client:
        _login(client, "alice")
        a = _upload(client, "upload-een", inhoud=b"A" * 64).get_json()
        b = _upload(client, "upload-twee", inhoud=b"B" * 64).get_json()
        c = _upload(client, "upload-drie", inhoud=b"C" * 64).get_json()

    paden = set()
    for fid in ("upload-een", "upload-twee", "upload-drie"):
        sleutels = [k for k in wereld["redis"].d if k.endswith(f"{fid}_filepath")]
        assert len(sleutels) == 1
        paden.add(wereld["redis"].d[sleutels[0]])
    assert a["success"] and b["success"] and c["success"]
    assert len(paden) == 3
    assert {open(p, "rb").read()[:1] for p in paden} == {b"A", b"B", b"C"}
    for p in paden:
        assert "nacht" not in os.path.basename(p), "de oorspronkelijke naam staat op schijf"


def test_antwoord_van_de_upload_geeft_geen_serverpad(wereld):
    with app.test_client() as client:
        _login(client, "alice")
        antwoord = _upload(client, "upload-een").get_json()

    assert "filepath" not in antwoord


def test_handler_scheidt_gebruikers_met_hetzelfde_file_id(tmp_path):
    r = FakeRedis()
    een = FileUploadHandler(str(tmp_path), r, owner_id=1)
    twee = FileUploadHandler(str(tmp_path), r, owner_id=2)
    een.save_chunk("zelfde", 0, FileStorage(io.BytesIO(b"een"), filename="a.edf"))
    twee.save_chunk("zelfde", 0, FileStorage(io.BytesIO(b"twee"), filename="a.edf"))
    p1 = een.assemble_file("zelfde", 1, "a.edf")
    p2 = twee.assemble_file("zelfde", 1, "a.edf")

    assert p1 != p2
    assert open(p1, "rb").read() == b"een" and open(p2, "rb").read() == b"twee"


# ══════════════════════════════════════════════════════════════
#  3. Verwijderen
# ══════════════════════════════════════════════════════════════

def test_wissen_raakt_geen_studie_met_hetzelfde_voorvoegsel(wereld):
    buur = os.path.join(wereld["upload_dir"], f"{JOB_A}2_results.json")
    with open(buur, "w") as f:
        json.dump({"owner_username": "bob"}, f)
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")

    assert not os.path.exists(wereld["results_path"])
    assert os.path.exists(buur)


@pytest.mark.parametrize("slecht", ["a", "*", "", "../x"])
def test_wisfunctie_weigert_een_job_id_van_de_verkeerde_vorm(wereld, slecht):
    with app.app_context():
        with pytest.raises(ValueError):
            app_module._delete_job_files(slecht)
    assert os.path.exists(wereld["results_path"])


def test_wissen_verwijdert_ook_de_opname_en_de_job_rij(wereld):
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")

    assert not os.path.exists(wereld["bron"]), "de opname zelf bleef op schijf"
    assert _job(JOB_A) is None


def test_wissen_laat_een_opname_staan_die_een_andere_studie_gebruikt(wereld):
    with open(os.path.join(wereld["upload_dir"], "andere-studie_config.json"), "w") as f:
        json.dump({"edf_path": wereld["bron"]}, f)
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")

    assert os.path.exists(wereld["bron"])


def test_wissen_volgt_geen_pad_buiten_de_uploadmap(wereld, tmp_path):
    buiten = tmp_path / "buiten.edf"
    buiten.write_bytes(b"0")
    with open(os.path.join(wereld["upload_dir"], f"{JOB_A}_config.json"), "w") as f:
        json.dump({"edf_path": str(buiten)}, f)
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")

    assert buiten.exists()


def test_wisrecht_volgt_de_job_tabel(wereld):
    """Een results.json die een andere eigenaar noemt dan de tabel geeft geen wisrecht."""
    with open(wereld["results_path"], "w") as f:
        json.dump({"owner_username": "carol", "site_id": wereld["site_a"]}, f)
    with app.test_client() as client:
        _login(client, "carol")
        client.post(f"/results/{JOB_A}/delete")

    assert os.path.exists(wereld["results_path"])


# ══════════════════════════════════════════════════════════════
#  4. Oude routes
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("pad", [
    "/process_file", "/processing", "/download/iets.pdf",
    "/upload_progress/abc", "/progress_status",
])
def test_oude_routes_bestaan_niet_meer(pad):
    """De 404-afhandeling stuurt HTML-verzoeken door, dus de routetabel zelf is de toets."""
    from werkzeug.exceptions import MethodNotAllowed, NotFound
    adapter = app.url_map.bind("localhost")
    for methode in ("GET", "POST"):
        with pytest.raises((NotFound, MethodNotAllowed)):
            adapter.match(pad, method=methode)
    assert not hasattr(app_module, "process_file_with_channels")


def test_elke_route_vraagt_een_login(wereld):
    """Geen route antwoordt aan een niet-ingelogde bezoeker, behalve de uitdrukkelijk publieke.

    De metatest in test_job_access bewaakt alleen routes met een <job_id> in de URL; /analyze,
    /process_file en /download vielen daarbuiten. Deze toets vraagt elke route op zonder sessie.
    """
    import re
    publiek = {"static", "login", "index", "start", "about", "disclaimer_page", "health"}
    open_ = []
    with app.test_client() as client:
        for regel in app.url_map.iter_rules():
            if regel.endpoint in publiek:
                continue
            url = re.sub(r"<[^>]+>", "1", regel.rule)
            methode = "GET" if "GET" in regel.methods else "POST"
            resp = client.open(url, method=methode)
            naar_login = (resp.status_code in (301, 302)
                          and "login" in resp.headers.get("Location", ""))
            if not naar_login and resp.status_code not in (401, 403):
                open_.append(f"{methode} {regel.rule} -> {resp.status_code}")
    assert not open_, f"routes die zonder login antwoorden: {open_}"


# ══════════════════════════════════════════════════════════════
#  5. Logo in de rapporteditor
# ══════════════════════════════════════════════════════════════

_PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)


def _logo(client, naam, inhoud):
    return client.post(f"/api/results/{JOB_A}/report", json={
        "logo_filename": naam, "logo_base64": base64.b64encode(inhoud).decode()})


def _logos_in(*mappen):
    uit = []
    for m in mappen:
        if os.path.isdir(m):
            uit += [os.path.join(m, n) for n in os.listdir(m) if n.startswith(JOB_A)]
    return uit


@pytest.fixture()
def logomappen(wereld):
    statisch = os.path.join(os.path.dirname(app_module.__file__), "static", "logos")
    nieuw = os.path.join(wereld["upload_dir"], "logos")
    yield statisch, nieuw
    for p in _logos_in(statisch):
        os.remove(p)


@pytest.mark.parametrize("naam,inhoud", [
    ("x.html", b"<script>alert(1)</script>"),
    ("x.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"),
    ("x.png", b"<script>alert(1)</script>"),
    ("groot.png", _PNG + b"\x00" * (2 * 1024 * 1024)),
])
def test_logo_weigert_wat_geen_kleine_afbeelding_is(wereld, logomappen, naam, inhoud):
    with app.test_client() as client:
        _login(client, "alice")
        _logo(client, naam, inhoud)

    assert _logos_in(*logomappen) == []
    with open(wereld["results_path"]) as f:
        assert not json.load(f)["patient_info"].get("report_logo_path")


def test_logo_komt_buiten_static_onder_een_vaste_naam(wereld, logomappen):
    statisch, nieuw = logomappen
    with app.test_client() as client:
        _login(client, "alice")
        _logo(client, "mijn logo.PNG", _PNG)
        with open(wereld["results_path"]) as f:
            naam = json.load(f)["patient_info"]["report_logo_path"]
        eigen = client.get(f"/uploads/logos/{naam}")
    with app.test_client() as client:
        _login(client, "bob")
        vreemd = client.get(f"/uploads/logos/{naam}")

    assert naam == f"{JOB_A}_logo.png"
    assert _logos_in(statisch) == []
    assert os.path.exists(os.path.join(nieuw, naam))
    assert eigen.status_code == 200 and eigen.mimetype == "image/png"
    _assert_denied(vreemd, "GET logo van een andere site")


def test_verslag_vindt_het_logo_op_de_nieuwe_plaats(wereld, logomappen):
    from report_logo import find_report_logo
    _statisch, nieuw = logomappen
    os.makedirs(nieuw)
    pad = os.path.join(nieuw, f"{JOB_A}_logo.png")
    with open(pad, "wb") as f:
        f.write(_PNG)

    assert find_report_logo(f"{JOB_A}_logo.png", upload_folder=wereld["upload_dir"]) == pad
    assert find_report_logo("../../etc/passwd", upload_folder=wereld["upload_dir"]) is None
    assert find_report_logo("bestaat-niet.png", upload_folder=wereld["upload_dir"]) is None


# ══════════════════════════════════════════════════════════════
#  6. Sitebeheerder
# ══════════════════════════════════════════════════════════════

@pytest.fixture()
def beheer(wereld):
    def _mk(naam, rol, site):
        u = User(username=naam, role=rol, site_id=site,
                 password=generate_password_hash("pw", method="pbkdf2:sha256"))
        db.session.add(u)
        db.session.commit()
        return u.id
    wereld["ids"] = {
        "sitebaas": _mk("sitebaas", "site", wereld["site_a"]),
        "admin_op_a": _mk("admin_op_a", "admin", wereld["site_a"]),
        "collega_baas": _mk("collega_baas", "site", wereld["site_a"]),
        "zwerver": _mk("zwerver", "site", None),
        "alice": User.query.filter_by(username="alice").first().id,
        "admin": User.query.filter_by(username="admin").first().id,
    }
    return wereld


def _wachtwoord(uid):
    with app.app_context():
        return db.session.get(User, uid).password


@pytest.mark.parametrize("doel", ["admin_op_a", "collega_baas"])
def test_sitebeheerder_reset_geen_beheerder(beheer, doel):
    voor = _wachtwoord(beheer["ids"][doel])
    with app.test_client() as client:
        _login(client, "sitebaas")
        resp = client.post(f"/admin/users/{beheer['ids'][doel]}/reset",
                           data={"reset_password": "Nieuw-Wachtwoord-123!"})

    _assert_denied(resp, "beheer van een account buiten het eigen bereik")
    assert _wachtwoord(beheer["ids"][doel]) == voor


@pytest.mark.parametrize("doel", ["admin_op_a", "collega_baas"])
def test_sitebeheerder_wist_geen_beheerder(beheer, doel):
    with app.test_client() as client:
        _login(client, "sitebaas")
        resp = client.post(f"/admin/users/{beheer['ids'][doel]}/delete")

    _assert_denied(resp, "beheer van een account buiten het eigen bereik")
    assert db.session.get(User, beheer["ids"][doel]) is not None


def test_sitebeheerder_zonder_site_beheert_niemand(beheer):
    voor = _wachtwoord(beheer["ids"]["admin"])
    with app.test_client() as client:
        _login(client, "zwerver")
        resp = client.post(f"/admin/users/{beheer['ids']['admin']}/reset",
                           data={"reset_password": "Nieuw-Wachtwoord-123!"})

    _assert_denied(resp, "beheer van een account buiten het eigen bereik")
    assert _wachtwoord(beheer["ids"]["admin"]) == voor


def test_sitebeheerder_beheert_nog_wel_de_eigen_gebruikers(beheer):
    voor = _wachtwoord(beheer["ids"]["alice"])
    with app.test_client() as client:
        _login(client, "sitebaas")
        resp = client.post(f"/admin/users/{beheer['ids']['alice']}/reset",
                           data={"reset_password": "Nieuw-Wachtwoord-123!"})

    assert resp.status_code in (301, 302)
    assert _wachtwoord(beheer["ids"]["alice"]) != voor


def test_rol_site_vraagt_een_site(beheer):
    with app.test_client() as client:
        _login(client, "admin")
        client.post(f"/admin/users/{beheer['ids']['alice']}/role",
                    data={"role": "site", "site_id": ""})

    assert db.session.get(User, beheer["ids"]["alice"]).role == "user"


# ══════════════════════════════════════════════════════════════
#  7. Resultaatbestanden: atomair, met slot, niet tijdens een analyse
# ══════════════════════════════════════════════════════════════

def test_mislukt_schrijven_laat_het_oude_bestand_heel(tmp_path):
    from job_store import write_json_atomic
    pad = tmp_path / "x_results.json"
    pad.write_text(json.dumps({"oud": True}))

    with pytest.raises(TypeError):
        write_json_atomic(str(pad), {"nieuw": object()})

    assert json.loads(pad.read_text()) == {"oud": True}
    assert [p.name for p in tmp_path.iterdir()] == ["x_results.json"], "tijdelijk bestand bleef"


def test_event_editor_laat_bij_een_schrijffout_het_oude_bestand_heel(tmp_path):
    import event_api
    event_api.save_events("job-12345", str(tmp_path), [])
    pad = tmp_path / "job-12345_events.json"
    voor = pad.read_text()

    with pytest.raises(TypeError):
        event_api.save_events("job-12345", str(tmp_path),
                              [{"id": "a", "type": "OA", "t_start": 1.0, "t_end": 11.0,
                                "source": "manual", "kapot": object()}])

    assert pad.read_text() == voor


@pytest.mark.parametrize("bestand", ["app.py", "tasks.py", "event_api.py"])
def test_geen_losse_json_schrijver_meer(bestand):
    """Elk JSON-bestand van een studie gaat via job_store.write_json_atomic."""
    import re
    bron = open(os.path.join(os.path.dirname(app_module.__file__), bestand)).read()
    los = re.findall(r'with open\([^)]*"w"[^)]*\) as \w+:\n\s+json\.dump\(', bron)
    assert los == []


def test_event_wijzigingen_nemen_het_slot_van_de_studie(tmp_path, monkeypatch):
    import contextlib

    import event_api
    genomen = []

    @contextlib.contextmanager
    def _slot(map_, job_id):
        genomen.append(job_id)
        yield

    monkeypatch.setattr(event_api, "job_lock", _slot)
    event_api.toggle_event_at("job-12345", str(tmp_path), "OA", 100.0, 10.0)
    event_api.save_events("job-12345", str(tmp_path), [])

    assert genomen == ["job-12345", "job-12345"]


def test_slot_houdt_een_tweede_schrijver_tegen(tmp_path):
    import threading
    import time

    from job_store import job_lock
    volgorde = []

    def _tweede():
        with job_lock(str(tmp_path), "job-12345"):
            volgorde.append("tweede")

    with job_lock(str(tmp_path), "job-12345"):
        t = threading.Thread(target=_tweede)
        t.start()
        time.sleep(0.3)
        volgorde.append("eerste")
    t.join(5)

    assert volgorde == ["eerste", "tweede"]


@pytest.mark.parametrize("methode,pad,body", [
    ("POST", f"/api/edf/{JOB_A}/events/toggle", {"type": "OA", "t_click": 100, "duration": 10}),
    ("POST", f"/api/scoring/{JOB_A}/save", {"hypnogram": ["W", "N2"], "n_changes": 1}),
    ("POST", f"/api/results/{JOB_A}/report", {"patient_info": {"diagnosis": "x"}}),
    ("POST", f"/api/results/{JOB_A}/conclusion", {"conclusion": "x"}),
])
def test_geen_wijziging_terwijl_de_analyse_loopt(wereld, monkeypatch, methode, pad, body):
    """Wat tijdens een herberekening wordt opgeslagen, overschrijft de worker daarna stil."""
    monkeypatch.setattr(app_module, "_rq_status", lambda rq_id: "started")
    wereld["redis"].set(f"{JOB_A}_regen_rq", "rq-9")
    voor = open(wereld["results_path"]).read()
    with app.test_client() as client:
        _login(client, "alice")
        resp = client.open(pad, method=methode, json=body)

    assert resp.status_code == 409
    assert open(wereld["results_path"]).read() == voor
    assert not wereld["queue"].jobs
    for naam in ("events", "corrections", "conclusion"):
        assert not os.path.exists(os.path.join(wereld["upload_dir"], f"{JOB_A}_{naam}.json"))


# ══════════════════════════════════════════════════════════════
#  8. Opstarten zonder echte geheimen
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("sleutel", [None, "", "supersecretkey", "VERANDER_DIT_NAAR_IETS"])
def test_start_weigert_een_standaardsleutel(sleutel):
    from startup_checks import InsecureDefaults, check_secret_key
    with pytest.raises(InsecureDefaults):
        check_secret_key(sleutel, allow_insecure=False)
    check_secret_key(sleutel, allow_insecure=True)      # alleen met de uitdrukkelijke vlag


def test_start_aanvaardt_een_echte_sleutel():
    from startup_checks import check_secret_key
    check_secret_key("f3a9" * 16, allow_insecure=False)


@pytest.mark.parametrize("wachtwoord", [None, "", "admin", "VERANDER_DIT_WACHTWOORD"])
def test_geen_beheerder_met_standaardwachtwoord(wachtwoord):
    from startup_checks import InsecureDefaults, check_admin_password
    with pytest.raises(InsecureDefaults):
        check_admin_password(wachtwoord, allow_insecure=False)


def _start_app(tmp_path, extra=None, code="import app; print(app.app.config['SECRET_KEY'])"):
    """De echte import, in een schoon proces zonder geconfigureerde sleutel."""
    import subprocess
    import sys
    omgeving = {k: v for k, v in os.environ.items()
                if k not in ("YASAFLASKIFIED_SECRET_KEY", "SECRET_KEY",
                            "YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS")}
    omgeving.update(
        YASAFLASKIFIED_UPLOAD_FOLDER=str(tmp_path / "u"),
        YASAFLASKIFIED_PROCESSED_FOLDER=str(tmp_path / "p"),
        YASAFLASKIFIED_LOG_FILE=str(tmp_path / "l" / "app.log"),
        YASAFLASKIFIED_SQLALCHEMY_DATABASE_URI="sqlite:///" + str(tmp_path / "i" / "users.db"),
        PYTHONPATH=os.path.dirname(app_module.__file__),
    )
    omgeving.update(extra or {})
    return subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), env=omgeving,
                          capture_output=True, text=True, timeout=120)


def test_installatie_zonder_sleutel_blijft_starten_met_een_eigen_sleutel(tmp_path):
    """Een bestaande installatie zonder eigen sleutel mag haar gebruikers niet buitensluiten:
    ze start, met een willekeurige sleutel die bewaard blijft en bij elke start dezelfde is."""
    eerste = _start_app(tmp_path)
    tweede = _start_app(tmp_path)

    assert eerste.returncode == 0, eerste.stderr[-500:]
    sleutel = eerste.stdout.strip().splitlines()[-1]
    assert sleutel != "supersecretkey" and len(sleutel) >= 64
    assert tweede.stdout.strip().splitlines()[-1] == sleutel
    bestand = tmp_path / "i" / "secret_key"
    assert bestand.read_text().strip() == sleutel
    assert (bestand.stat().st_mode & 0o777) == 0o600


def test_zonder_sleutel_en_zonder_schrijfbare_map_start_de_app_niet(tmp_path):
    (tmp_path / "i").write_text("geen map")          # de sleutel kan nergens bewaard worden
    zonder = _start_app(tmp_path, extra={
        "YASAFLASKIFIED_SQLALCHEMY_DATABASE_URI":
            "sqlite:///" + str(tmp_path / "i" / "x" / "users.db")})
    assert zonder.returncode != 0 and "SECRET_KEY" in zonder.stderr


def test_sleutelbestand_is_veilig_bij_gelijktijdige_start(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from startup_checks import load_or_create_secret_key
    with ThreadPoolExecutor(8) as pool:
        sleutels = set(pool.map(lambda _: load_or_create_secret_key(str(tmp_path)), range(16)))
    assert len(sleutels) == 1


def test_oude_gebruiker_overleeft_start_zonder_sleutel_en_zonder_beheerwachtwoord(tmp_path):
    """Een oude databank: gebruiker met geldige hash, beheerder met een kapotte hash, geen
    ADMIN_PASSWORD. De toepassing start, de gebruiker meldt aan, en de beheerder krijgt geen
    standaardwachtwoord."""
    import sqlite3

    from werkzeug.security import generate_password_hash
    schema = _start_app(tmp_path, code="import app; app.initialize_database()",
                        extra={"YASAFLASKIFIED_ADMIN_PASSWORD": "eenmalig-voor-het-schema"})
    assert schema.returncode == 0, schema.stderr[-800:]
    con = sqlite3.connect(tmp_path / "i" / "users.db")
    con.execute("update user set password='kapot' where username='admin'")
    con.execute("insert into user (username, password, role, language) values (?, ?, 'user', 'nl')",
                ("oudegebruiker", generate_password_hash("geheim-van-vroeger")))
    con.commit()
    con.close()

    code = (
        "import app\n"
        "from werkzeug.security import check_password_hash as chk\n"
        "app.initialize_database()\n"
        "with app.app.app_context():\n"
        "    u = app.User.query.filter_by(username='oudegebruiker').first()\n"
        "    a = app.User.query.filter_by(username='admin').first()\n"
        "    print('UIT', chk(u.password, 'geheim-van-vroeger'), a.password)\n")
    uit = _start_app(tmp_path, code=code)
    assert uit.returncode == 0, uit.stderr[-800:]
    regel = [x for x in uit.stdout.splitlines() if x.startswith("UIT")][-1].split()
    assert regel[1] == "True"          # de oude gebruiker houdt zijn wachtwoord
    assert regel[2] == "kapot"         # de beheerder kreeg geen standaardwachtwoord


def test_onthoud_cookie_volgt_de_sessie_instelling():
    assert app.config["REMEMBER_COOKIE_SECURE"] == app.config["SESSION_COOKIE_SECURE"]


# ══════════════════════════════════════════════════════════════
#  9. Het bronbestand heet niet naar de job
# ══════════════════════════════════════════════════════════════

def _nep_edfplus(monkeypatch):
    import generate_edfplus as ge
    gemaakt = []

    def _maak(edf_path, results, output_path):
        gemaakt.append(edf_path)
        with open(output_path, "wb") as f:
            f.write(b"NIEUW")
        return output_path
    monkeypatch.setattr(ge, "generate_edfplus", _maak)
    return gemaakt


def test_verouderde_edfplus_wordt_opnieuw_gemaakt_bij_een_echte_bronnaam(wereld, monkeypatch):
    """De toets van 0.40.3 gebruikte `{job}.edf` als bron; echte uploads heten anders."""
    gemaakt = _nep_edfplus(monkeypatch)
    scored = os.path.join(wereld["upload_dir"], f"{JOB_A}_scored.edf")
    with open(scored, "wb") as f:
        f.write(b"OUD")
    os.utime(scored, (1_000_000, 1_000_000))
    with app.test_client() as client:
        _login(client, "alice")
        resp = client.get(f"/results/{JOB_A}/edfplus")

    assert resp.status_code == 200 and resp.data == b"NIEUW"
    assert gemaakt == [wereld["bron"]]


def test_rapport_opslaan_vernieuwt_de_edfplus_bij_een_echte_bronnaam(wereld, monkeypatch):
    import generate_pdf_report as gp
    monkeypatch.setattr(gp, "generate_pdf_report", lambda *a, **k: None)
    gemaakt = _nep_edfplus(monkeypatch)
    with app.test_client() as client:
        _login(client, "alice")
        resp = client.post(f"/api/results/{JOB_A}/report",
                           json={"patient_info": {"diagnosis": "x"}})

    assert resp.status_code == 200
    assert gemaakt == [wereld["bron"]]


def test_een_bronpad_wordt_op_een_plaats_opgelost():
    """Vijf plekken zochten elk op hun eigen manier; alleen job_store kent de naamgeving."""
    map_ = os.path.dirname(app_module.__file__)
    for bestand in ("app.py", "tasks.py", "edf_api.py", "event_review.py"):
        assert "source_candidates(" not in open(os.path.join(map_, bestand)).read(), bestand


# ══════════════════════════════════════════════════════════════
#  11. Bestaande gebruikers en oude studies verliezen geen toegang
# ══════════════════════════════════════════════════════════════

@pytest.fixture()
def oude_studie(wereld):
    """De studie van alice zoals ze er vóór de Job-tabel uitzag: alleen de JSON-bestanden."""
    with app.app_context():
        Job.query.filter_by(job_id=JOB_A).delete()
        db.session.commit()
    return wereld


@pytest.mark.parametrize("wie", ["alice", "carol", "admin"])
def test_oude_studie_zonder_job_rij_blijft_leesbaar(oude_studie, wie):
    """Eigenaar, collega van dezelfde site en beheerder openen een studie zonder Job-rij."""
    with app.test_client() as client:
        _login(client, wie)
        resp = client.get(f"/api/results/{JOB_A}")
    assert resp.status_code == 200


@pytest.mark.parametrize("wie", ["alice", "carol"])
def test_oude_studie_zonder_job_rij_blijft_heranalyseerbaar(oude_studie, wie):
    oude_studie["redis"].set(f"{JOB_A}_filepath", oude_studie["bron"])
    with app.test_client() as client:
        _login(client, wie)
        resp = _analyze(client, JOB_A)
    assert resp.status_code in (301, 302) and "status" in resp.headers["Location"]
    assert len(oude_studie["queue"].jobs) == 1
    with open(os.path.join(oude_studie["upload_dir"], f"{JOB_A}_config.json")) as f:
        assert json.load(f)["owner_username"] == "alice"     # de eigenaar blijft de eigenaar


def test_eigenaar_van_een_oude_studie_zonder_job_rij_mag_ze_nog_wissen(oude_studie):
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")
    assert not os.path.exists(oude_studie["results_path"])


def test_eigenaar_met_job_rij_zonder_eigenaar_mag_nog_wissen(wereld):
    """Een rij uit de backfill zonder eigenaar: het JSON-bestand blijft dan de bron."""
    with app.app_context():
        rij = Job.query.filter_by(job_id=JOB_A).first()
        rij.owner_id, rij.owner_username = None, None
        db.session.commit()
    with app.test_client() as client:
        _login(client, "alice")
        client.post(f"/results/{JOB_A}/delete")
    assert not os.path.exists(wereld["results_path"])


def test_heranalyse_van_een_oude_studie_registreert_de_oorspronkelijke_eigenaar(oude_studie):
    oude_studie["redis"].set(f"{JOB_A}_filepath", oude_studie["bron"])
    with app.test_client() as client:
        _login(client, "carol")
        _analyze(client, JOB_A)
    rij = _job(JOB_A)
    assert rij.owner_username == "alice" and rij.site_id == oude_studie["site_a"]
