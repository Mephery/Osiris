"""Catalogue : logiciels Linux venant d'autres sources que les dépôts Ubuntu.

Liste des postes du 27/11 (ISO 27001) : navigateurs, éditeurs et Docker viennent
de dépôts d'éditeurs ou de snaps. Ce fichier verrouille :
- la validation (rien d'autre qu'un nom ou une URL n'entre dans le script root) ;
- le rendu de chaque source dans le premier démarrage, et son contrôle ;
- les pièges d'apt vus en préparant la liste (deux trousseaux pour une adresse).
"""
import subprocess

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

import main
from models import Application, engine

_DEPOT_CHROME = dict(
    linux_source="depot",
    linux_repo="deb [arch=amd64 signed-by={cle}] https://dl.google.com/linux/chrome/deb/ stable main",
    linux_repo_key="https://dl.google.com/linux/linux_signing_key.pub")


def _app(id_, nom, paquet, **champs) -> Application:
    return Application(id=id_, name=nom, apt_package=paquet, **champs)


def _rendu(apps, **profil) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
           "join_domain": False, "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0,
           "set_root_password": True, **profil}
    return main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=apps, zabbix=None, osiris_url="http://osiris.test", poste_physique=True)


# ── Validation ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("champs", [
    dict(linux_source="depot", linux_repo="deb [signed-by={cle}] https://x/ s m'; rm -rf /", linux_repo_key="https://k"),
    dict(linux_source="depot", linux_repo="deb [signed-by=/etc/x.gpg] https://x/ s m", linux_repo_key="https://k"),
    dict(linux_source="depot", linux_repo="deb [signed-by={cle}] https://x/ s m", linux_repo_key="http://k"),
    dict(linux_source="depot", linux_repo="ppa:x/y; reboot"),
    dict(linux_source="deb", linux_repo="https://x/paquet.tar.gz"),
    dict(linux_source="snap", apt_package="a b"),
    dict(linux_source="utilisateur", linux_user_script=""),
    dict(linux_source="ftp"),
    dict(apt_package="paquet;reboot"),
])
def test_une_source_invalide_est_refusee(champs):
    a = Application(name="x", apt_package=champs.pop("apt_package", "x"), **champs)
    with pytest.raises(HTTPException) as e:
        main._valider_source_linux(a)
    assert e.value.status_code == 422


def test_tout_le_catalogue_livre_est_valide():
    for a in main._SEED_APPS_LINUX:
        main._valider_source_linux(Application(**a))
    for nom, (_, cible) in main._COMPLETER_LINUX.items():
        main._valider_source_linux(Application(name=nom, **cible))


def test_aucune_adresse_interne_dans_le_catalogue_livre():
    """Dépôt public : l'adresse du GLPI d'un client se saisit dans l'interface."""
    glpi = next(a for a in main._SEED_APPS_LINUX if a["apt_package"] == "glpi-agent")
    assert "glpi.example.com" in glpi["linux_post_install"]


