"""
job_store.py — lezen en schrijven van de bestanden van een studie.

Tot 0.40.5 schreef elke plek zijn JSON met een losse `open(pad, "w")`. Een worker die halfweg
gestopt werd (tijdslimiet, geheugen, volle schijf) liet dan een half resultaatbestand achter:
de studie was onleesbaar en bij een heranalyse was ook het vorige resultaat weg. En wie las,
wijzigde en terugschreef (event-editor, rapporteditor) kon een herberekening die ertussen
kwam stil overschrijven.

Deze module biedt de twee bouwstenen:

  write_json_atomic(pad, data)   schrijft naar een tijdelijk bestand in dezelfde map en zet het
                                 met os.replace op zijn plaats: een lezer ziet het oude of het
                                 nieuwe bestand, nooit een half.
  job_lock(map, job_id)          een bestandsslot per studie voor lezen-wijzigen-schrijven.

Geen Flask, geen database: de RQ-workers gebruiken dit ook.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile

from signal_io import source_candidates


def write_json_atomic(path: str, data, **dump_kwargs) -> None:
    """Schrijf `data` als JSON naar `path`, atomair."""
    map_ = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=map_)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, **dump_kwargs)
            f.flush()
            os.fsync(f.fileno())
        # mkstemp maakt 0600; de bestaande bestanden zijn leesbaar voor de groep van de app.
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


@contextlib.contextmanager
def job_lock(upload_folder: str, job_id: str):
    """Exclusief slot op één studie, over processen heen (web en workers).

    Voor elke plek die een bestand van de studie leest, wijzigt en terugschrijft. Het slot is
    een eigen bestand `{job_id}_.lock`, zodat os.replace op het resultaat het slot niet breekt.
    """
    pad = os.path.join(upload_folder, f"{job_id}_.lock")
    with open(pad, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def resolve_edf_path(job_id: str, upload_folder: str) -> str | None:
    """Het bronbestand van een studie: de opname zoals de analyse ze gebruikte.

    De config draagt het pad; de naam op schijf heeft niets met het job-id te maken. Zoeken op
    naam (`{job_id}*.edf`) is alleen de terugval voor heel oude studies. `_scored.edf` is onze
    eigen uitvoer en nooit de bron.
    """
    for naam, sleutel in ((f"{job_id}_config.json", None), (f"{job_id}_results.json", "meta")):
        pad = os.path.join(upload_folder, naam)
        if not os.path.exists(pad):
            continue
        try:
            with open(pad) as f:
                data = json.load(f) or {}
        except Exception:  # noqa: BLE001 — onleesbaar bestand: volgende bron proberen
            continue
        if sleutel:
            data = data.get(sleutel) or {}
        edf = data.get("edf_path")
        if edf and os.path.exists(edf):
            return edf
    kandidaten = source_candidates(upload_folder, job_id)
    return kandidaten[0] if kandidaten else None
