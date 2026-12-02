"""Eén lezer voor `results["hypnogram_timeline"]`.

Een PSG draagt `{"timeline": [...]}`; een polygrafie droeg van v0.19.3 tot 0.40.1 een
kale lege lijst, en zulke resultaten staan nog op schijf. Wie het veld als dict las,
strandde op een polygrafie ("'list' object has no attribute 'get'") en leverde geen
verslag.
"""
from __future__ import annotations


def timeline_of(results: dict | None) -> list:
    """De epochlijst, of een lege lijst als het veld ontbreekt of een andere vorm heeft."""
    ruw = (results or {}).get("hypnogram_timeline")
    if isinstance(ruw, dict):
        ruw = ruw.get("timeline")
    return list(ruw) if isinstance(ruw, list) else []
