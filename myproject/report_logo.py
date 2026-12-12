"""
report_logo.py — het logo dat een gebruiker in de rapporteditor oplaadt.

Tot 0.40.5 schreef de editor het bestand onder `static/logos` met de naam en het type die de
browser opgaf. `/static` wordt zonder login geserveerd, dus iedereen met inzage in één studie
kon een HTML- of SVG-bestand op de eigen origin van de toepassing zetten. De map zit bovendien
in de image en verdween bij elke uitrol.

Nu: alleen PNG of JPEG (op de inhoud gecontroleerd, niet op de naam), hoogstens 1 MB, onder de
vaste naam `{job_id}_logo.png|jpg` in `{uploadmap}/logos`, en geserveerd achter de toegangspoort
van de studie.
"""
from __future__ import annotations

import os
import re

MAX_LOGO_BYTES = 1024 * 1024
_NAAM_RE = re.compile(r"([A-Za-z0-9_-]{8,64})_logo\.(png|jpg)\Z")


def logo_extension(data: bytes) -> str | None:
    """'.png' of '.jpg' volgens de eerste bytes; None voor al het andere."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    return None


def logo_dir(upload_folder: str) -> str:
    return os.path.join(upload_folder, "logos")


def job_id_of_logo(name: str) -> str | None:
    m = _NAAM_RE.match(name or "")
    return m.group(1) if m else None


def save_report_logo(job_id: str, data: bytes, upload_folder: str) -> str:
    """Bewaar het logo en geef de bestandsnaam terug. ValueError als het geen logo is."""
    if not data or len(data) > MAX_LOGO_BYTES:
        raise ValueError("logo leeg of groter dan 1 MB")
    ext = logo_extension(data)
    if ext is None:
        raise ValueError("logo is geen PNG of JPEG")
    naam = f"{job_id}_logo{ext}"
    if job_id_of_logo(naam) != job_id:
        raise ValueError("ongeldig job-id voor een logo")
    os.makedirs(logo_dir(upload_folder), exist_ok=True)
    tmp = os.path.join(logo_dir(upload_folder), naam + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, os.path.join(logo_dir(upload_folder), naam))
    # een eerder logo van het andere type opruimen
    ander = os.path.join(logo_dir(upload_folder),
                         f"{job_id}_logo{'.jpg' if ext == '.png' else '.png'}")
    if os.path.exists(ander):
        os.remove(ander)
    return naam


def find_report_logo(name: str, upload_folder: str | None = None) -> str | None:
    """Het pad van een opgeslagen logo, of None.

    Zoekt in `{uploadmap}/logos` en daarna in de oude plaats `static/logos`, zodat een logo
    van vóór de verhuizing blijft werken zolang het bestand er nog staat.
    """
    if not name or os.path.basename(name) != name or name.startswith("."):
        return None
    if upload_folder is None:
        upload_folder = os.environ.get(
            "YASAFLASKIFIED_UPLOAD_FOLDER",
            os.environ.get("UPLOAD_FOLDER", "/data/slaapkliniek/uploads"))
    for map_ in (logo_dir(upload_folder),
                 os.path.join(os.path.dirname(__file__), "static", "logos")):
        pad = os.path.join(map_, name)
        if os.path.isfile(pad):
            return pad
    return None
