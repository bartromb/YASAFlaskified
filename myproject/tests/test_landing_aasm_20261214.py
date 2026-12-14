"""
tests/test_landing_aasm_20261214.py — de AASM v3-uitleg op de productpagina (0.40.9).

Wat hier stil kan rotten:
  1. De sectie wordt met samengestelde sleutels gebouwd (`'fp_aasm_' ~ k ~ '_r'`). De toets die
     sjablonen op onbestaande sleutels naloopt, ziet alleen letterlijke namen; een ontbrekende
     vertaling toont hier dus de sleutelnaam op de pagina zonder dat iets faalt.
  2. Elke regel heeft twee helften: wat de handleiding vraagt en wat de software doet. Een regel
     waarvan één helft wegvalt, leest als een bewering zonder bron.
  3. De pagina mag niets beloven wat het verslag niet toont: de robuustheidsgraad A/B/C is sinds
     lang van het verslag, en FHIR-export en de editor bestaan al en horen niet op de roadmap.
  4. De tegelpagina van de kliniek verwijst naar de uitleg; die link moet op een bestaand anker
     uitkomen.
"""
import re

import pytest
from app import LANDING_HOSTS, app, db
from i18n import TRANSLATIONS

LANGS = ("nl", "fr", "en", "de")
REGELS = ("stage", "apnea", "type", "hyp", "desat", "arousal", "rera", "csr", "index", "plm")
LANDING_HOST = sorted(LANDING_HOSTS)[0]


@pytest.fixture(autouse=True)
def _db():
    with app.app_context():
        db.drop_all()
        db.create_all()
        yield
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client():
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client()


def _pagina(client, pad, host, lang):
    basis = f"http://{host}"
    with client.session_transaction(base_url=basis) as sess:
        sess["lang"] = lang
    resp = client.get(pad, base_url=basis)
    assert resp.status_code == 200, (pad, host, lang, resp.status_code)
    return resp.get_data(as_text=True)


def _sectie(html, naam):
    a = html.find(f'<section id="{naam}"')
    assert a != -1, f"sectie {naam} ontbreekt"
    return html[a:html.find("</section>", a)]


