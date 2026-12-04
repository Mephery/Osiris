# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Tests de l'assemblage matériel des VM Proxmox (create_vm).

On mocke les appels Proxmox pour capturer le payload `qemu` envoyé et vérifier
que les VM Windows sortent en OVMF/SATA/e1000 (pilotes inbox, aucun virtio) et
que les VM Linux gardent le matériel virtio historique.
"""
import pytest
from sqlmodel import Session, select

import main
from models import engine, Hypervisor, Machine, Organization


def _make_hypervisor() -> int:
    with Session(engine) as session:
        h = Hypervisor(name="pve-test", url="https://pve.test:8006",
                       token_id="root@pam!osiris", token_secret="", tls_verify=False)
        session.add(h)
        session.commit()
        session.refresh(h)
        return h.id


def _iso_bidon(tmp_path, monkeypatch, taille: int = 4096) -> int:
    """Pose une fausse ISO WinPE locale. L'ISO réelle est gitignorée, donc absente en CI."""
    faux = tmp_path / main.WINPE_ISO_NAME
    faux.write_bytes(b"\0" * taille)
    monkeypatch.setattr(main, "WINPE_ISO_PATH", str(faux))
    return taille


def _patch_proxmox(monkeypatch, captured: dict, *, iso_distante: int | None = 4096,
                   type_storage: str = "lvmthin"):
    """
    Simule Proxmox.

    `iso_distante` = taille de l'ISO déjà présente sur le nœud (None = absente),
    ce qui permet de rejouer les trois cas : à jour, périmée, manquante.
    """
    # VM presentes sur le faux hyperviseur, par vmid. Le faux Proxmox doit etre
    # fidele sur CE point : demander la config d'une VM inexistante est une ERREUR
    # (« Configuration file does not exist »), pas une config vide. C'est ce qui
    # permet a OSIRIS de distinguer « ce numero est libre » de « ce numero est pris
    # par la VM de quelqu'un d'autre » — la distinction dont depend le fait de ne
    # jamais purger une VM tierce.
    vms: dict = captured.setdefault("vms", {})

    async def fake_get(h, path):
        if path.endswith("/cluster/nextid"):
            return "150"
        if path.endswith("/config"):
            vmid = int(path.split("/qemu/")[1].split("/")[0])
            if vmid not in vms:
                raise main.HTTPException(status_code=502,
                                         detail="Proxmox 500: Configuration file does not exist")
            return vms[vmid]
        if path.endswith("/storage"):
            return [
                {"storage": "local", "type": "dir", "active": 1,
                 "content": "iso,vztmpl,backup"},
                {"storage": "local-lvm", "type": type_storage, "active": 1,
                 "content": "images,rootdir"},
            ]
        if "/content" in path:
            if iso_distante is None:
                return []
            return [{"volid": f"local:iso/{main.WINPE_ISO_NAME}", "size": iso_distante}]
        return {}

    async def fake_post(h, path, data=None):
        if path.endswith("/qemu"):
            captured["qemu"] = data
            # Proxmox genere un UUID SMBIOS a la creation : c'est lui qu'OSIRIS relit
            # pour ancrer l'identite de la VM dans la fiche.
            vms[int(data["vmid"])] = {
                "name": data.get("name", ""),
                "smbios1": f"uuid=00000000-0000-4000-8000-{int(data['vmid']):012d}",
            }
        if path.endswith("/download-url"):
            captured["download"] = data
        return "UPID:pve:task"

    async def fake_delete(h, path):
        captured["delete"] = path
        return {}

    async def fake_wait(h, node, upid, max_wait=120):
        # La plus longue attente demandée : la création de la VM attend aussi sa
        # tâche, après le téléchargement de l'ISO.
        captured["wait_max"] = max(captured.get("wait_max", 0), max_wait)

    monkeypatch.setattr(main, "_proxmox_get", fake_get)
    monkeypatch.setattr(main, "_proxmox_post", fake_post)
    monkeypatch.setattr(main, "_proxmox_delete", fake_delete)
    monkeypatch.setattr(main, "_proxmox_wait_task", fake_wait)


