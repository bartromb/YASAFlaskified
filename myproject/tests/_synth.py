"""Synthetische resultaten (demo-EDF uit generate_demo_edf.py, geen patiëntgegevens) en een
hulpje dat een volledig PDF-verslag maakt en als tekst teruggeeft."""
import copy
import gzip
import json
import os
import subprocess

_MAP = os.path.join(os.path.dirname(__file__), "fixtures")
_CACHE = {}


def load(naam):
    """'psg', 'polygrafie' of 'splitnight' (Engels verslag); telkens een verse kopie."""
    if naam not in _CACHE:
        with gzip.open(os.path.join(_MAP, f"synth_{naam}_results.json.gz"), "rt") as f:
            _CACHE[naam] = json.load(f)
    return copy.deepcopy(_CACHE[naam])


def pdf_text(results, tmp_path, lang="nl", naam="verslag"):
    import generate_pdf_report as g
    pad = os.path.join(str(tmp_path), f"{naam}.pdf")
    oud = g._site_config_paths
    g._site_config_paths = lambda: []
    try:
        g.generate_pdf_report(results, pad, lang=lang)
    finally:
        g._site_config_paths = oud
    tekst = subprocess.run(["pdftotext", "-layout", pad, "-"], capture_output=True,
                           text=True, check=True).stdout
    return " ".join(tekst.split())
