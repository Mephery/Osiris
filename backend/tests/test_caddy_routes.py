# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Chaque route de l'API doit être relayée par le Caddyfile.

Caddy ne transmet à l'API qu'une liste de chemins (`@backend`, `@machines`) ;
le reste reçoit la page du frontend, en 200. Une route oubliée ne fait donc
aucune erreur : l'écran reçoit du HTML au lieu de JSON. C'est arrivé trois fois
(« En ce moment », l'aperçu du partitionnement des VM, les Réglages) sans
qu'aucun test ne le voie : le banc d'interface parle à l'API sans Caddy.
"""
import pathlib
import re
from fnmatch import fnmatchcase

import main

CADDYFILE = pathlib.Path(main.__file__).resolve().parent.parent / "Caddyfile.example"

# Volontairement NON exposées par Caddy.
NON_EXPOSEES = {
    "/", "/redoc",
    "/static",            # montage : ses fichiers passent par /static/*
    # Pièges à scanners (cf. main.py) : jamais servis à travers le frontal.
    "/.env", "/admin-backup", "/admin-credentials", "/config/database",
}


def _motifs() -> set:
    motifs = set()
    for ligne in CADDYFILE.read_text().splitlines():
        m = re.match(r"\s*@(backend|machines)\s+path\s+(.*)", ligne)
        if m:
            motifs.update(m.group(2).split())
    return motifs


def test_toutes_les_routes_sont_relayees():
    motifs = _motifs()
    assert motifs, "aucune liste @backend/@machines lue dans Caddyfile.example"
    oubliees = sorted({
        r.path for r in main.app.routes
        if getattr(r, "path", None) and r.path not in NON_EXPOSEES
        and not any(fnmatchcase(r.path, m) for m in motifs)
    })
    assert not oubliees, (f"routes non relayées par Caddyfile.example : {oubliees} — "
                          "les ajouter aux deux lignes « @backend path »")