async def _attente_immediate(h, node, upid, max_wait=120):
    """La tâche Proxmox est finie tout de suite (la création attend sa tâche)."""


def test_create_vm_windows_hardware(client, admin_headers, monkeypatch, tmp_path):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "bridge": "vmbr0",
        "vcpus": 4, "ram_mb": 4096, "disk_gb": 60, "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text

    cfg = captured["qemu"]
    assert cfg["ostype"] == "win11"
    assert cfg["bios"] == "ovmf"
    assert cfg["machine"] == "q35"
    assert "efidisk0" in cfg
    assert cfg["net0"].startswith("e1000=")
    assert cfg["sata0"].startswith("local-lvm:60")
    # Pas de matériel virtio (Windows = pilotes inbox uniquement)
    assert "scsi0" not in cfg and "scsihw" not in cfg
    assert "virtio" not in cfg["net0"]


def test_create_vm_windows_ostype_override(client, admin_headers, monkeypatch, tmp_path):
    """win_ostype permet de cibler Server 2016/2019 (win10)."""
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-2019", "client": "Acme", "os": "windows", "win_ostype": "win10",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert captured["qemu"]["ostype"] == "win10"


def test_windows_demarre_sur_le_cd_winpe_et_pas_en_pxe(client, admin_headers,
                                                       monkeypatch, tmp_path):
    """WinPE est livré en CD-ROM : l'OVMF de Proxmox n'a aucune entrée de boot réseau."""
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text

    cfg = captured["qemu"]
    assert cfg["ide2"] == f"local:iso/{main.WINPE_ISO_NAME},media=cdrom"
    # Le CD d'abord : la VM naît pour être déployée.
    assert cfg["boot"] == "order=ide2;sata0"
    assert "net0" not in cfg["boot"]


def test_windows_exige_un_cpu_avec_popcnt_et_sse42(client, admin_headers,
                                                    monkeypatch, tmp_path):
    """
    Sans `cpu`, Proxmox retombe sur kvm64 — dépourvu de POPCNT/SSE4.2, que Windows
    Server 2025 et Win11 24H2 exigent. Le boot.wim se charge alors entièrement puis
    la VM meurt sans un octet émis : rien ne désigne le CPU dans le symptôme.
    """
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert captured["qemu"]["cpu"] == "x86-64-v2-AES"


def test_iso_winpe_telechargee_quand_absente_du_noeud(client, admin_headers,
                                                      monkeypatch, tmp_path):
    """Aucun stockage d'ISO n'est partagé : chaque nœud doit recevoir la sienne."""
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured, iso_distante=None)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert captured["download"]["filename"] == main.WINPE_ISO_NAME
    assert captured["download"]["url"].endswith(f"/static/{main.WINPE_ISO_NAME}")
    # 660 Mo : les 120 s par défaut du clone ne suffisent pas.
    assert captured["wait_max"] > 120


def test_iso_winpe_perimee_est_remplacee(client, admin_headers, monkeypatch, tmp_path):
    """
    Rien ne régénère l'ISO quand boot.wim change : sans ce contrôle de taille, un
    nœud déploierait indéfiniment un WinPE périmé, en silence.
    """
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch, taille=8192)
    _patch_proxmox(monkeypatch, captured, iso_distante=4096)   # taille différente

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert "delete" in captured, "l'ISO périmée doit être supprimée avant de retélécharger"
    assert "download" in captured


def test_iso_winpe_a_jour_nest_pas_retelechargee(client, admin_headers,
                                                 monkeypatch, tmp_path):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch, taille=4096)
    _patch_proxmox(monkeypatch, captured, iso_distante=4096)   # même taille

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert "download" not in captured and "delete" not in captured


def test_pas_de_qcow2_sur_un_stockage_qui_ne_sait_pas_le_porter(
        client, admin_headers, monkeypatch, tmp_path):
    """
    Lab_CEPH (RBD) n'accepte que du raw : lui passer format=qcow2 fait échouer la
    création. Le format ne se déduit donc pas du nom mais du TYPE de stockage.
    """
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured, type_storage="rbd")

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "disk_gb": 60,
        "data_disk_gb": 10, "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text

    cfg = captured["qemu"]
    assert "format=qcow2" not in cfg["sata0"]
    assert "format=qcow2" not in cfg["sata1"]
    assert "format=qcow2" not in cfg["efidisk0"]


