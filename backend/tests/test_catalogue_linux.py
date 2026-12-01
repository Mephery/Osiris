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
        hostname="PCWSTEST01", mac="525400000001", ou="", profile_ctx=ctx,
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
    maj = s.index("_apt_update ||", s.index("# ── Logiciels du catalogue"))
    assert s.index("sources.list.d/osiris-dl.google.com.list") < maj
    assert maj < s.index("_apt_logiciel 'Google Chrome' google-chrome-stable")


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
    assert "_snap_logiciel 'Obsidian' 'obsidian' '--classic'" in s
    assert "_snap_logiciel 'Postman' 'postman' ''" in s
    assert "_apt_logiciel 'Agent GLPI' /tmp/osiris-app-7.deb" in s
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
    assert "getent group 'hc-g-docker'" in s
    # Aucun groupe AD dans le socket lui-même : systemd le résout avant sssd,
    # même en numéro (« Failed to resolve group », PCWS116 au reboot, 01/12).
    assert "SocketGroup=%s" not in s
    # Un socket qui attend sssd forme un cycle avec sockets.target : systemd
    # supprimait alors le socket Docker à chaque démarrage (PCWS116, 30/11).
    assert "After=sssd" not in s and "Wants=sssd" not in s
    assert '_docker_attendu="hc-g-docker"' in s
    assert '_non_conforme "acces a Docker non restreint"' in s


def test_le_socket_docker_passe_au_groupe_ad_sans_resoudre_de_nom(tmp_path):
    """Exécute la ligne qui écrit le drop-in, puis la commande qu'il contient."""
    import grp
    import os
    import shlex
    s = _rendu([], **_JOINT, linux_docker_group="hc-g-docker")
    debut = s.index("printf '[Socket]\\nSocketGroup=root\\nExecStartPost")
    fin = s.index("osiris-groupe.conf\n", debut) + len("osiris-groupe.conf")
    ligne = s[debut:fin].replace("/etc/systemd/system/docker.socket.d/osiris-groupe.conf",
                                 str(tmp_path / "drop-in.conf"))
    gid = os.getgid()
    subprocess.run(["bash", "-c", f"_docker_gid={gid}\n{ligne}"], check=True)
    contenu = (tmp_path / "drop-in.conf").read_text().splitlines()
    assert contenu[:2] == ["[Socket]", "SocketGroup=root"]
    assert contenu[2].startswith("ExecStartPost=/usr/bin/python3 -I -c ")
    # La commande, telle que systemd la découpe, change bien le groupe du socket.
    socket = tmp_path / "docker.sock"
    socket.touch()
    argv = shlex.split(contenu[2].removeprefix("ExecStartPost="))
    argv = [a.replace("/run/docker.sock", str(socket)) for a in argv]
    subprocess.run(argv, check=True)
    assert socket.stat().st_gid == gid
    assert f", -1, {gid})" in contenu[2]   # GID nu : aucune résolution de nom
    assert grp.getgrgid(gid)                 # (sanity : le GID de test existe)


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


# ── Délai par logiciel ────────────────────────────────────────────────────────
# Le 30/11, le snap Spotify a figé PCWS116 : le déploiement attendait sans fin,
# sans rien dire. Les fonctions sont extraites du script RENDU et exécutées avec
# des doublures de snap / apt-get : c'est leur comportement qui est vérifié.

def _fonctions_d_installation() -> str:
    s = _rendu([_app(5, "Spotify", "spotify", linux_source="snap"),
                _app(1, "VLC", "vlc", linux_source="apt")])
    debut = s.index("_DELAI_LOGICIEL=1200")
    fin = s.index("\n}\n", s.index("_snap_logiciel() {")) + 3
    return s[debut:fin]


def _executer(tmp_path, doublures: dict, appel: str) -> str:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for nom, corps in doublures.items():
        f = bin_ / nom
        f.write_text("#!/bin/bash\n" + corps + "\n")
        f.chmod(0o755)
    script = ("_log() { echo \"$*\"; }\n" + _fonctions_d_installation()
              + "\n_DELAI_LOGICIEL=1\n" + appel + "\n")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                       env={"PATH": f"{bin_}:/usr/bin:/bin", "TRACE": str(tmp_path / "trace")})
    return r.stdout


def test_un_snap_fige_est_annule_et_le_deploiement_continue(tmp_path):
    sortie = _executer(tmp_path, {"snap": """
case "$1" in
  list) exit 1 ;;
  install) echo 42 ;;
  watch) sleep 600 ;;
  abort) echo "abort $2" >> "$TRACE" ;;
esac"""}, "_snap_logiciel 'Spotify' 'spotify' ''; echo SUITE")
    assert "ECHEC : Spotify (snap spotify) - rien apres 0 min, annule" in sortie
    assert "SUITE" in sortie
    assert (tmp_path / "trace").read_text() == "abort 42\n", "l'operation de snapd doit etre annulee"


def test_un_snap_installe_est_dit_installe(tmp_path):
    sortie = _executer(tmp_path, {"snap": """
case "$1" in
  list) [ -e "$TRACE" ] ;;
  install) echo 7 ;;
  watch) touch "$TRACE" ;;
esac"""}, "_snap_logiciel 'Spotify' 'spotify' '--classic'")
    assert sortie.strip().splitlines() == ["Logiciel 1/2 : Spotify...", "Installe (snap) : Spotify"]


def test_un_apt_fige_est_abandonne_et_dpkg_remis_en_etat(tmp_path):
    sortie = _executer(tmp_path, {"apt-get": "sleep 600",
                                  "dpkg": 'echo "dpkg $*" >> "$TRACE"'},
                       "_apt_logiciel 'Docker' docker-ce docker-ce-cli; echo SUITE")
    assert "ECHEC : Docker - rien apres 0 min, abandonne" in sortie and "SUITE" in sortie
    assert (tmp_path / "trace").read_text() == "dpkg --configure -a\n"


def test_un_apt_qui_echoue_le_dit_avec_ses_paquets(tmp_path):
    sortie = _executer(tmp_path, {"apt-get": "exit 100"},
                       "_apt_logiciel 'Docker' docker-ce docker-ce-cli")
    assert sortie.strip().splitlines()[-1] == "ECHEC : Docker (docker-ce docker-ce-cli) non installe"
