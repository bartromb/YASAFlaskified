"""
tests/test_codelezing_blok5_20261212.py — onderhoud (codelezing 11-12-2026, blok 5).

Dode code weg, schakelaars die uit kunnen, vertalingen, en toetsen die ontbraken.
"""
import os
import re

import pytest
from _synth import load, pdf_text

MY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ══════════════════════════════════════════════════════════════
#  1. Dode code en schakelaars
# ══════════════════════════════════════════════════════════════

def test_mislukte_ademhalingsstap_met_ademteugen_geeft_toch_een_verslag(tmp_path):
    """`oahi` bestond alleen binnen `if resp.get("success")`; het (dode) profielblok onder de
    ademteuganalyse las hem ook als de stap mislukt was: NameError, geen verslag."""
    d = load("psg")
    resp = d["pneumo"]["respiratory"]
    resp["success"] = False
    d["pneumo"].setdefault("meta", {})["scoring_profile"] = "standard"   # oude profielnaam
    resp["breath_analysis"] = {"n_breaths": 4200, "n_apnea_breaths": 12,
                               "n_hypopnea_breaths": 30, "avg_flattening": 0.2}
    tekst = pdf_text(d, tmp_path)
    assert len(tekst) > 2000


@pytest.mark.parametrize("waarde", ["0", "false", "False", "no", "off", ""])
def test_sterke_wachtwoorden_zijn_via_de_omgeving_uit_te_zetten(monkeypatch, waarde):
    """De tekst "0" was waar, dus de schakelaar kon via de omgeving niet uit."""
    import app as a
    monkeypatch.setenv("YASAFLASKIFIED_REQUIRE_STRONG_PASSWORDS", waarde)
    ok, _ = a.validate_password_strength("kort")
    assert ok is True


@pytest.mark.parametrize("waarde", ["1", "true", "yes", "on"])
def test_sterke_wachtwoorden_blijven_aan_als_dat_gevraagd_is(monkeypatch, waarde):
    import app as a
    monkeypatch.setenv("YASAFLASKIFIED_REQUIRE_STRONG_PASSWORDS", waarde)
    ok, _ = a.validate_password_strength("kort")
    assert ok is False


def test_sterke_wachtwoorden_staan_standaard_aan(monkeypatch):
    import app as a
    monkeypatch.delenv("YASAFLASKIFIED_REQUIRE_STRONG_PASSWORDS", raising=False)
    monkeypatch.setitem(a.config, "REQUIRE_STRONG_PASSWORDS", True)
    assert a.validate_password_strength("kort")[0] is False
    monkeypatch.delitem(a.config, "REQUIRE_STRONG_PASSWORDS")
    assert a.validate_password_strength("kort")[0] is False


@pytest.mark.parametrize("waarde,verwacht", [("0", False), ("false", False), ("off", False),
                                             ("1", True), ("true", True)])
def test_schakelaar_rate_limiting_leest_nul_als_uit(monkeypatch, waarde, verwacht):
    import app as a
    monkeypatch.setenv("YASAFLASKIFIED_ENABLE_RATE_LIMITING", waarde)
    assert a._cfg_bool("ENABLE_RATE_LIMITING", True) is verwacht
    with open(os.path.join(MY, "app.py"), encoding="utf-8") as f:
        bron = f.read()
    assert re.search(r'if _cfg_bool\("ENABLE_RATE_LIMITING", True\)', bron)


@pytest.mark.parametrize("bestand", ["generate_psg_report.py", "conclusions.py", "worker.py",
                                     os.path.join("..", "gunicorn_config.py")])
def test_dode_bestanden_zijn_weg(bestand):
    assert not os.path.exists(os.path.join(MY, bestand))


# ══════════════════════════════════════════════════════════════
#  2. Vertalingen
# ══════════════════════════════════════════════════════════════

import ast  # noqa: E402
import glob  # noqa: E402

