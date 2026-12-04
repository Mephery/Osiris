# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Le tableau de bord « en ce moment » (tour UX D1, 04/12) : en cours, terminées
depuis moins de 24 h, en attente — sur tout le parc."""
import json
from datetime import datetime, timedelta, timezone

from sqlmodel import Session

from models import DeployLogLine, Machine, engine


def _machine(s, mac, nom, statut, **champs):
    m = Machine(mac=mac, hostname=nom, client="", os="windows", status=statut, **champs)
    s.add(m)
    return m


def _ligne(s, mac, texte, il_y_a_min=0):
    s.add(DeployLogLine(mac=mac, run=1, line=texte,
                        timestamp=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=il_y_a_min)))


def test_trois_groupes_avec_l_etape_en_cours(client, admin_headers):
    maintenant = datetime.now()
    with Session(engine) as s:
        _machine(s, "020000000001", "WINPE01", "deploying")
        _ligne(s, "020000000001", "[10:00:00] Partitionnement OK", 5)
        _machine(s, "020000000002", "PREMIER01", "deployed", deployed_at=maintenant - timedelta(minutes=20))
        _ligne(s, "020000000002", "[10:01:00] === Etape 5/8 : Logiciels (8) ===", 2)
        _ligne(s, "020000000002", "[10:02:00] winget : Google.Chrome OK", 1)
        _machine(s, "020000000003", "FINI01", "deployed", deployed_at=maintenant - timedelta(hours=5),
                 smoke_status="warnings", smoke_results=json.dumps([{"name": "Teams", "ok": False}]))
        _machine(s, "020000000004", "VIEUX01", "deployed", deployed_at=maintenant - timedelta(days=3), smoke_status="ok")
        _machine(s, "020000000005", "ECHEC01", "failed")
        _ligne(s, "020000000005", "[09:00:00] ERREUR : aucun disque interne détecté", 30)
        _machine(s, "020000000006", "ATTENTE01", "pending")
        s.commit()
    r = client.get("/tableau/en-ce-moment", headers=admin_headers).json()
    en_cours = {m["hostname"]: m for m in r["en_cours"]}
    assert set(en_cours) == {"WINPE01", "PREMIER01"}
    assert en_cours["PREMIER01"]["phase"] == "premier_demarrage"
    assert en_cours["PREMIER01"]["etape"] == "Etape 5/8 : Logiciels (8)"
    assert en_cours["PREMIER01"]["derniere_ligne"] == "winget : Google.Chrome OK"
    assert en_cours["WINPE01"]["phase"] == "winpe" and en_cours["WINPE01"]["etape"] == ""
    terminees = {m["hostname"]: m for m in r["terminees"]}
    assert set(terminees) == {"FINI01", "ECHEC01"}          # VIEUX01 : plus de 24 h
    assert terminees["FINI01"]["tests_en_echec"] == ["Teams"]
    assert terminees["ECHEC01"]["issue"] == "echec"
    assert terminees["ECHEC01"]["cause"] == "ERREUR : aucun disque interne détecté"
    assert [m["hostname"] for m in r["en_attente"]] == ["ATTENTE01"]


def test_reserve_aux_utilisateurs_connectes(client):
    assert client.get("/tableau/en-ce-moment").status_code in (401, 403)
