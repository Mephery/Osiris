# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""TeamViewer : le poste s'inscrit seul dans le compte de SON organisation.

Les postes étaient ajoutés à la main au compte TeamViewer, avec un mot de passe
« nom du PC + suffixe commun ». L'ID d'affectation du client, porté par
l'organisation, les inscrit au déploiement, sans mot de passe. Sous Linux, le
script annonçait « TeamViewer configuré » sans lire la réponse de TeamViewer.

ID d'exemple uniquement.
"""
import re

import pytest
from sqlmodel import Session, select

import licences
import main
from crypto import decrypt, encrypt
from models import Application, AuditLog, Machine, Organization, Profile, engine

ID_TV = "0001CoABChAexempleExempleExemple+/=_-" + "A" * 120
MAC = "aabbccddee77"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


# ── Saisie de l'ID ────────────────────────────────────────────────────────────

def test_id_colle_avec_un_retour_a_la_ligne_est_compacte():
    assert licences.normaliser_affectation_tv(f"  {ID_TV[:50]}\n{ID_TV[50:]} ") == ID_TV


@pytest.mark.parametrize("brut", [
    f"{ID_TV}'; rm -rf /",            # recopié dans bash ET dans PowerShell
    f'"{ID_TV}"',                     # guillemets d'un copier-coller
    "trop-court",
])
def test_id_malforme_refuse(brut):
    with pytest.raises(ValueError):
        licences.normaliser_affectation_tv(brut)


def test_id_chiffre_jamais_renvoye_et_trace(client, admin_token, clean_db):
    with Session(engine) as s:
        org = Organization(name="Client TV", slug="client-tv")
        s.add(org)
        s.commit()
        org_id = org.id
    r = client.patch(f"/organizations/{org_id}", json={"teamviewer_assignment": ID_TV},
                     headers=_h(admin_token))
    assert r.status_code == 200
    assert ID_TV not in r.text
    assert r.json()["has_teamviewer_assignment"] is True
    assert r.json()["teamviewer_assignment_fin"] == ID_TV[-4:]
    with Session(engine) as s:
        stocke = s.get(Organization, org_id).teamviewer_assignment
        assert stocke != ID_TV and decrypt(stocke) == ID_TV
        audit = s.exec(select(AuditLog).where(AuditLog.action == "update_org_teamviewer")).all()
        assert len(audit) == 1 and ID_TV not in (audit[0].details or "")


def test_id_malforme_refuse_par_l_api(client, admin_token, clean_db):
    with Session(engine) as s:
        org = Organization(name="Client TV", slug="client-tv")
        s.add(org)
        s.commit()
        org_id = org.id
    r = client.patch(f"/organizations/{org_id}", json={"teamviewer_assignment": "a'b"},
                     headers=_h(admin_token))
    assert r.status_code == 400


# ── Premier démarrage Linux ──────────────────────────────────────────────────

APP_TV = Application(id=13, name="TeamViewer", apt_package="teamviewer-host", linux_source="deb",
                     linux_repo="https://download.teamviewer.com/download/linux/teamviewer-host_amd64.deb")


def _linux(apps=(), affectation="", **profil) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "join_domain": False,
           "machine_type": "workstation", "app_ids": "", "tv_suffix": "",
           "vm_data_disk_gb": 0, "set_root_password": True, **profil}
    return main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=list(apps), zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True, tv_affectation=affectation)


def test_sans_teamviewer_rien_n_est_fait():
    script = _linux(affectation=ID_TV)   # l'ID de l'org ne suffit pas : c'est le profil qui décide
    assert "teamviewer assignment" not in script and ID_TV not in script
    assert '_add_test "TeamViewer' not in script


def test_case_du_profil_et_id_de_l_org_inscrivent_le_poste_sans_mot_de_passe():
    script = _linux(apps=[APP_TV], affectation=ID_TV, tv_suffix="@commun")
    assert "teamviewer assignment --id=\"$_tv_id\"" in script
    assert "--device-alias='HCKLTEST01'" in script
    # Jamais les deux : le suffixe commun resterait une porte d'entrée.
    assert "teamviewer passwd" not in script and "@commun" not in script
    # Déjà posé par le catalogue : pas de second téléchargement.
    assert script.count("teamviewer-host_amd64.deb") == 1
    assert '_add_test "TeamViewer - inscription"' in script


def test_l_id_n_apparait_que_dans_sa_variable():
    """Jamais dans une ligne envoyée au journal d'OSIRIS, ni dans une commande
    que le piège d'erreur pourrait recopier."""
    lignes = [l for l in _linux(apps=[APP_TV], affectation=ID_TV).splitlines() if ID_TV in l]
    assert len(lignes) == 1 and lignes[0].strip().startswith("_tv_id=")


