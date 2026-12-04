# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""La version installée vient du fichier VERSION, plus d'un « 1.0.0 » en dur."""
import re
from pathlib import Path

VERSION = (Path(__file__).resolve().parent.parent.parent / "VERSION").read_text(encoding="utf-8").strip()


def test_le_fichier_version_suit_annee_mois_numero():
    assert re.fullmatch(r"20\d{2}\.(0?[1-9]|1[0-2])\.\d+", VERSION), VERSION


def test_health_annonce_la_version_du_fichier(client):
    assert client.get("/health").json()["version"] == VERSION


def test_les_notes_de_version_parlent_de_la_version_courante():
    notes = (Path(__file__).resolve().parent.parent.parent / "NOTES-DE-VERSION.md").read_text(encoding="utf-8")
    assert f"## {VERSION}" in notes
