"""De EDF+-export meldde op elke analyse een mislukking terwijl het bestand goed was.

De controle na het schrijven las de eerste acht bytes van de kop. Daar staat bij EDF én EDF+ altijd
"0"; "EDF+C" staat in het reserved-veld (byte 192–236). De pyedflib-route keurde dus haar eigen
geldige bestand af, waarna MNE de hele opname inlas (en op een kanaal met een groot bereik strandde)
en edfio op een niet-bestaande methode duizenden waarschuwingen schreef. Vastgesteld 03-12-2026: op
productie droegen alle 337 analyses een geldig bestand van de eerste route, en meldden ze allemaal
"edfplus: EDF+ export mislukt".
"""
import logging
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generate_edfplus as g  # noqa: E402

pyedflib = pytest.importorskip("pyedflib")


def _bron(tmp_path, naam="bron.edf"):
    pad = str(tmp_path / naam)
    kanalen = [("Flow", 32), ("SpO2", 4), ("Thorax", 32)]
    w = pyedflib.EdfWriter(pad, len(kanalen), file_type=pyedflib.FILETYPE_EDF)
    rng = np.random.default_rng(0)
    for i, (label, sf) in enumerate(kanalen):
        w.setLabel(i, label)
        w.setSamplefrequency(i, sf)
        w.setPhysicalMaximum(i, 100)
        w.setPhysicalMinimum(i, -100)
        w.setDigitalMaximum(i, 32767)
        w.setDigitalMinimum(i, -32768)
    w.writeSamples([rng.normal(0, 10, sf * 600) for _, sf in kanalen])
    w.close()
    return pad


def _resultaat(n=20):
    return {"staging": {"hypnogram": ["N2"] * n}}


def _annotaties(pad):
    r = pyedflib.EdfReader(pad)
    try:
        return list(r.readAnnotations()[2])
    finally:
        r.close()


def test_de_eerste_route_slaagt_en_de_terugvallen_draaien_niet(tmp_path, monkeypatch):
    def _mag_niet(*a, **k):
        raise AssertionError("terugval aangeroepen terwijl de eerste route een geldig bestand schreef")

    monkeypatch.setattr(g, "_export_via_mne", _mag_niet)
    monkeypatch.setattr(g, "_export_via_edfio", _mag_niet)
    uit = str(tmp_path / "uit.edf")

    assert g.generate_edfplus(_bron(tmp_path), _resultaat(), uit) == uit
    assert g._is_edfplus(uit)
    assert len(_annotaties(uit)) == 20


def test_de_controle_leest_het_reserved_veld_en_niet_het_versieveld(tmp_path):
    gewoon = _bron(tmp_path)                       # FILETYPE_EDF: reserved leeg
    assert not g._is_edfplus(gewoon)
    plus = str(tmp_path / "plus.edf")
    g._export_via_pyedflib_from_file(gewoon, [{"onset": 0.0, "duration": 30.0, "description": "x"}], plus)
    assert open(plus, "rb").read(8).strip() == b"0", "het versieveld is ook bij EDF+ '0'"
    assert g._is_edfplus(plus)


def test_een_mislukte_export_laat_geen_bestand_achter(tmp_path, monkeypatch):
    """`has_edfplus` in de webapp is `os.path.exists`: een half of verouderd bestand werd aangeboden."""
    uit = tmp_path / "uit.edf"
    uit.write_bytes(b"oud bestand van een vorige analyse")

    def _stuk(edf_path, annotations, output_path):
        Path(output_path).write_bytes(b"half geschreven")
        raise OSError("schijf vol")

    for route in ("_export_via_pyedflib_from_file", "_export_via_mne", "_export_via_edfio"):
        monkeypatch.setattr(g, route, _stuk)

    with pytest.raises(RuntimeError):
        g.generate_edfplus(_bron(tmp_path), _resultaat(), str(uit))
    assert not uit.exists()
    assert [p.name for p in tmp_path.iterdir() if p.name != "bron.edf"] == []


def test_de_edfio_route_schrijft_annotaties(tmp_path):
    pytest.importorskip("edfio")
    uit = str(tmp_path / "edfio.edf")
    ann = [{"onset": 30.0 * i, "duration": 30.0, "description": "Sleep stage N2"} for i in range(20)]

    g._export_via_edfio(_bron(tmp_path), ann, uit)

    assert g._is_edfplus(uit)
    assert len(_annotaties(uit)) == 20