def test_le_resultat_de_teamviewer_est_lu():
    script = _linux(apps=[APP_TV], affectation=ID_TV)
    assert '|| _tv_rc=$?' in script          # pas d'échec nu sous le piège ERR
    assert 'grep -qi "success"' in script


def test_sans_id_le_mot_de_passe_du_profil_reste_le_secours_et_est_verifie():
    script = _linux(apps=[APP_TV], tv_suffix="@commun")
    assert "teamviewer passwd 'HCKLTEST01@commun'" in script
    assert "teamviewer assignment" not in script
    assert 'grep -qw "ok"' in script
    assert '_add_test "TeamViewer - acces"' in script


def test_ancien_profil_avec_suffixe_seul_installe_encore_teamviewer():
    script = _linux(tv_suffix="@commun")
    assert "teamviewer-host_amd64.deb -o /tmp/osiris-tv.deb" in script


def test_teamviewer_configure_avant_la_liste_des_depots_mis_a_jour():
    """Son paquet déclare son propre dépôt : il doit exister quand la liste des
    dépôts suivis par les mises à jour automatiques est dressée."""
    script = _linux(apps=[APP_TV], affectation=ID_TV)
    assert script.index("teamviewer license accept") < script.index("52osiris-depots-editeurs")


# ── Le script lui-même : il porte des secrets ────────────────────────────────

def test_le_script_n_est_lisible_que_par_root_et_disparait_apres_succes():
    script = _linux(apps=[APP_TV], affectation=ID_TV)
    assert re.search(r'if \[ "\$_osiris_failed" -eq 0 \]; then\n\s+rm -f /usr/local/bin/osiris-firstboot.sh', script)
    # bootstrap-linux.sh.j2 n'y est pas : c'est l'agent GRAVÉ dans les gabarits,
    # le modifier impose un rescellement (copie dans /run, effacée au redémarrage).
    for modele in ("user-data.j2", "cloud-init-user-data.j2", "preseed.cfg.j2"):
        texte = open(f"templates/{modele}").read()
        assert "chmod +x" not in texte or "osiris-firstboot" not in texte.split("chmod +x", 1)[1].split("\n", 1)[0], modele
        assert "'0755'" not in texte, modele


# ── Premier démarrage Windows ────────────────────────────────────────────────

def _monde_windows(avec_id: bool):
    with Session(engine) as s:
        org = Organization(name="Client TV", slug="client-tv",
                           teamviewer_assignment=encrypt(ID_TV) if avec_id else "")
        s.add(org)
        s.commit()
        prof = Profile(name="Windows TV", os="windows", app_ids="")
        s.add(prof)
        s.commit()
        s.add(Machine(mac=MAC, hostname="PC-77", client="c", os="windows", status="pending",
                      password_hash="$6$x", organization_id=org.id, profile_id=prof.id))
        s.commit()


def test_windows_inscrit_le_poste_avec_l_id_de_l_organisation(client, clean_db):
    _monde_windows(avec_id=True)
    script = client.get(f"/firstboot-windows/{MAC}").text
    assert "'assignment', '--id', '" + ID_TV + "'" in script
    assert "WaitForExit(300000)" in script        # jamais de premier démarrage figé
    assert 'Add-SmokeTest "TeamViewer - inscription"' in script
    lignes = [l for l in script.splitlines() if ID_TV in l]
    assert len(lignes) == 1 and "Write-Log" not in lignes[0]


def test_windows_sans_id_garde_le_mot_de_passe_manuel(client, clean_db):
    _monde_windows(avec_id=False)
    script = client.get(f"/firstboot-windows/{MAC}").text
    assert "'assignment'" not in script
    assert "mot de passe a configurer manuellement" in script
