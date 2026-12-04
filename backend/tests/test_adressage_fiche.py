# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Corriger l'adressage DÉCLARÉ d'une VM sur sa fiche.

Il n'entre dans la VM qu'à la création ; ensuite il sert à la fiche, à l'hôte
Zabbix et aux adresses occupées du formulaire. Une VM renumérotée à la main
laissait ces trois usages dans l'erreur, sans moyen de corriger hors de la base.
"""
import pytest
from sqlmodel import Session, select

import main
import zabbix
from models import AuditLog, DeployLogLine, Hypervisor, Machine, engine

MAC = "aabbcc000020"
AUTRE = "aabbcc000021"


def _vm(mac=MAC, hostname="vm-adr", **kw):
    with Session(engine) as s:
        h = s.exec(select(Hypervisor)).first()
        if not h:
            h = Hypervisor(name="site-b", url="https://pve.test:8006")
            s.add(h); s.commit(); s.refresh(h)
        champs = dict(mac=mac, client="Acme", os="debian", hostname=hostname,
                      hypervisor_id=h.id, proxmox_vm_id=123, proxmox_node="pve",
                      ip_cidr="192.0.2.50/24", gateway="192.0.2.1", dns_servers="192.0.2.53",
                      status="deployed")
        champs.update(kw)
        s.add(Machine(**champs)); s.commit()


def _fiche(mac=MAC):
    with Session(engine) as s:
        m = s.exec(select(Machine).where(Machine.mac == mac)).one()
        s.expunge(m)
        return m


@pytest.fixture
def zbx(monkeypatch):
    appels = []

    def maj(hostname, ip):
        appels.append((hostname, ip))
        return "updated"
    monkeypatch.setattr(zabbix, "mettre_a_jour_ip", maj)
    return appels


def test_corriger_l_adresse_d_une_vm_deployee(client, admin_headers, clean_db, zbx):
    _vm(supervised=True)
    r = client.patch(f"/machines/{MAC}", headers=admin_headers,
                     json={"ip_cidr": " 192.0.2.60/24 ", "dns_servers": "192.0.2.53 192.0.2.54"})
    assert r.status_code == 200, r.text
    m = _fiche()
    assert (m.ip_cidr, m.dns_servers, m.gateway) == ("192.0.2.60/24", "192.0.2.53,192.0.2.54", "192.0.2.1")
    assert zbx == [("vm-adr", "192.0.2.60")]
    with Session(engine) as s:
        lignes = [l.line for l in s.exec(select(DeployLogLine).where(DeployLogLine.mac == MAC))]
        audit = s.exec(select(AuditLog).where(AuditLog.target_mac == MAC)).one()
    assert any("Zabbix : adresse de l'hote mise a jour (192.0.2.60)" in l for l in lignes)
    assert "192.0.2.50/24" in audit.details, "l'audit garde l'ancienne adresse"


def test_pas_de_zabbix_si_non_supervisee_ou_ip_inchangee(client, admin_headers, clean_db, zbx):
    _vm(supervised=False)
    client.patch(f"/machines/{MAC}", headers=admin_headers, json={"ip_cidr": "192.0.2.61/24"})
    _vm(mac=AUTRE, hostname="vm-b", proxmox_vm_id=124, ip_cidr="192.0.2.70/24", supervised=True)
    client.patch(f"/machines/{AUTRE}", headers=admin_headers, json={"dns_servers": "192.0.2.54"})
    assert zbx == []


@pytest.mark.parametrize("corps,morceau", [
    ({"ip_cidr": "192.0.2.60"}, "préfixe"),
    ({"ip_cidr": "pas-une-ip/24"}, "valide"),
    ({"gateway": "198.51.100.1"}, "hors du réseau"),
    ({"ip_cidr": "", "gateway": "192.0.2.1"}, "sans adresse"),
])
def test_adressage_invalide_refuse(client, admin_headers, clean_db, zbx, corps, morceau):
    _vm()
    r = client.patch(f"/machines/{MAC}", headers=admin_headers, json=corps)
    assert r.status_code == 400 and morceau in r.json()["detail"]
    assert _fiche().ip_cidr == "192.0.2.50/24"


def test_retour_au_dhcp(client, admin_headers, clean_db, zbx):
    _vm()
    r = client.patch(f"/machines/{MAC}", headers=admin_headers,
                     json={"ip_cidr": "", "gateway": "", "dns_servers": ""})
    assert r.status_code == 200, r.text
    assert _fiche().ip_cidr == ""


def test_adresse_deja_declaree_ailleurs(client, admin_headers, clean_db, zbx):
    _vm()
    _vm(mac=AUTRE, hostname="vm-b", proxmox_vm_id=124, ip_cidr="192.0.2.70/24")
    r = client.patch(f"/machines/{MAC}", headers=admin_headers, json={"ip_cidr": "192.0.2.70/24"})
    assert r.status_code == 409 and "vm-b" in r.json()["detail"]


def test_un_pc_n_a_pas_d_adressage_declare(client, admin_headers, clean_db, zbx):
    with Session(engine) as s:
        s.add(Machine(mac=MAC, client="Acme", os="windows", hostname="PC-1")); s.commit()
    r = client.patch(f"/machines/{MAC}", headers=admin_headers, json={"ip_cidr": "192.0.2.60/24"})
    assert r.status_code == 422


def test_la_fiche_expose_l_adresse_declaree_meme_si_le_direct_differe(client, admin_headers, clean_db, monkeypatch):
    _vm()

    async def lire(h, node, vm_id, mac):
        return ["192.0.2.99"]
    monkeypatch.setattr(main.ProxmoxProvider, "adresses_de_la_carte", staticmethod(lire))
    r = client.get(f"/machines/{MAC}/adresse", headers=admin_headers).json()
    assert (r["ip"], r["source"], r["declaree"]) == ("192.0.2.99", "constatee", "192.0.2.50")


def test_zabbix_ne_touche_que_les_hotes_d_osiris(monkeypatch):
    monkeypatch.setattr(zabbix, "zabbix_configure", lambda: True)
    monkeypatch.setattr(zabbix, "_hote_detaille", lambda n: {"hostid": "7", "actif": True, "groupes": ["Serveurs"]})
    appels = []
    monkeypatch.setattr(zabbix, "_call", lambda m, p: appels.append(m) or [])
    assert zabbix.mettre_a_jour_ip("vm", "192.0.2.60") == "skip:hote-hors-osiris"
    assert appels == []


def test_zabbix_met_a_jour_l_interface_agent(monkeypatch):
    monkeypatch.setattr(zabbix, "zabbix_configure", lambda: True)
    monkeypatch.setattr(zabbix, "_hote_detaille",
                        lambda n: {"hostid": "7", "actif": True, "groupes": [zabbix.ZABBIX_DEPLOYED_GROUP]})
    appels = []

    def call(methode, params):
        appels.append((methode, params))
        return [{"interfaceid": "3", "ip": "192.0.2.50"}] if methode == "hostinterface.get" else {}
    monkeypatch.setattr(zabbix, "_call", call)
    assert zabbix.mettre_a_jour_ip("vm", "192.0.2.60") == "updated"
    assert appels[-1] == ("hostinterface.update", {"interfaceid": "3", "ip": "192.0.2.60", "useip": 1})
