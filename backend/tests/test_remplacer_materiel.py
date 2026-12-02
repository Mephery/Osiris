# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Remplacer le matériel d'une fiche (nouvelle MAC) depuis l'écran (02/12).

Fait en base à la main pour PCWS076 (HP → Dell, 27/11) : la MAC est la clé de
toute l'API et du journal, et l'inventaire de l'ancien PC faisait choisir ses
pilotes pour le nouveau.
"""
from datetime import datetime, timezone

from sqlmodel import Session, select

import main
from models import AuditLog, CaptureJob, DeployLogLine, DeploymentEvent, Machine, engine

ANC, NOUV = "3822e2ed5dad", "c03eba80c17f"


def _fiche(**kw):
    champs = dict(mac=ANC, hostname="PCWS076", client="c", os="windows", status="deployed",
                  hw_serial="5CG1", hw_model="HP EliteBook 850 G6", hw_sysid="850G6", hw_ram_gb=16,
                  hw_disk_gb=512, hw_disk_type="SSD NVMe", hw_cpu="i5", ip_constatee="10.0.0.5")
    champs.update(kw)
    with Session(engine) as s:
        s.add(Machine(**champs))
        s.add(DeployLogLine(mac=ANC, run=1, line="[10:00] ligne", timestamp=datetime.now(timezone.utc)))
        s.add(DeploymentEvent(mac=ANC, hostname="PCWS076", status="deployed", os="windows", profile_name=""))
        s.add(AuditLog(user_id=None, user_email="x", action="ancienne_action", target_mac=ANC))
        s.commit()


def _remplacer(client, headers, mac=NOUV, depuis=ANC):
    return client.post(f"/machines/{depuis}/remplacer-materiel", headers=headers, json={"nouvelle_mac": mac})


def test_la_fiche_et_son_historique_suivent_la_nouvelle_mac(client, admin_headers, clean_db):
    _fiche()
    main._deploy_progress[ANC] = 40
    r = _remplacer(client, admin_headers, mac="C0:3E:BA:80:C1:7F")
    assert r.status_code == 200 and r.json() == {"mac": NOUV, "ancienne_mac": ANC}
    with Session(engine) as s:
        m = s.exec(select(Machine)).one()
        assert m.mac == NOUV and m.hostname == "PCWS076"
        # L'inventaire décrivait l'ancien PC : vidé, pour que les pilotes soient
        # choisis d'après le nouveau.
        assert (m.hw_serial, m.hw_model, m.hw_sysid, m.hw_ram_gb, m.hw_cpu) == ("", "", "", 0, "")
        assert m.driver_pack_id is None and m.ip_constatee == ""
        assert s.exec(select(DeployLogLine)).one().mac == NOUV
        assert s.exec(select(DeploymentEvent)).one().mac == NOUV
        audits = s.exec(select(AuditLog)).all()
    # L'audit n'est pas réécrit ; le remplacement cite l'ancienne MAC et l'ancien PC.
    assert [a.target_mac for a in audits if a.action == "ancienne_action"] == [ANC]
    remp = next(a for a in audits if a.action == "replace_hardware")
    assert remp.target_mac == NOUV and ANC in remp.details and "EliteBook 850 G6" in remp.details
    assert ANC not in main._deploy_progress
    assert client.get(f"/machines/{NOUV}/history", headers=admin_headers).status_code == 200


def test_la_capture_suit(client, admin_headers, clean_db):
    _fiche()
    with Session(engine) as s:
        s.add(CaptureJob(mac=ANC, wim_name="ref.wim", status="done", registered_at="x"))
        s.commit()
    assert _remplacer(client, admin_headers).status_code == 200
    with Session(engine) as s:
        assert s.get(CaptureJob, ANC) is None and s.get(CaptureJob, NOUV).wim_name == "ref.wim"


def test_une_mac_deja_prise_est_refusee_en_nommant_la_fiche(client, admin_headers, clean_db):
    _fiche()
    with Session(engine) as s:
        s.add(Machine(mac="aabbccddee01", hostname="AUTRE", client="c", os="windows", deploy_mac=NOUV))
        s.commit()
    r = _remplacer(client, admin_headers)
    assert r.status_code == 409 and "AUTRE" in r.json()["detail"] and "USB" in r.json()["detail"]
    with Session(engine) as s:
        assert s.exec(select(Machine).where(Machine.hostname == "PCWS076")).one().mac == ANC


def test_refus(client, admin_headers, clean_db):
    _fiche(status="deploying")
    assert _remplacer(client, admin_headers).status_code == 409
    assert _remplacer(client, admin_headers, mac=ANC).status_code == 422
    assert _remplacer(client, admin_headers, mac="pas-une-mac").status_code == 400
    assert _remplacer(client, admin_headers, depuis="aabbccddeeff").status_code == 404


def test_pas_pour_une_vm(client, admin_headers, clean_db):
    from models import Hypervisor
    with Session(engine) as s:
        hv = Hypervisor(name="hv", url="https://203.0.113.1:8006")
        s.add(hv); s.commit(); s.refresh(hv)
        hv_id = hv.id
    _fiche(hypervisor_id=hv_id)
    r = _remplacer(client, admin_headers)
    assert r.status_code == 422 and "VM" in r.json()["detail"]


def test_reserve_aux_admins(client, technician_headers, clean_db):
    _fiche()
    assert _remplacer(client, technician_headers).status_code == 403