def test_qcow2_conserve_sur_un_stockage_fichier(client, admin_headers,
                                                monkeypatch, tmp_path):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured, type_storage="dir")

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "disk_gb": 60, "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert captured["qemu"]["sata0"].endswith(",format=qcow2")


def test_create_vm_linux_stays_virtio(client, admin_headers, monkeypatch):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "srv-linux", "client": "Acme", "os": "ubuntu",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text

    cfg = captured["qemu"]
    assert cfg["ostype"] == "l26"
    assert cfg["net0"].startswith("virtio=")
    assert cfg["scsihw"] == "virtio-scsi-pci"
    assert "bios" not in cfg and "efidisk0" not in cfg


def test_la_fiche_est_ecrite_avant_le_moindre_appel_proxmox(client, admin_headers, monkeypatch):
    """
    Une VM créée avant sa fiche devient invisible si la requête est interrompue
    entre les deux : ni inventaire, ni audit. La fiche doit donc exister d'abord,
    quitte à laisser une fiche sans VM — visible, elle, et supprimable.
    """
    from sqlmodel import select
    from models import Machine

    hv_id = _make_hypervisor()
    ordre: list = []

    async def fake_get(h, path):
        if path.endswith("/cluster/nextid"):
            return "150"
        if path.endswith("/config"):
            # Numero libre : Proxmox ne connait aucune VM sous cet identifiant.
            raise main.HTTPException(status_code=502, detail="Proxmox 500: no such VM")
        return {}

    async def fake_post(h, path, data=None):
        with Session(engine) as session:
            fiche = session.exec(select(Machine).where(Machine.hostname == "srv-linux")).first()
        ordre.append(("proxmox", fiche is not None))
        return "UPID:pve:task"

    monkeypatch.setattr(main, "_proxmox_get", fake_get)
    monkeypatch.setattr(main, "_proxmox_post", fake_post)
    monkeypatch.setattr(main, "_proxmox_wait_task", _attente_immediate)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "srv-linux", "client": "Acme", "os": "ubuntu",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    assert ordre and all(fiche_presente for _, fiche_presente in ordre), \
        "la fiche doit déjà exister au premier appel Proxmox"


def test_echec_hyperviseur_detruit_la_vm_retire_la_fiche_et_laisse_une_trace(
        client, admin_headers, monkeypatch):
    from sqlmodel import select
    from models import Machine, AuditLog

    hv_id = _make_hypervisor()

    async def fake_get(h, path):
        if path.endswith("/cluster/nextid"):
            return "150"
        if path.endswith("/config"):
            # Numero libre : Proxmox ne connait aucune VM sous cet identifiant.
            raise main.HTTPException(status_code=502, detail="Proxmox 500: no such VM")
        return {}

    async def fake_post(h, path, data=None):
        if path.endswith("/status/start"):
            raise RuntimeError("hyperviseur injoignable")
        return "UPID:pve:task"

    monkeypatch.setattr(main, "_proxmox_get", fake_get)
    monkeypatch.setattr(main, "_proxmox_post", fake_post)
    monkeypatch.setattr(main, "_proxmox_wait_task", _attente_immediate)

    destroyed: list = []

    async def fake_destroy(h, node, vm_id, nom_attendu="", strict=False):
        destroyed.append((vm_id, nom_attendu))

    monkeypatch.setattr(main, "_destroy_vm_quietly", fake_destroy)

    # L'erreur d'origine remonte telle quelle (le client de test ne l'avale pas) :
    # ce qui compte ici est le nettoyage effectué au passage.
    import pytest
    with pytest.raises(RuntimeError, match="hyperviseur injoignable"):
        client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
            "hostname": "srv-rate", "client": "Acme", "os": "ubuntu",
            "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
        })

    assert destroyed == [(150, "srv-rate")], \
        "la VM doit être détruite, mais seulement après vérification de son nom"
    with Session(engine) as session:
        assert session.exec(select(Machine).where(Machine.hostname == "srv-rate")).first() is None, \
            "la fiche d'une VM qui n'existe pas doit être retirée"
        trace = session.exec(select(AuditLog).where(AuditLog.action == "create_vm_failed")).first()
        assert trace is not None, "l'audit doit garder trace de la tentative"
        assert '"vm_id": 150' in trace.details
        assert "hyperviseur injoignable" in trace.details


