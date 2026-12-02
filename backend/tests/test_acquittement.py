# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Acquitter un souci « À traiter ».

Un souci réglé à la main restait à traiter pour toujours : OSIRIS ne pouvait
pas voir qu'on s'en était occupé. On acquitte une raison précise ; un
redéploiement l'efface (le souci, s'il revient, est un nouveau souci).
"""
from datetime import datetime, timezone

from sqlmodel import Session, select

from models import AuditLog, Machine, engine

MAC = "aabbccddee53"
RAISON = "tests en échec : App : WithSecure"


def _fiche(client, headers):
    return next(m for m in client.get("/machines", headers=headers).json() if m["mac"] == MAC)


def _machine(**kw):
    with Session(engine) as s:
        s.add(Machine(mac=MAC, hostname="PC-53", client="c", os="windows", status="deployed", **kw))
        s.commit()


def test_acquitter_puis_annuler(client, admin_headers, clean_db):
    _machine()
    assert _fiche(client, admin_headers)["acquittement"] is None
    r = client.post(f"/machines/{MAC}/acquittement", headers=admin_headers,
                    json={"raison": RAISON, "note": "installé à la main"})
    assert r.status_code == 200
    acq = _fiche(client, admin_headers)["acquittement"]
    assert acq["raison"] == RAISON and acq["note"] == "installé à la main"
    assert acq["par"] and datetime.fromisoformat(acq["le"]).tzinfo is not None
    with Session(engine) as s:
        actions = [a.action for a in s.exec(select(AuditLog).where(AuditLog.target_mac == MAC))]
    assert "acknowledge_issue" in actions

    assert client.delete(f"/machines/{MAC}/acquittement", headers=admin_headers).status_code == 200
    assert _fiche(client, admin_headers)["acquittement"] is None


def test_raison_vide_refusee(client, admin_headers, clean_db):
    _machine()
    r = client.post(f"/machines/{MAC}/acquittement", headers=admin_headers, json={"raison": "  "})
    assert r.status_code == 422


def test_un_redeploiement_efface_l_acquittement(client, admin_headers, clean_db, monkeypatch):
    import main

    async def rien(*a):
        pass
    monkeypatch.setattr(main, "_orienter_boot_vm_windows", rien)
    _machine(acquitte_raison=RAISON, acquitte_par="x", acquitte_le=datetime.now(timezone.utc))
    client.post(f"/machines/{MAC}/redeploy-now", headers=admin_headers)
    assert _fiche(client, admin_headers)["acquittement"] is None


def test_sans_jeton_refuse(client, clean_db):
    _machine()
    assert client.post(f"/machines/{MAC}/acquittement", json={"raison": RAISON}).status_code == 401