def test_le_patch_valide_l_objet_complet(client, admin_token):
    r = client.post("/apps", json={"name": "Brave", "apt_package": "brave-browser"},
                    headers={"Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 201
    # Passer en « dépôt » sans donner le dépôt : refusé, pas accepté puis raté sur chaque poste.
    r2 = client.patch(f"/apps/{r.json()['id']}", json={"linux_source": "depot"},
                      headers={"Authorization": f"Bearer {admin_token}"})
    assert r2.status_code == 422


# ── Rendu dans le premier démarrage ───────────────────────────────────────────

def test_un_depot_d_editeur_est_pose_avant_la_mise_a_jour_des_index():
    s = _rendu([_app(1, "Google Chrome", "google-chrome-stable", **_DEPOT_CHROME)])
    assert "/etc/apt/keyrings/osiris-dl.google.com.gpg" in s
    assert "signed-by=/etc/apt/keyrings/osiris-dl.google.com.gpg" in s
    assert s.index("sources.list.d/osiris-dl.google.com.list") < s.index("_apt_update ||")
    assert s.index("_apt_update ||") < s.index("apt-get install -y google-chrome-stable")


def test_deux_applications_du_meme_depot_partagent_cle_et_fichier():
    """Deux trousseaux pour une même adresse font échouer TOUT apt."""
    s = _rendu([_app(1, "Google Chrome", "google-chrome-stable", **_DEPOT_CHROME),
                _app(2, "Google Chrome Canary", "google-chrome-canary", **_DEPOT_CHROME)])
    assert "osiris-app-" not in s
    assert s.count("/etc/apt/keyrings/osiris-dl.google.com.gpg\n") == 2   # même chemin, deux fois
    assert 'if [ -s "$_cle" ]; then\n    :' in s                       # la 2e ne recharge pas la clé


def test_le_depot_declare_par_le_paquet_de_l_editeur_remplace_le_notre():
    s = _rendu([_app(1, "Google Chrome", "google-chrome-stable", **_DEPOT_CHROME)])
    assert "declare par le paquet de l'editeur, le notre est retire" in s


def test_le_nom_de_version_d_ubuntu_est_lu_sur_le_poste():
    s = _rendu([_app(3, "Docker", "docker-ce", linux_source="depot",
                     linux_repo="deb [arch=amd64 signed-by={cle}] https://download.docker.com/linux/ubuntu {codename} stable",
                     linux_repo_key="https://download.docker.com/linux/ubuntu/gpg")])
    assert 'sed "s/{codename}/$(. /etc/os-release; echo "$VERSION_CODENAME")/g"' in s


def test_ppa_snap_deb_et_premiere_connexion():
    s = _rendu([
        _app(4, "Ansible", "ansible", linux_source="depot", linux_repo="ppa:ansible/ansible"),
        _app(5, "Obsidian", "obsidian", linux_source="snap", snap_classic=True),
        _app(6, "Postman", "postman", linux_source="snap"),
        _app(7, "Agent GLPI", "glpi-agent", linux_source="deb",
             linux_repo="https://github.com/x/glpi-agent_1_all.deb", linux_post_install="echo conf"),
        _app(8, "nvm", "nvm", linux_source="utilisateur", linux_user_script="echo nvm"),
    ])
    assert "add-apt-repository -y -n 'ppa:ansible/ansible'" in s
    assert "snap install obsidian --classic" in s and "snap install postman >" in s
    assert "apt-get install -y /tmp/osiris-app-7.deb" in s
    assert "premiere-connexion.d/app-8.sh" in s and "/etc/xdg/autostart/osiris-premiere-connexion.desktop" in s
    # Contrôle selon la source
    assert 'snap list obsidian' in s and 'dpkg -s glpi-agent' in s and "app-8.sh ]" in s
    f = subprocess.run(["bash", "-n"], input=s, text=True)
    assert f.returncode == 0


def test_les_depots_des_editeurs_sont_mis_a_jour_automatiquement():
    s = _rendu([_app(1, "Google Chrome", "google-chrome-stable", **_DEPOT_CHROME)])
    assert 'APT::Periodic::Unattended-Upgrade "1";' in s
    assert 'echo "    \\"site=$_s\\";"' in s
    assert '_add_test "Mises a jour automatiques"' in s


# ── Docker et ménage ──────────────────────────────────────────────────────────

_JOINT = dict(join_domain=True, domain="humans.local", domain_join_user="j", domain_join_password="p")


def test_docker_appartient_au_groupe_ad_declare():
    s = _rendu([], **_JOINT, linux_docker_group="hc-g-docker")
    assert "SocketGroup=%s" in s and "'hc-g-docker'" in s
    assert "After=sssd.service" in s
    assert '_docker_attendu="hc-g-docker"' in s
    assert '_non_conforme "acces a Docker non restreint"' in s


def test_sans_groupe_docker_declare_seul_root_y_accede():
    s = _rendu([], **_JOINT)
    assert "SocketGroup=root" in s and '_docker_attendu="root"' in s


def test_l_assistant_de_bienvenue_et_les_regles_sudo_par_defaut_sont_retires():
    s = _rendu([])
    assert "apt-get purge -y gnome-initial-setup" in s
    assert "visudo -cf /etc/sudoers.osiris-tmp" in s
    assert s.index("visudo -cf /etc/sudoers.osiris-tmp") < s.index("mv -f /etc/sudoers.osiris-tmp /etc/sudoers")


# ── Catalogue en base ─────────────────────────────────────────────────────────

def test_une_entree_ancienne_est_completee_si_intacte_jamais_si_retouchee(client):
    with Session(engine) as s:
        for a in s.exec(select(Application)).all():
            s.delete(a)
        s.add(Application(name="Google Chrome", winget_id="Google.Chrome", apt_package="google-chrome-stable"))
        s.add(Application(name="Docker", apt_package="docker.io", linux_post_install="echo maison"))
        s.add(Application(name="VS Code", winget_id="Microsoft.VisualStudioCode", apt_package="code-perso"))
        s.commit()
    main._seed_apps()
    with Session(engine) as s:
        par_nom = {a.name: a for a in s.exec(select(Application)).all()}
    assert par_nom["Google Chrome"].linux_source == "depot"
    assert par_nom["Docker"].linux_source == "depot" and par_nom["Docker"].linux_post_install == "echo maison"
    assert par_nom["VS Code"].apt_package == "code-perso" and par_nom["VS Code"].linux_source == "apt"
    assert "Brave" in par_nom and "Agent GLPI" in par_nom