def test_mac_deja_prise_nempeche_toute_creation_de_vm(client, admin_headers, monkeypatch):
    """Si la fiche ne peut pas être écrite, aucune VM ne doit être créée."""
    from models import Machine

    hv_id = _make_hypervisor()
    captured: dict = {}
    _patch_proxmox(monkeypatch, captured)

    monkeypatch.setattr(main.secrets, "token_bytes", lambda n: b"\xaa" * n)
    with Session(engine) as session:
        session.add(Machine(mac="02" + "aa" * 5, hostname="DEJA-LA", client="X", os="ubuntu"))
        session.commit()

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "srv-linux", "client": "Acme", "os": "ubuntu",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 500
    assert "qemu" not in captured, "aucune VM ne doit avoir été créée"


def test_create_vm_windows_rejects_cloudinit(client, admin_headers, monkeypatch):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "cloudinit",
        "cloud_template_id": 900,
    })
    assert resp.status_code == 400


# ── Lecteur cloud-init deja present sur le template ────────────────────────
# Le 2026-08-05, la creation d'une VM depuis un template regenere echouait sur
# « rbd create 'vm-106-cloudinit' error: (17) File exists », et le clone etait
# detruit dans la foulee. Cause : OSIRIS reclamait un lecteur cloud-init sans
# regarder si le clone en avait deja herite un.

import main


def test_un_template_avec_lecteur_cloudinit_est_reconnu():
    """Cas reel du 05/08 : `size=4M` = image materialisee, donc recopiee au clone."""
    assert main._a_un_lecteur_cloudinit({
        "ide2": "Lab_CEPH:vm-9001-cloudinit,media=cdrom,size=4M",
        "scsi0": "Lab_CEPH:base-9001-disk-0,size=3584M",
    })


def test_un_lecteur_sur_un_autre_emplacement_compte_aussi():
    """L'emplacement depend de la main qui a fabrique le template."""
    assert main._a_un_lecteur_cloudinit({"sata0": "local-lvm:vm-100-cloudinit"})
    assert main._a_un_lecteur_cloudinit({"scsi3": "ceph:vm-100-cloudinit,media=cdrom"})


def test_un_template_sans_lecteur_cloudinit():
    """Le cas nominal : OSIRIS doit alors en ajouter un."""
    assert not main._a_un_lecteur_cloudinit({
        "scsi0": "Lab_CEPH:base-9000-disk-0,size=3584M",
        "net0": "virtio=BC:24:11:A3:D6:5B,bridge=vmbr0.238",
        "boot": "order=scsi0",
    })


def test_une_config_vide_n_a_pas_de_lecteur():
    assert not main._a_un_lecteur_cloudinit({})


def test_les_valeurs_non_textuelles_ne_cassent_pas_le_balayage():
    """La config Proxmox mele chaines et entiers (cores, memory, onboot)."""
    assert not main._a_un_lecteur_cloudinit({"cores": 2, "memory": 2048, "onboot": 1})


# ── Disques supplémentaires (Linux) ──────────────────────────────────────────

def test_chaque_disque_arrive_a_proxmox_et_sur_la_fiche(client, admin_headers, monkeypatch):
    """La même liste pour l'hyperviseur et pour le premier démarrage : le disque
    ajouté au formulaire n'est plus jamais créé sans être formaté."""
    import json
    from sqlmodel import Session, select
    from models import Machine, engine
    hv_id = _make_hypervisor()
    captured: dict = {}
    _patch_proxmox(monkeypatch, captured)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "srv-db", "client": "Acme", "os": "ubuntu",
        "node": "pve", "storage": "ceph", "boot_mode": "pxe",
        "disques": [
            {"taille_gb": 10, "point_montage": "/data"},
            {"taille_gb": 50, "point_montage": "/var/lib/mysql", "lvm": False, "systeme_fichiers": "xfs"},
        ],
    })
    assert resp.status_code == 201, resp.text
    cfg = captured["qemu"]
    assert cfg["scsi1"].startswith("ceph:10") and cfg["scsi1"].endswith(",serial=data")
    assert cfg["scsi2"].startswith("ceph:50") and cfg["scsi2"].endswith(",serial=mysql")
    with Session(engine) as session:
        fiche = session.exec(select(Machine).where(Machine.hostname == "srv-db")).first()
    assert [d["libelle"] for d in json.loads(fiche.disques)] == ["data", "mysql"]