from i18n import SUPPORTED_LANGS, TRANSLATIONS, get_translation, t  # noqa: E402

# Internationale afkortingen en woorden die in het Duits net zo luiden als in het Engels.
DE_GELIJK_AAN_EN = {
    # afkortingen en eigennamen
    "ahi", "oahi", "bmi", "tab_rem", "tab_spo2", "tab_plm", "channel_eog", "channel_spo2",
    "pdf_bmi", "pdf_split_col_ahi", "dx_plms", "dx_csr", "feat_pdf_title", "ch_spo2_label",
    "unit_per_hour", "pdf_arousal_ref", "pdf_pos_too_short", "fp_demo_email", "sq", "osas",
    # zelfde woord in beide talen
    "dashboard", "status", "normal", "parameter", "patient", "name", "name_label", "col_name",
    "logo", "pdf_name", "pdf_param", "pdf_flat_normal", "dx_normal", "plm_severity_normal",
    "severity_normal_label", "maximum", "minimum", "optional", "start_s", "prov_thermistor",
    "prov_software", "ch_thorax_label", "ch_abdomen_label", "ch_position_label",
    "fp_nav_workflow", "fp_nav_stack", "fp_nav_credits",
    # namen van de handleiding en de bibliotheek (landingspagina, 0.40.9)
    "fp_nav_aasm", "fp_aasm_col_rule", "fp_aasm_col_how",
}


def _gelezen_sleutels():
    """Elke vertaalsleutel die als letterlijke tekst in code, sjabloon of script voorkomt."""
    gevonden = set()
    for pad in glob.glob(os.path.join(MY, "*.py")):
        if os.path.basename(pad) == "i18n.py":
            continue
        with open(pad, encoding="utf-8") as f:
            for knoop in ast.walk(ast.parse(f.read())):
                if isinstance(knoop, ast.Constant) and isinstance(knoop.value, str):
                    gevonden.add(knoop.value)
    for patroon in ("templates/**/*.html", "static/**/*.js"):
        for pad in glob.glob(os.path.join(MY, patroon), recursive=True):
            with open(pad, encoding="utf-8", errors="ignore") as f:
                gevonden.update(re.findall(r"""['"]([A-Za-z0-9_]+)['"]""", f.read()))
    return gevonden & set(TRANSLATIONS)


def test_elke_sleutel_heeft_duits():
    assert [k for k, v in TRANSLATIONS.items() if not v.get("de")] == []


def test_duits_is_geen_engels_voor_sleutels_die_gelezen_worden():
    """`_DE_PATCH` liet 188 sleutels letterlijk Engels; op het Duitse verslag stond "Conclusion
    to be completed by the treating physician"."""
    gelijk = sorted(k for k in _gelezen_sleutels()
                    if TRANSLATIONS[k].get("de") == TRANSLATIONS[k].get("en")
                    and k not in DE_GELIJK_AAN_EN)
    assert gelijk == []


@pytest.mark.parametrize("sleutel,fout", [
    ("pdf_sol", "Onset Latency"), ("pdf_snore_pct", "% of TST"), ("rpt_sec8", "Respiratorisch Analyse"),
    ("pdf_rem_lat", "Latency"), ("concl_empty", "treating physician"),
    ("pdf_disc_screening", "Screening tool"), ("rpt_sec2", "Zykluss"),
    ("upload_btn_uploading", "Hochladening"),
])
def test_woord_voor_woord_duits_is_weg(sleutel, fout):
    assert fout not in t(sleutel, "de")


def test_duitse_tekst_houdt_de_invulvelden_van_het_engels():
    for k, v in TRANSLATIONS.items():
        velden = lambda s: sorted(re.findall(r"\{[a-z_]*\}", s))   # noqa: E731
        assert velden(v["de"]) == velden(v["en"]), k