def _tekst(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


@pytest.mark.parametrize("lang", LANGS)
def test_elke_regel_staat_er_met_beide_helften(client, lang):
    sectie = _sectie(_pagina(client, "/about", "sleepai.be", lang), "aasm")
    assert "fp_aasm_" not in sectie, f"{lang}: een sleutelnaam staat op de pagina"
    for k in REGELS:
        a = sectie.find(f'id="aasm-{k}"')
        assert a != -1, f"{lang}: regel {k} ontbreekt"
        blok = sectie[a:sectie.find('<div class="rule"', a + 1) if sectie.find(
            '<div class="rule"', a + 1) != -1 else len(sectie)]
        for helft in ("t", "r", "h"):
            verwacht = TRANSLATIONS[f"fp_aasm_{k}_{helft}"][lang]
            assert len(verwacht) > 4
            # Jinja escapet o.a. de apostrof; vergelijk op de eerste woorden zonder leestekens.
            kop = re.split(r"['’\"&<>]", verwacht)[0].strip()[:40]
            assert kop and kop in _tekst(blok), f"{lang}: {k}_{helft} staat niet in zijn regel"


@pytest.mark.parametrize("sleutel", [f"fp_aasm_{k}_{h}" for k in REGELS for h in ("t", "r", "h")]
                         + ["fp_aasm_title", "fp_aasm_lead", "fp_aasm_not_b", "fp_aasm_profile_b",
                            "landing_aasm_link"])
def test_uitleg_bestaat_in_vier_talen(sleutel):
    rij = TRANSLATIONS[sleutel]
    assert set(rij) >= set(LANGS), sleutel
    assert all(rij[lang].strip() for lang in LANGS), sleutel
    if not sleutel.endswith("_t"):
        assert len({rij[lang] for lang in LANGS}) == 4, f"{sleutel}: een taal is een kopie"


@pytest.mark.parametrize("lang", LANGS)
def test_de_drempels_van_de_handleiding_staan_er(client, lang):
    """De getallen zijn taalonafhankelijk: 90 % en 10 s bij apneu, 30 %, 3 % en 4 % bij hypopneu."""
    tekst = _tekst(_sectie(_pagina(client, "/about", "sleepai.be", lang), "aasm"))
    for k, getallen in {"apnea_r": ("≥ 90 %", "≥ 10 s"), "hyp_r": ("≥ 30 %", "≥ 3 %", "≥ 4 %"),
                        "arousal_r": ("≥ 3 s", "≥ 10 s"), "csr_r": ("≥ 40 s", "≥ 5")}.items():
        for g in getallen:
            assert g in TRANSLATIONS[f"fp_aasm_{k}"][lang], (lang, k, g)
            assert g in tekst


@pytest.mark.parametrize("lang", LANGS)
def test_pagina_belooft_geen_robuustheidsgraad_meer(client, lang):
    html = _pagina(client, "/about", "sleepai.be", lang)
    for woord in ("robuustheidsgraad", "robustness grade", "note de robustesse", "Robustheitsnote",
                  "PNG/CSV", "PNG en CSV", "PNG and CSV", "PNG et CSV", "PNG und CSV"):
        assert woord not in html, f"{lang}: {woord!r} staat nog op de pagina"


def test_roadmap_noemt_niet_wat_al_bestaat(client):
    roadmap = _sectie(_pagina(client, "/about", "sleepai.be", "nl"), "roadmap")
    assert TRANSLATIONS["fp_road_4_t"]["nl"] not in roadmap          # FHIR-export
    assert TRANSLATIONS["fp_road_6_t"]["nl"] not in roadmap          # editor in de browser
    assert roadmap.count('item coming"') == 3


@pytest.mark.parametrize("lang", LANGS)
def test_navigatie_en_tegelpagina_wijzen_naar_de_uitleg(client, lang):
    product = _pagina(client, "/about", "sleepai.be", lang)
    assert 'href="#aasm"' in product and '<section id="aasm"' in product
    tegels = _pagina(client, "/", LANDING_HOST, lang)
    assert 'href="/about#aasm"' in tegels
    assert TRANSLATIONS["landing_aasm_link"][lang].split("'")[0] in _tekst(tegels)
    assert "<script" not in tegels


# ── Opmaak 0.40.10: geen pictogrammen, niets van buiten, geen script ──────────

@pytest.mark.parametrize("lang", LANGS)
def test_productpagina_laadt_niets_van_buiten_en_draagt_geen_pictogrammen(client, lang):
    """De pagina haalde lettertypes en Bootstrap bij derden; elke bezoeker van een kliniekpagina
    gaf zo zijn adres aan die partijen. Pictogrammen waren emoji in het sjabloon en in één tekst."""
    html = _pagina(client, "/about", "sleepai.be", lang)
    kop = html[:html.find("</head>")]
    assert not re.search(r"""(?:href|src)=["']https?://""", kop), "de kop laadt iets van buiten"
    assert "<script" not in html and "@import" not in html and "url(http" not in html
    emoji = re.findall("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️〰]", html)
    assert emoji == [], f"{lang}: {sorted(set(emoji))}"
    assert 'class="bi ' not in html, "pictogramlettertype van Bootstrap"


def test_aanmeldformulier_staat_er_nog_volledig(client):
    html = _pagina(client, "/about", "sleepai.be", "nl")
    formulier = html[html.find("<form"):html.find("</form>")]
    for stuk in ('method="POST"', 'action="/login"', 'name="csrf_token"', 'name="username"',
                 'name="password"', 'autocomplete="current-password"', 'type="submit"'):
        assert stuk in formulier, stuk
    assert formulier.count("<label for=") == 2