def test_un_disque_invalide_est_refuse_avant_tout_appel(client, admin_headers, monkeypatch):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _patch_proxmox(monkeypatch, captured)
    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "srv-db", "client": "Acme", "os": "ubuntu",
        "node": "pve", "storage": "ceph", "boot_mode": "pxe",
        "disques": [{"taille_gb": 10, "point_montage": "/etc"}],
    })
    assert resp.status_code == 422
    assert "répertoire du système" in resp.json()["detail"]
    assert "qemu" not in captured, "aucune VM ne doit être créée"


def test_les_disques_multiples_sont_refuses_sous_windows(client, admin_headers, monkeypatch, tmp_path):
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)
    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
        "disques": [{"taille_gb": 10, "point_montage": "/data"}],
    })
    assert resp.status_code == 422
    assert "Linux" in resp.json()["detail"]


def test_windows_attend_la_creation_avant_de_demarrer(client, admin_headers,
                                                      monkeypatch, tmp_path):
    """La création est une TÂCHE Proxmox, qui range aussi la VM dans le pool. Le
    jeton n'ayant de droits QUE par le pool, démarrer avant la fin de la tâche
    donnait 403 VM.PowerMgmt et une VM sans fiche (Site-C, 09/10)."""
    hv_id = _make_hypervisor()
    captured: dict = {}
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, captured)
    ordre = []
    post, wait = main._proxmox_post, main._proxmox_wait_task

    async def post_trace(h, path, data=None):
        ordre.append("creation" if path.endswith("/qemu") else
                     "demarrage" if path.endswith("/status/start") else "autre")
        return await post(h, path, data)

    async def wait_trace(h, node, upid, max_wait=120):
        ordre.append("attente")
        return await wait(h, node, upid, max_wait)

    monkeypatch.setattr(main, "_proxmox_post", post_trace)
    monkeypatch.setattr(main, "_proxmox_wait_task", wait_trace)

    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "SRV-WIN", "client": "Acme", "os": "windows",
        "node": "pve", "storage": "local-lvm", "boot_mode": "pxe",
    })
    assert resp.status_code == 201, resp.text
    i = ordre.index("creation")
    assert ordre[i + 1] == "attente" and "demarrage" in ordre[i + 2:], ordre


@pytest.mark.parametrize("corps, attendu", [
    ({}, False),                                     # test sans organisation : pas d'alerte
    ({"organization_id": "org"}, True),              # le cas normal
    ({"supervised": True}, True),                    # demandé explicitement
    ({"organization_id": "org", "supervised": False}, False),
])
def test_supervision_d_une_vm_a_la_creation(client, admin_headers, monkeypatch, tmp_path, corps, attendu):
    hv_id = _make_hypervisor()
    _iso_bidon(tmp_path, monkeypatch)
    _patch_proxmox(monkeypatch, {})
    if "organization_id" in corps:
        with Session(engine) as s:
            org = Organization(name="Acme", slug="acme")
            s.add(org)
            s.commit()
            corps = {**corps, "organization_id": org.id}
    resp = client.post(f"/hypervisors/{hv_id}/create-vm", headers=admin_headers, json={
        "hostname": "VM-SUP", "client": "Acme", "os": "windows", "node": "pve",
        "storage": "local-lvm", "bridge": "vmbr0", "vcpus": 2, "ram_mb": 2048,
        "disk_gb": 40, "boot_mode": "pxe", **corps,
    })
    assert resp.status_code == 201, resp.text
    with Session(engine) as s:
        assert s.exec(select(Machine).where(Machine.hostname == "VM-SUP")).one().supervised is attendu