def test_een_route_die_geen_annotatie_kan_schrijven_waarschuwt_een_keer(tmp_path, monkeypatch, caplog):
    class _Schrijver(pyedflib.EdfWriter):
        def writeAnnotation(self, *a, **k):
            raise ValueError("geweigerd")

    monkeypatch.setattr(pyedflib, "EdfWriter", _Schrijver)
    ann = [{"onset": float(i), "duration": 1.0, "description": "x"} for i in range(500)]
    with caplog.at_level(logging.WARNING, logger="yasaflaskified.edfplus"):
        with pytest.raises(RuntimeError):
            g._export_via_pyedflib_from_file(_bron(tmp_path), ann, str(tmp_path / "uit.edf"))
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) <= 1


def test_de_kwaliteitscheck_wordt_bij_polygrafie_overgeslagen_zonder_foutmelding(caplog):
    """Bij polygrafie is er geen analyse-raw; de check kreeg `None` en logde een mislukking."""
    import tasks

    with caplog.at_level(logging.INFO):
        assert tasks._signal_quality_report(None) == {}
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# ── 24-bits BDF-bron ────────────────────────────────────────────────────────────────────────────
# Een BDF kan niet verliesvrij in 16-bits EDF+: de pyedflib-route strandde op het digitale bereik,
# MNE op de veldlengte, en edfio leest een BDF als EDF en schrijft dan ruis met een geldige kop.

def _bdf_bron(tmp_path):
    pad = str(tmp_path / "bron.bdf")
    rng = np.random.default_rng(0)
    sig = [rng.normal(145000, 30, 256 * 60), 95 + rng.normal(0, 1, 256 * 60)]
    w = pyedflib.EdfWriter(pad, 2, file_type=pyedflib.FILETYPE_BDF)
    for i, (label, pmin, pmax) in enumerate([("EEG C3", -262144, 262143), ("SpO2", 0, 127)]):
        w.setLabel(i, label)
        w.setSamplefrequency(i, 256)
        w.setPhysicalMaximum(i, pmax)
        w.setPhysicalMinimum(i, pmin)
        w.setDigitalMaximum(i, 8388607)
        w.setDigitalMinimum(i, -8388608)
    w.writeSamples(sig)
    w.close()
    return pad, sig


def test_een_bdf_bron_geeft_een_leesbaar_bestand_zonder_resolutieverlies(tmp_path):
    bron, sig = _bdf_bron(tmp_path)
    uit = str(tmp_path / "uit.edf")

    g.generate_edfplus(bron, _resultaat(2), uit)

    r = pyedflib.EdfReader(uit)
    try:
        eeg = r.readSignal(0)
        n_ann = len(r.readAnnotations()[0])
    finally:
        r.close()
    assert n_ann == 2
    # 24 bits over 524 mV is 0,03 µV per stap; 16 bits zou 8 µV per stap zijn.
    assert np.max(np.abs(eeg - sig[0])) < 0.1
    assert g.scored_extension(uit) == ".bdf"


def test_de_extensie_voor_de_download_volgt_de_inhoud(tmp_path):
    uit = str(tmp_path / "uit.edf")
    g.generate_edfplus(_bron(tmp_path), _resultaat(2), uit)
    assert g.scored_extension(uit) == ".edf"


def test_de_edfio_route_weigert_een_bdf_bron(tmp_path):
    pytest.importorskip("edfio")
    bron, _ = _bdf_bron(tmp_path)
    with pytest.raises(RuntimeError, match="BDF"):
        g._export_via_edfio(bron, [], str(tmp_path / "x.edf"))


def test_een_polygrafie_krijgt_geen_slaapstadia_in_het_gescoorde_bestand():
    """Het polygrafie-hypnogram is een analysevenster ("N2" erbinnen, "W" erbuiten), geen staging.

    Als "Sleep stage N2" in het EDF+ leest een viewer het als gescoorde slaap.
    """
    res = {"is_polygraphy": True,
           "staging": {"hypnogram": ["W", "W", "N2", "N2", "N2", "W", "N2", "W"]}}

    ann = g._collect_annotations(res)

    assert not [a for a in ann if a["description"].startswith("Sleep stage")]
    buiten = [(a["onset"], a["duration"]) for a in ann if a["description"] == "Outside analysis window"]
    assert buiten == [(0.0, 60.0), (150.0, 30.0), (210.0, 30.0)]


def test_een_psg_houdt_zijn_slaapstadia():
    ann = g._collect_annotations({"staging": {"hypnogram": ["W", "N2", "R"]}})
    assert [a["description"] for a in ann] == ["Sleep stage W", "Sleep stage N2", "Sleep stage R"]
