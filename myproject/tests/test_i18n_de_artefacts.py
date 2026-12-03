"""De Duitse teksten droegen sporen van een blinde vervanging van "No" door "Nein" (03-12-2026):
"Neinrmal" voor normaal, "Neint included in AHI", "Nein Schlaf staging"."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from i18n import t  # noqa: E402


def test_geen_nein_binnen_een_woord_in_het_bronbestand():
    bron = (Path(__file__).resolve().parent.parent / "i18n.py").read_text(encoding="utf-8")
    assert re.findall(r"Nein[a-z]", bron) == []


def test_normaal_en_niet_beschikbaar_in_het_duits():
    assert t("pdf_normal", "de") == "Normal"
    assert t("sev_normal", "de") == "Normal"
    assert t("not_available", "de") == "Nicht verfügbar"
    assert "Nein" not in t("pdf_no_staging", "de")
    assert "Nicht im AHI" in t("pdf_fri_note", "de")