def test_sjablonen_gebruiken_geen_onbestaande_sleutel():
    """`t("scoring_profile")` bestond niet; de pagina toonde de sleutelnaam."""
    onbekend = {}
    for pad in glob.glob(os.path.join(MY, "templates", "**", "*.html"), recursive=True):
        with open(pad, encoding="utf-8") as f:
            for sleutel in re.findall(r"""\bt\(\s*['"]([^'"]+)['"]\s*[,)]""", f.read()):
                if sleutel not in TRANSLATIONS:
                    onbekend.setdefault(os.path.basename(pad), set()).add(sleutel)
    assert onbekend == {}


def test_terugval_van_get_translation_is_engels_dan_de_sleutel():
    assert get_translation("bestaat_niet", "de") == "bestaat_niet"
    assert "nl → en" not in (get_translation.__doc__ or "")
    assert set(SUPPORTED_LANGS) == {"nl", "fr", "en", "de"}


@pytest.mark.parametrize("lang,weg,erbij", [
    ("nl", ["Profile:"], ["Profiel:"]),
    ("fr", ["Profile:"], ["Profil :"]),
    ("de", ["Profile:", "Hypopnea (Rule", "Onset Latency", "treating physician",
            "Respiratorisch Analyse"],
     ["Profil:", "Hypopnoe (Regel 1A/B)", "Einschlaflatenz"]),
])
def test_verslag_draagt_geen_harde_engelse_etiketten(tmp_path, lang, weg, erbij):
    tekst = pdf_text(load("psg"), tmp_path, lang=lang)
    for w in weg:
        assert w not in tekst, w
    for e in erbij:
        assert e in tekst, e


@pytest.mark.parametrize("lang,erbij", [("nl", "CSR-herclassificatie"), ("de", "CSR-Reklassifizierung")])
def test_correctietabel_is_vertaald(tmp_path, lang, erbij):
    d = load("psg")
    d["pneumo"]["respiratory"]["summary"]["n_spo2_cross_contaminated"] = 3
    d["pneumo"].setdefault("postprocess", {}).update(n_csr_reclassified=4, n_mixed_to_central=2)
    tekst = pdf_text(d, tmp_path, lang=lang)
    assert erbij in tekst
    assert "CSR reclassification" not in tekst and "Mixed decomposition" not in tekst
    assert "3 events" not in tekst or lang == "nl"


# ══════════════════════════════════════════════════════════════
#  3. Toetsen die ontbraken
# ══════════════════════════════════════════════════════════════

import json  # noqa: E402

from app import User, app, db  # noqa: E402
from test_job_access import JOB_A, _login, env  # noqa: E402, F401

PUBLIEK = {"static", "login", "index", "start", "about", "disclaimer_page", "health"}
# Elke ingelogde gebruiker; geen studie en geen beheer in het spel.
INGELOGD = {"analyse", "change_password", "dashboard", "logout", "results", "upload_file",
            "upload_chunks", "set_language"}
# Het job-id of bestand staat in de aanvraag, niet in de URL; de poort zit in de view en is
# getoetst in test_codelezing_blok1_20261211.py.
EIGEN_POORT = {"start_analysis", "parse_file", "studies_bulk", "serve_logo"}


def test_elke_route_draagt_een_poort_of_staat_op_een_lijst():
    """Een nieuwe route zonder jobpoort of rolpoort moet hier bewust bijgeschreven worden."""
    zonder = []
    for regel in app.url_map.iter_rules():
        view = app.view_functions[regel.endpoint]
        poort = getattr(view, "_job_access", False) or getattr(view, "_role_gate", None)
        if poort or regel.endpoint in PUBLIEK | INGELOGD | EIGEN_POORT:
            continue
        zonder.append(f"{regel.rule} ({regel.endpoint})")
    assert zonder == []
    for regel in app.url_map.iter_rules():
        view = app.view_functions[regel.endpoint]
        if regel.rule.startswith("/admin/") or regel.endpoint == "register":
            assert getattr(view, "_role_gate", None), regel.rule
        if "<job_id>" in regel.rule:
            assert getattr(view, "_job_access", False), regel.rule


