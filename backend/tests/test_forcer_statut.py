# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Forcer le statut d'une fiche depuis l'écran.

Une fiche que plus aucune machine ne mettra à jour (PC muet resté « en cours »,
PC installé dont la fin n'est jamais arrivée) ne se débloquait qu'en base. Un
opérateur déclare « échec » ou « déployé », avec un motif obligatoire.
"""
import pytest
from sqlmodel import Session, select

from models import AuditLog, DeployLogLine, DeploymentEvent, Machine, Organization, engine

MAC = "aabbccddee54"


@pytest.fixture
def suites(monkeypatch):
    """Les tâches de fond d'une vraie fin, enregistrées au lieu d'être jouées."""
    import main
    appels = []

    async def orienter(mac, vers_winpe):
        appels.append(("boot", mac, vers_winpe))

    async def zabbix(mac):
        appels.append(("zabbix", mac))

    async def webhook(url, machine, statut):
        appels.append(("webhook", url, statut))
    monkeypatch.setattr(main, "_orienter_boot_vm_windows", orienter)
    monkeypatch.setattr(main, "_zabbix_register_machine", zabbix)
    monkeypatch.setattr(main, "_send_webhook", webhook)
    return appels


def _machine(status="deploying", **kw):
    with Session(engine) as s:
        s.add(Machine(mac=MAC, hostname="PC-54", client="c", os="windows", status=status, **kw))
        s.commit()


def _lire():
    with Session(engine) as s:
        m = s.exec(select(Machine).where(Machine.mac == MAC)).one()
        lignes = [l.line for l in s.exec(select(DeployLogLine).where(DeployLogLine.mac == MAC))]
        audit = s.exec(select(AuditLog).where(AuditLog.target_mac == MAC)).all()
        events = [e.status for e in s.exec(select(DeploymentEvent).where(DeploymentEvent.mac == MAC))]
        s.expunge_all()
        return m, lignes, audit, events


def test_echec_debloque_une_fiche_muette(client, technician_headers, clean_db, suites):
    _machine("deploying")
    r = client.post(f"/machines/{MAC}/forcer-statut", headers=technician_headers,
                    json={"statut": "failed", "motif": "PC muet depuis hier, câble débranché"})
    assert r.status_code == 200, r.text
    m, lignes, audit, events = _lire()
    assert m.status == "failed" and m.deployed_at is None
    assert any("Statut force a ECHEC" in l and "câble débranché" in l and "deploying" in l for l in lignes)
    assert [(a.action, '"motif"' in (a.details or "")) for a in audit] == [("force_status", True)]
    assert events == ["failed"]
    assert not [a for a in suites if a[0] in ("zabbix", "boot")]


def test_deploye_a_les_suites_d_une_vraie_fin(client, admin_headers, clean_db, suites):
    with Session(engine) as s:
        org = Organization(name="Org54", slug="org54", webhook_url="https://exemple.invalid/hook")
        s.add(org); s.commit(); s.refresh(org)
        org_id = org.id
    _machine("deploying", organization_id=org_id, deploy_mac="001122334455")
    r = client.post(f"/machines/{MAC}/forcer-statut", headers=admin_headers,
                    json={"statut": "deployed", "motif": "Installé, fin jamais reçue"})
    assert r.status_code == 200, r.text
    m, lignes, _, events = _lire()
    assert m.status == "deployed" and m.deployed_at is not None
    assert m.deploy_mac is None, "l'adaptateur est libéré comme à une vraie fin"
    assert events == ["deployed"]
    assert ("zabbix", MAC) in suites and ("boot", MAC, False) in suites
    assert ("webhook", "https://exemple.invalid/hook", "deployed") in suites
    # Aucun smoke test ne viendra : la fiche ne doit pas revenir « À traiter ».
    assert m.acquitte_raison == "premier démarrage inachevé"
    assert "Installé, fin jamais reçue" in m.acquitte_note


@pytest.mark.parametrize("corps,code", [
    ({"statut": "deploying", "motif": "rouvrir la fenêtre"}, 422),
    ({"statut": "pending", "motif": "réinstaller"}, 422),
    ({"statut": "failed", "motif": "  "}, 422),
    ({"statut": "failed", "motif": "x" * 501}, 422),
    ({"statut": "deploying"}, 422),
])
def test_refus(client, admin_headers, clean_db, suites, corps, code):
    _machine("deploying")
    assert client.post(f"/machines/{MAC}/forcer-statut", headers=admin_headers, json=corps).status_code == code
    assert _lire()[0].status == "deploying"


def test_meme_statut_refuse(client, admin_headers, clean_db, suites):
    _machine("failed")
    r = client.post(f"/machines/{MAC}/forcer-statut", headers=admin_headers,
                    json={"statut": "failed", "motif": "encore une fois"})
    assert r.status_code == 409


def test_sans_connexion_refuse(client, clean_db, suites):
    _machine("deploying")
    r = client.post(f"/machines/{MAC}/forcer-statut", json={"statut": "failed", "motif": "anonyme ici"})
    assert r.status_code == 401
    assert _lire()[0].status == "deploying"


def test_statut_change_par_un_operateur_est_audite(client, admin_headers, clean_db, suites):
    """L'ancienne route, quand un opérateur l'appelle, ne laissait aucune trace."""
    _machine("deploying")
    r = client.post(f"/machines/{MAC}/status?status=failed", headers=admin_headers)
    assert r.status_code == 200
    audit = _lire()[2]
    assert [a.action for a in audit] == ["set_status"]
