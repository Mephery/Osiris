# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Applications à installeur dédié (MSI/EXE) gérées depuis l'écran (02/12).

Avant, ni l'API ni l'écran ne savaient créer ou modifier une application
MSI/EXE (WithSecure, Office) : tout passait par la base, alors que le premier
démarrage disait « vérifier les arguments dans l'onglet Applications ».
"""
import pytest

import main

MSI = b"\xd0\xcf\x11\xe0faux msi"


@pytest.fixture
def depot(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "INSTALLEURS_DIR", tmp_path)
    return tmp_path


def _envoyer(client, headers, nom="agent.msi", contenu=MSI, remplacer=False):
    return client.post(f"/apps/installeurs{'?remplacer=true' if remplacer else ''}",
                       headers=headers, files={"fichier": (nom, contenu)})


def test_envoyer_puis_creer_une_application_msi(client, admin_headers, clean_db, depot):
    r = _envoyer(client, admin_headers)
    assert r.status_code == 201 and r.json()["taille"] == len(MSI)
    assert (depot / "agent.msi").read_bytes() == MSI
    r = client.post("/apps", headers=admin_headers, json={
        "name": "Agent X", "install_type": "msi", "installer_file": "agent.msi",
        "install_args": "/qn LICENCE=%CLE_WITHSECURE%", "detect_name": "Agent X"})
    assert r.status_code == 201, r.text
    app = r.json()
    assert app["install_args"] == "/qn LICENCE=%CLE_WITHSECURE%" and app["licence_org"]
    liste = client.get("/apps/installeurs", headers=admin_headers).json()
    assert liste == [{**liste[0], "nom": "agent.msi", "utilise_par": ["Agent X"]}]


def test_modifier_les_arguments_d_une_application_existante(client, admin_headers, clean_db, depot):
    _envoyer(client, admin_headers)
    app_id = client.post("/apps", headers=admin_headers, json={
        "name": "Agent X", "install_type": "msi", "installer_file": "agent.msi"}).json()["id"]
    r = client.patch(f"/apps/{app_id}", headers=admin_headers, json={"install_args": "/qn /norestart"})
    assert r.status_code == 200 and r.json()["install_args"] == "/qn /norestart"


@pytest.mark.parametrize("corps,motif", [
    ({"install_type": "msi", "installer_file": "absent.msi"}, "absent"),
    ({"install_type": "msi", "installer_file": ""}, "choisissez"),
    ({"install_type": "exe", "installer_file": "agent.msi"}, ".exe"),
    ({"install_type": "msi", "installer_file": "agent.msi", "install_args": "/qn'; Remove-Item C:\\ -Recurse #"}, "apostrophe"),
    ({"install_type": "msi", "installer_file": "agent.msi", "install_args": "/qn\nRestart-Computer"}, "retour"),
    ({"install_type": "msi", "installer_file": "agent.msi", "detect_name": 'X" ; calc ; "'}, "guillemet"),
    ({"install_type": "msi", "installer_file": "../main.py"}, "refusé"),
    ({"install_type": "choco"}, "type inconnu"),
])
def test_une_installation_qui_ne_marcherait_pas_est_refusee(client, admin_headers, clean_db, depot, corps, motif):
    _envoyer(client, admin_headers)
    r = client.post("/apps", headers=admin_headers, json={"name": "Agent X", **corps})
    assert r.status_code == 422 and motif in r.json()["detail"]


def test_une_application_winget_n_est_pas_concernee(client, admin_headers, clean_db, depot):
    r = client.post("/apps", headers=admin_headers, json={"name": "Chrome \"stable\"", "winget_id": "Google.Chrome"})
    assert r.status_code == 201


def test_remplacer_un_installeur_se_demande_et_se_trace(client, admin_headers, clean_db, depot):
    from sqlmodel import Session, select
    from models import AuditLog, engine
    _envoyer(client, admin_headers)
    assert _envoyer(client, admin_headers, contenu=b"v2").status_code == 409
    assert (depot / "agent.msi").read_bytes() == MSI
    r = _envoyer(client, admin_headers, contenu=b"v2", remplacer=True)
    assert r.status_code == 201 and r.json()["remplace"] is True
    assert (depot / "agent.msi").read_bytes() == b"v2"
    with Session(engine) as s:
        actions = [a.action for a in s.exec(select(AuditLog))]
    assert actions.count("upload_installer") == 1 and actions.count("replace_installer") == 1
    assert not [p for p in depot.iterdir() if p.name.endswith(".partiel")]


@pytest.mark.parametrize("nom", ["script.ps1", "..msi", ".cache.msi", "a b.msi", "x.msi.bat"])
def test_noms_de_fichier_refuses(client, admin_headers, clean_db, depot, nom):
    assert _envoyer(client, admin_headers, nom=nom).status_code == 422
    assert list(depot.iterdir()) == []


def test_reserve_aux_admins(client, technician_headers, clean_db, depot):
    assert _envoyer(client, technician_headers).status_code == 403
    assert client.get("/apps/installeurs", headers=technician_headers).status_code == 403