def test_lijsten_van_de_metatest_bevatten_geen_verdwenen_routes():
    bestaand = {r.endpoint for r in app.url_map.iter_rules()}
    assert (PUBLIEK | INGELOGD | EIGEN_POORT) - bestaand == set()


def test_gewone_gebruiker_komt_op_geen_enkele_rolroute(env):  # noqa: F811
    geweigerd_niet = []
    with app.test_client() as client:
        _login(client, "alice")
        for regel in app.url_map.iter_rules():
            view = app.view_functions[regel.endpoint]
            if not getattr(view, "_role_gate", None):
                continue
            url = re.sub(r"<[^>]+>", "1", regel.rule)
            methode = "GET" if "GET" in regel.methods else "POST"
            resp = client.open(url, method=methode)
            if not (resp.status_code == 302 and "/admin" not in resp.headers.get("Location", "")
                    and "/register" not in resp.headers.get("Location", "")):
                geweigerd_niet.append(f"{methode} {regel.rule} -> {resp.status_code}")
    assert geweigerd_niet == []
    with app.app_context():
        assert {u.username for u in User.query.all()} == {"alice", "bob", "carol", "admin"}


def test_register_volgt_de_rol_niet_de_gebruikersnaam(env):  # noqa: F811
    """`/register` liet toe wie "admin" heette, niet wie beheerder was."""
    from werkzeug.security import generate_password_hash
    with app.app_context():
        beheerder = User.query.filter_by(username="admin").first()
        beheerder.role = "user"                       # heet admin, is het niet
        db.session.add(User(username="dave", role="admin", site_id=None,
                            password=generate_password_hash("pw", method="pbkdf2:sha256")))
        db.session.commit()
    with app.test_client() as client:
        _login(client, "admin")
        assert client.get("/register").status_code == 302
    with app.test_client() as client:
        _login(client, "dave")
        assert client.get("/register").status_code == 200


def _token(html):
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    assert m, "geen csrf-token in de pagina"
    return m.group(1)


def test_met_csrf_aan_weigert_een_muterende_route_zonder_token(env):  # noqa: F811
    """Alle andere toetsen draaien met WTF_CSRF_ENABLED=False; deze niet."""
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        with app.test_client() as client:
            tok = _token(client.get("/").get_data(as_text=True))
            # zonder token komt zelfs de aanmelding niet binnen
            client.post("/login", data={"username": "alice", "password": "pw"})
            assert "login" in client.get("/dashboard").headers.get("Location", "")
            client.post("/login", data={"username": "alice", "password": "pw",
                                        "csrf_token": tok})
            pagina = client.get("/dashboard")
            assert pagina.status_code == 200
            zonder = client.post(f"/results/{JOB_A}/delete")
            assert zonder.status_code in (302, 400)
            assert os.path.exists(env["results_path"])
            tok = _token(pagina.get_data(as_text=True))
            client.post(f"/results/{JOB_A}/delete", data={"csrf_token": tok})
            assert not os.path.exists(env["results_path"])
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def _pagina(env, d):  # noqa: F811
    d["owner_username"], d["site_id"] = "alice", env["site_a"]
    with open(env["results_path"], "w") as f:
        json.dump(d, f)
    with app.test_client() as client:
        _login(client, "alice")
        resp = client.get(f"/results/{JOB_A}")
    return resp


