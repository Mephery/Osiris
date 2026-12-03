# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Régler « réseau seul » sur un pack de pilotes depuis l'onglet Drivers.

Le drapeau (cf. test_driver_network_only) ne se posait qu'en base : un autre
modèle dont le pack complet fige sysprep exigeait de passer par le code.
"""
from sqlmodel import Session, select

from models import AuditLog, DriverPack, engine


def _pack():
    with Session(engine) as s:
        p = DriverPack(vendor="hp", model="EliteBook 840 G9", model_key="elitebook840g9",
                       os_code="Windows11", download_url="https://exemple.invalid/p.exe")
        s.add(p); s.commit(); s.refresh(p)
        return p.id


def _lire(pid):
    with Session(engine) as s:
        return s.get(DriverPack, pid).network_only


def test_un_admin_coche_et_decoche(client, admin_headers, clean_db):
    pid = _pack()
    r = client.patch(f"/drivers/{pid}", headers=admin_headers, json={"network_only": True})
    assert r.status_code == 200, r.text
    assert _lire(pid) is True
    liste = client.get("/drivers", headers=admin_headers).json()
    assert [d["network_only"] for d in liste if d["id"] == pid] == [True]
    client.patch(f"/drivers/{pid}", headers=admin_headers, json={"network_only": False})
    assert _lire(pid) is False
    with Session(engine) as s:
        audit = s.exec(select(AuditLog).where(AuditLog.action == "driver_pack_network_only")).all()
    assert len(audit) == 2 and "EliteBook 840 G9" in audit[0].details


def test_sans_changement_pas_d_audit(client, admin_headers, clean_db):
    pid = _pack()
    client.patch(f"/drivers/{pid}", headers=admin_headers, json={"network_only": False})
    with Session(engine) as s:
        assert not s.exec(select(AuditLog).where(AuditLog.action == "driver_pack_network_only")).all()


def test_reserve_aux_admins(client, technician_headers, clean_db):
    pid = _pack()
    r = client.patch(f"/drivers/{pid}", headers=technician_headers, json={"network_only": True})
    assert r.status_code == 403
    assert _lire(pid) is False


def test_pack_inconnu(client, admin_headers, clean_db):
    assert client.patch("/drivers/999999", headers=admin_headers, json={"network_only": True}).status_code == 404


def test_valeur_obligatoire(client, admin_headers, clean_db):
    pid = _pack()
    assert client.patch(f"/drivers/{pid}", headers=admin_headers, json={}).status_code == 422
