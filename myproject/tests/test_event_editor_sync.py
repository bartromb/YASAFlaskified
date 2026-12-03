"""Eén klik in de event-editor verving de hele ademhalingssamenvatting (03-12-2026).

`_sync_to_results` schreef zijn eigen vijftien velden over `pneumo.respiratory.summary`: de AHI
werd het aantal events gedeeld door de TST (bij polygrafie door één uur), en `ahi_rem`, de
fenotypes en de noemer van de bibliotheek verdwenen. Het volgende verslag nam dat over.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import event_api  # noqa: E402
from test_pdf_review_fixes_20260907 import _results  # noqa: E402
from test_result_shape import _als_worker  # noqa: E402

JOB = "22222222-2222-4222-8222-222222222222"


def _zet(tmp_path, res):
    with open(tmp_path / f"{JOB}_results.json", "w") as f:
        json.dump(res, f)


def _samenvatting(tmp_path):
    with open(tmp_path / f"{JOB}_results.json") as f:
        data = json.load(f)
    return data["pneumo"]["respiratory"]["summary"], data


@pytest.fixture()
def psg(tmp_path):
    res = _results()
    res["pneumo"]["respiratory"]["summary"]["index_denominator_h"] = 30 / 22.0
    res["sleep_statistics"] = {"success": True, "stats": {"TST": 400.0}}
    _zet(tmp_path, res)
    return res, str(tmp_path)


def test_een_arousal_toevoegen_laat_de_ademhalingssamenvatting_staan(psg):
    res, map_ = psg
    voor = copy.deepcopy(res["pneumo"]["respiratory"]["summary"])
    events = event_api.load_events(JOB, map_)
    events.append({"id": "x", "type": "AR", "t_start": 50.0, "t_end": 55.0, "duration": 5.0,
                   "epoch": 1, "source": "manual"})

    event_api.save_events(JOB, map_, events)

    na, data = _samenvatting(Path(map_))
    for sleutel, waarde in voor.items():
        assert na[sleutel] == waarde, sleutel
    assert data["pneumo"]["respiratory"]["manually_corrected"] is True


def test_een_verwijderd_event_telt_af_met_de_noemer_van_de_bibliotheek(psg):
    res, map_ = psg
    den = res["pneumo"]["respiratory"]["summary"]["index_denominator_h"]
    events = [e for e in event_api.load_events(JOB, map_) if e["type"] != "AR"][2:]

    event_api.save_events(JOB, map_, events)

    na, data = _samenvatting(Path(map_))
    assert na["n_ah_total"] == 28 and na["n_hypopnea"] == 28
    assert na["ahi_total"] == pytest.approx(22.0 - 2 / den, abs=0.06)
    assert na["phenotypes"] == res["pneumo"]["respiratory"]["summary"]["phenotypes"]
    assert data["pneumo"]["respiratory"]["summary_before_manual_edit"]["ahi_total"] == 22.0
    codes = [w["code"] for w in data["analysis_warnings"]]
    assert codes.count("events_manually_edited") == 1


def test_twee_keer_opslaan_telt_niet_dubbel(psg):
    res, map_ = psg
    events = [e for e in event_api.load_events(JOB, map_) if e["type"] != "AR"][2:]
    event_api.save_events(JOB, map_, events)
    event_api.save_events(JOB, map_, events)
    na, data = _samenvatting(Path(map_))
    assert na["n_ah_total"] == 28
    assert [w["code"] for w in data["analysis_warnings"]].count("events_manually_edited") == 1


def test_een_polygrafie_deelt_niet_door_een_uur(tmp_path):
    res = _als_worker()
    res["pneumo"]["respiratory"]["summary"]["index_denominator_h"] = 8.0
    res["pneumo"]["respiratory"]["summary"]["ahi_total"] = 30 / 8.0
    _zet(tmp_path, res)
    events = event_api.load_events(JOB, str(tmp_path))
    events.append({"id": "x", "type": "H", "t_start": 5000.0, "t_end": 5020.0, "duration": 20.0,
                   "epoch": 166, "source": "manual"})

    stats = event_api.save_events(JOB, str(tmp_path), events)

    na, _ = _samenvatting(tmp_path)
    assert na["ahi_total"] == pytest.approx(31 / 8.0, abs=0.06)
    assert stats["ahi_total"] == pytest.approx(31 / 8.0, abs=0.06)


def test_een_hypopneu_subtype_is_geen_obstructieve_apneu():
    assert event_api._map_yasa_type("hypopnea_central") == "H"
    assert event_api._map_yasa_type("hypopnea_obstructive") == "H"