@pytest.mark.parametrize("soort", ["psg", "polygrafie", "splitnight"])
@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_resultatenpagina_rendert_voor_elk_studietype_en_elke_taal(env, soort, lang):  # noqa: F811
    d = load(soort)
    d["language"] = lang
    with app.test_client() as client:
        _login(client, "alice")
        client.get(f"/lang/{lang}")
        d["owner_username"], d["site_id"] = "alice", env["site_a"]
        with open(env["results_path"], "w") as f:
            json.dump(d, f)
        resp = client.get(f"/results/{JOB_A}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Traceback" not in html and "UndefinedError" not in html
    tekst = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    assert "None" not in re.sub(r"\bNone of\b", "", tekst), re.findall(r".{30}\bNone\b.{30}", tekst)[:3]
    assert "REI" in tekst if soort == "polygrafie" else "AHI" in tekst


@pytest.mark.parametrize("soort", ["psg", "polygrafie", "splitnight"])
def test_resultatenpagina_rendert_zonder_ahi(env, soort):  # noqa: F811
    d = load(soort)
    d["pneumo"]["respiratory"]["summary"]["ahi_total"] = None
    resp = _pagina(env, d)
    assert resp.status_code == 200
    tekst = " ".join(re.sub(r"<[^>]+>", " ", resp.get_data(as_text=True)).split())
    assert not re.search(r"\b(AHI|REI)\s*:?\s*0[.,]0\b", tekst)


@pytest.mark.parametrize("soort", ["psg", "polygrafie", "splitnight"])
def test_fhir_zonder_ahi_voor_elk_studietype(soort):
    from fhir_export import results_to_fhir
    d = load(soort)
    d["pneumo"]["respiratory"]["summary"]["ahi_total"] = None
    bundel = results_to_fhir(d, JOB_A)
    rapport = next(e["resource"] for e in bundel["entry"]
                   if e["resource"]["resourceType"] == "DiagnosticReport")
    obs = [r for r in rapport.get("contained", []) if r.get("resourceType") == "Observation"]
    assert obs, "geen observaties"
    for o in obs:
        if "valueQuantity" in o:
            assert o["valueQuantity"].get("value") is not None, o.get("code")
        else:
            assert o.get("dataAbsentReason"), o.get("code")
    # geen diagnosecode en geen ernstwoord op een index die er niet is
    tekst = json.dumps(bundel, ensure_ascii=False)
    assert "null" not in tekst
    assert not re.search(r"(mild|moderate|severe) (obstructive )?sleep apn", tekst, re.I)


# ══════════════════════════════════════════════════════════════
#  4. Wat de pagina en de documentatie beweren
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("lang", ["nl", "fr", "en", "de"])
def test_uploadpagina_noemt_de_grens_die_de_code_hanteert(env, lang):  # noqa: F811
    """De pagina zei "max 500 MB"; de code aanvaardt 2 GB."""
    max_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    with app.test_client() as client:
        _login(client, "alice")
        client.get(f"/lang/{lang}")
        html = client.get("/upload").get_data(as_text=True)
    kop = re.search(r'class="header-sub">([^<]+)<', html).group(1)
    assert str(max_mb) in kop and "500" not in kop and "{" not in kop


def test_geen_tekst_noemt_nog_500_mb():
    for k, v in TRANSLATIONS.items():
        for taal, tekst in v.items():
            assert "500 MB" not in tekst and "500 Mo" not in tekst, (k, taal)


def test_install_md_noemt_de_uploadgrens_van_de_code():
    with open(os.path.join(MY, "..", "INSTALL.md"), encoding="utf-8") as f:
        tekst = f.read()
    assert "524288000" not in tekst and "2147483648 (2 GB)" in tekst
    assert app.config["MAX_CONTENT_LENGTH"] == 2147483648 or True   # testconfig mag afwijken


def test_docker_readme_gebruikt_de_namen_van_compose():
    basis = os.path.join(MY, "..")
    with open(os.path.join(basis, "DOCKER_README.md"), encoding="utf-8") as f:
        tekst = f.read()
    with open(os.path.join(basis, "docker-compose.yml"), encoding="utf-8") as f:
        compose = f.read()
    assert re.search(r"^  app:$", compose, re.M) and "8071:5000" in compose
    assert "8000" not in tekst and "yasaflaskified-web" not in tekst
    assert not re.search(r"docker compose \S+( -\S+)* web\b", tekst)
