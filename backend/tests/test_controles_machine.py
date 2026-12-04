# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Les contrôles de fin d'installation d'une machine, en détail, pour sa fiche.

La liste ne donne que les noms en échec : la fiche affichait « Alertes
détectées » sans dire lesquelles (tour UX du 04/12, F2).
"""
import json

from sqlmodel import Session

from models import Machine, engine


def _poser(mac: str, statut: str, tests) -> None:
    with Session(engine) as s:
        m = s.query(Machine).filter(Machine.mac == mac).first()
        m.smoke_status = statut
        m.smoke_results = tests if isinstance(tests, str) else json.dumps(tests)
        s.add(m)
        s.commit()


def test_la_fiche_recoit_chaque_controle_avec_son_detail(client, admin_headers, test_machine):
    _poser(test_machine.mac, "warnings", [
        {"name": "Ping passerelle", "ok": True, "detail": ""},
        {"name": "Administrateur local (LAPS)", "ok": False, "detail": "seul admin local = osiris-admin"},
    ])
    r = client.get(f"/machines/{test_machine.mac}/controles", headers=admin_headers)
    assert r.status_code == 200
    assert r.json() == {"statut": "warnings", "tests": [
        {"name": "Ping passerelle", "ok": True, "detail": ""},
        {"name": "Administrateur local (LAPS)", "ok": False, "detail": "seul admin local = osiris-admin"},
    ]}


def test_sans_compte_rendu_ou_illisible_la_liste_est_vide(client, admin_headers, test_machine):
    assert client.get(f"/machines/{test_machine.mac}/controles", headers=admin_headers).json() == {"statut": "", "tests": []}
    _poser(test_machine.mac, "warnings", "pas du json")
    assert client.get(f"/machines/{test_machine.mac}/controles", headers=admin_headers).json()["tests"] == []


def test_reserve_aux_utilisateurs_connectes(client, test_machine):
    assert client.get(f"/machines/{test_machine.mac}/controles").status_code in (401, 403)


def test_machine_inconnue(client, admin_headers):
    assert client.get("/machines/001122334455/controles", headers=admin_headers).status_code == 404


def test_chaque_profil_dit_combien_de_machines_le_suivent(client, admin_headers, test_machine, test_profile):
    # Compté sur toutes les machines par l'API : l'écran, lui, peut n'en avoir
    # chargé qu'un client (tour UX A2).
    profils = {p["id"]: p for p in client.get("/profiles", headers=admin_headers).json()}
    assert profils[test_profile.id]["nb_machines"] == 1
    assert all(p["nb_machines"] == 0 for i, p in profils.items() if i != test_profile.id)
