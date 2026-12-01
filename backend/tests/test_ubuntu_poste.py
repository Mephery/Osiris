"""Poste Ubuntu physique : démarrage réseau en HTTP et bureau ajouté à l'ISO Server.

Trois choses que ce fichier verrouille :
- l'iPXE sert l'ISO par `url=` (plus de NFS, jamais monté en production) ;
- sans image prête, le PC le dit et s'arrête, au lieu d'un 404 sans rapport ;
- un profil POSTE ajoute le bureau et NetworkManager, un profil SERVEUR ne
  change pas d'un octet.
"""
import asyncio
import os
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import yaml

import main
import worker
from models import OsImage, Profile


def _user_data(machine_type: str, extra: str = "", chiffrer: bool = False) -> dict:
    profile = Profile(name="t", os="ubuntu", machine_type=machine_type, extra_packages=extra)
    contenu = main.jinja_env.get_template("user-data.j2").render(
        machine=SimpleNamespace(hostname="HCKLTEST01", password_hash="$6$x$y"),
        chiffrer=chiffrer, cle_provisoire="Cle-Provisoire_42",
        profile=profile, ssh_pubkey="", packages=[p for p in extra.split(",") if p],
        mac="52:54:00:00:00:01", osiris_url="http://osiris",
        status_url="http://osiris/machines/52:54:00:00:00:01/status",
    )
    return yaml.safe_load(contenu)["autoinstall"]


def test_un_poste_recoit_le_bureau():
    assert "ubuntu-desktop-minimal" in _user_data("workstation")["packages"]


def test_un_poste_garde_les_paquets_du_profil():
    paquets = _user_data("workstation", "htop,curl")["packages"]
    assert paquets[0] == "ubuntu-desktop-minimal"
    assert {"htop", "curl"} <= set(paquets)


def test_un_poste_passe_sous_networkmanager():
    commandes = "\n".join(_user_data("workstation")["late-commands"])
    assert "renderer: NetworkManager" in commandes
    assert "rm -f /target/etc/netplan/*.yaml" in commandes
    assert "disable systemd-networkd.service systemd-networkd-wait-online.service" in commandes


def test_le_reseau_bascule_apres_le_firstboot_et_avant_le_statut_final():
    """Le statut « deployed » reste la DERNIÈRE commande : s'il partait avant la
    bascule réseau, une erreur de bascule passerait pour un succès."""
    commandes = _user_data("workstation")["late-commands"]
    assert "status=deployed" in commandes[-1]


def test_un_serveur_ne_change_pas():
    ud = _user_data("server")
    assert "packages" not in ud
    assert "NetworkManager" not in "\n".join(ud["late-commands"])


def _image(version="26.04.1"):
    return OsImage(name=f"Ubuntu {version}", version=version, os="ubuntu", iso_url="x")


def test_l_ipxe_sert_l_iso_en_http_sans_nfs():
    lignes = main._ubuntu_ipxe_lignes(_image(), "52:54:00:00:00:01")
    base = f"{main.OSIRIS_BASE_URL}/static/ubuntu-26.04.1"
    assert f"url={base}/ubuntu.iso" in lignes
    assert f"kernel {base}/vmlinuz" in lignes
    assert f"initrd {base}/initrd" in lignes
    assert "nfs" not in lignes.lower()


def test_cloud_init_de_l_installateur_ne_relit_pas_l_iso():
    """Sans cloud-config-url=/dev/null, cloud-init prend url= pour SA
    configuration et retélécharge l'ISO entière."""
    assert "cloud-config-url=/dev/null" in main._ubuntu_ipxe_lignes(_image(), "52:54:00:00:00:01")


def test_l_autoinstall_est_cherche_chez_osiris_pour_cette_mac():
    lignes = main._ubuntu_ipxe_lignes(_image(), "52:54:00:00:00:01")
    assert f"ds=nocloud-net;s={main.OSIRIS_BASE_URL}/cloud-init/52:54:00:00:00:01/" in lignes
    assert " autoinstall " in lignes


def test_sans_image_le_pc_le_dit_et_ne_demarre_rien():
    lignes = main._ubuntu_ipxe_lignes(None, "52:54:00:00:00:01")
    assert "aucune image Ubuntu" in lignes
    assert "kernel" not in lignes and "exit 1" in lignes


# ── Préparation de l'image par le worker ─────────────────────────────────────

xorriso = pytest.mark.skipif(not shutil.which("xorriso"), reason="xorriso absent")


def _fausse_iso(dossier, *, avec_noyau=True) -> str:
    racine = os.path.join(dossier, "racine")
    os.makedirs(os.path.join(racine, "casper"))
    if avec_noyau:
        for nom in ("vmlinuz", "initrd"):
            with open(os.path.join(racine, "casper", nom), "wb") as f:
                f.write(nom.encode() * 10)
    iso = os.path.join(dossier, "source.iso")
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-o", iso, racine], check=True,
                   capture_output=True)
    return iso


@xorriso
def test_l_image_garde_l_iso_et_son_noyau(tmp_path):
    iso = _fausse_iso(str(tmp_path))
    static = str(tmp_path / "static" / "ubuntu-26.04")
    asyncio.run(worker._process_ubuntu(iso, static, lambda **k: None, deplacer=False))
    assert sorted(os.listdir(static)) == ["initrd", "ubuntu.iso", "vmlinuz"]
    assert os.path.exists(iso), "un fichier local (file://) n'est jamais déplacé"


@xorriso
def test_une_iso_telechargee_est_deplacee_pas_copiee(tmp_path):
    iso = _fausse_iso(str(tmp_path))
    static = str(tmp_path / "static" / "ubuntu-26.04")
    asyncio.run(worker._process_ubuntu(iso, static, lambda **k: None, deplacer=True))
    assert not os.path.exists(iso)
    assert os.path.exists(os.path.join(static, "ubuntu.iso"))


@xorriso
def test_une_iso_sans_noyau_fait_echouer_l_image(tmp_path):
    """Avant : l'échec d'extraction était ignoré et l'image passait « prête »."""
    iso = _fausse_iso(str(tmp_path), avec_noyau=False)
    static = str(tmp_path / "static" / "ubuntu-26.04")
    with pytest.raises(RuntimeError):
        asyncio.run(worker._process_ubuntu(iso, static, lambda **k: None, deplacer=False))
    assert not os.path.exists(os.path.join(static, "ubuntu.iso"))



def test_vendor_data_repond_vide_au_lieu_d_un_404():
    """cloud-init réessaie sur 404 : plusieurs minutes perdues par déploiement."""
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get("/cloud-init/52:54:00:00:00:01/vendor-data")
    assert r.status_code == 200 and r.text == ""


# ── Rapport de premier démarrage d'un poste (faux échecs vus au banc, 23/11) ─

def _firstboot_poste(**profil) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "join_domain": False,
           "machine_type": "workstation", "app_ids": "", "tv_suffix": "",
           "vm_data_disk_gb": 0, "set_root_password": True, **profil}
    return main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=[], zabbix=None, osiris_url="http://osiris.test")


def test_un_poste_sans_teamviewer_n_est_pas_controle_sur_teamviewer():
    assert '_add_test "TeamViewer"' not in _firstboot_poste()


def test_un_poste_avec_teamviewer_est_controle():
    assert '_add_test "TeamViewer"' in _firstboot_poste(tv_suffix="-x")


def test_une_jonction_impossible_est_dite_au_lieu_d_etre_sautee():
    """Profil neuf : join_domain=True par défaut mais aucun compte de jonction.
    L'étape était sautée en silence et le test disait seulement « absent »."""
    script = _firstboot_poste(join_domain=True, domain="entreprise.local")
    assert "Jonction AD demandee mais NON TENTEE" in script
    assert "domaine ou compte de jonction non renseigne" in script
    assert "realm join" not in script


def test_une_jonction_complete_reste_controlee_par_realm():
    script = _firstboot_poste(join_domain=True, domain="humans.local",
                              domain_join_user="j", domain_join_password="p")
    assert 'grep -q "humans.local"' in script and "NON TENTEE" not in script


# ── Durcissement d'un poste (ClamAV + pare-feu, consigne du 25/11) ───────────

def test_un_poste_n_installe_pas_de_serveur_ssh():
    """Pare-feu fermé en entrée : un serveur SSH y serait injoignable."""
    assert _user_data("workstation")["ssh"] == {"install-server": False}


def test_un_serveur_garde_son_ssh():
    assert _user_data("server")["ssh"]["install-server"] is True


def _firstboot_durci(**profil) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "join_domain": False,
           "machine_type": "workstation", "app_ids": "", "tv_suffix": "",
           "vm_data_disk_gb": 0, "set_root_password": True, **profil}
    return main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=[], zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True)


def test_un_poste_recoit_clamav_en_temps_reel_et_le_scan_du_vendredi():
    s = _firstboot_durci()
    assert "apt-get install -y clamav clamav-daemon clamav-freshclam" in s
    for chemin in ("/home", "/tmp", "/var/tmp"):
        assert f"OnAccessIncludePath {chemin}\n" in s
    assert "OnAccessPrevention yes" in s
    assert "OnCalendar=Fri *-*-* 12:30" in s and "Persistent=true" in s


def test_clamonacc_passe_les_fichiers_a_clamd_avec_fdpass():
    """Sans --fdpass, clamd (utilisateur clamav) ne peut pas lire les dossiers
    personnels : chaque fichier serait refusé, jamais analysé."""
    s = _firstboot_durci()
    assert "ExecStart=\\nExecStart=/usr/sbin/clamonacc -F --fdpass" in s


def test_la_configuration_clamav_survit_a_une_mise_a_jour_du_paquet():
    """Le postinst ne garde qu'UN chemin par option : on réapplique avant chaque démarrage."""
    assert "ExecStartPre=/usr/local/sbin/osiris-clamav-config" in _firstboot_durci()


def test_le_script_ne_contient_pas_le_fichier_de_test_eicar_en_un_morceau():
    """Sinon l'analyse du vendredi prendrait le script de premier démarrage pour une menace."""
    assert "$EICAR-STANDARD" not in _firstboot_durci()


def test_un_poste_bloque_toutes_les_entrees_ping_compris():
    s = _firstboot_durci()
    assert "ufw default deny incoming" in s and "ufw default allow outgoing" in s
    assert "ufw --force enable" in s
    assert "echo-request -j) ACCEPT$/\\1 DROP/" in s


def test_les_regles_icmp_de_ufw_sont_bien_retournees():
    """On applique le sed du modèle aux vraies lignes de ufw (v4 et v6)."""
    import re
    s = _firstboot_durci()
    sed = re.search(r"-e '(s/\^\(-A ufw6\?-before-input -p icmp.*?)' \\", s).group(1)
    regles = ("-A ufw-before-input -p icmp --icmp-type echo-request -j ACCEPT\n"
              "-A ufw6-before-input -p icmpv6 --icmpv6-type echo-request -j ACCEPT\n"
              "-A ufw-before-output -p icmp --icmp-type echo-request -j ACCEPT\n")
    sortie = subprocess.run(["sed", "-E", sed], input=regles, capture_output=True,
                            text=True, check=True).stdout.splitlines()
    assert sortie[0].endswith("-j DROP") and sortie[1].endswith("-j DROP")
    assert sortie[2].endswith("-j ACCEPT"), "le ping SORTANT reste permis"


def test_antivirus_et_pare_feu_sont_prouves_dans_le_rapport():
    s = _firstboot_durci()
    for test in ("Antivirus ClamAV", "Antivirus temps reel",
                 "Analyse antivirus hebdomadaire", "Pare-feu", "Ping entrant bloque"):
        assert f'_add_test "{test}" true' in s
    assert "LC_ALL=C ufw status verbose" in s


def test_un_firstboot_sans_poste_physique_ne_touche_ni_antivirus_ni_pare_feu():
    s = _firstboot_poste()
    assert "clamav" not in s.lower() and "ufw" not in s


def _machine_ubuntu(session, *, hypervisor_id=None):
    from models import Machine
    p = Profile(name="poste", os="ubuntu", machine_type="workstation", join_domain=False)
    session.add(p); session.commit(); session.refresh(p)
    m = Machine(mac="525400000077", hostname="HCKLTEST77", client="test",
                os="ubuntu", profile_id=p.id, hypervisor_id=hypervisor_id)
    session.add(m); session.commit()
    return m.mac


def test_le_pc_physique_recoit_le_durcissement(client, monkeypatch):
    from models import engine
    from sqlmodel import Session
    with Session(engine) as s:
        mac = _machine_ubuntu(s)
    monkeypatch.setattr(main, "_exiger_fenetre_de_deploiement", lambda *a: None)
    assert "ufw --force enable" in client.get(f"/firstboot-ubuntu/{mac}").text


def test_une_vm_ne_recoit_jamais_le_pare_feu_du_poste(client, monkeypatch):
    """Sur une VM, fermer les entrées couperait le SSH, seul accès possible."""
    from models import engine, Hypervisor
    from sqlmodel import Session
    with Session(engine) as s:
        h = Hypervisor(name="h", url="https://h:8006")
        s.add(h); s.commit(); s.refresh(h)
        mac = _machine_ubuntu(s, hypervisor_id=h.id)
    monkeypatch.setattr(main, "_exiger_fenetre_de_deploiement", lambda *a: None)
    assert "ufw" not in client.get(f"/firstboot-ubuntu/{mac}").text


def test_clamd_ne_garde_pas_tmp_pour_ses_fichiers_temporaires():
    """Vu au banc le 25/11 : clamd dans /tmp ⇒ clamonacc refuse de surveiller /tmp."""
    s = _firstboot_durci()
    assert "TemporaryDirectory /var/lib/clamav/tmp" in s
    assert "install -d -o clamav -g clamav -m 700 /var/lib/clamav/tmp" in s


def test_le_temps_reel_est_prouve_dans_chaque_dossier_surveille():
    assert "for _dossier in /home /tmp /var/tmp; do" in _firstboot_durci()



# ── Chiffrement du disque : LUKS lié à la puce TPM (+ PIN) ───────────────────

def test_un_poste_chiffre_s_installe_sur_luks_avec_une_phrase_provisoire():
    ud = _user_data("workstation", chiffrer=True)
    assert ud["storage"]["layout"] == {"name": "lvm", "sizing-policy": "all",
                                       "password": "Cle-Provisoire_42"}
    assert {"cryptsetup", "systemd-cryptsetup", "tpm2-tools"} <= set(ud["packages"])


def test_sans_chiffrement_le_disque_reste_en_direct():
    assert _user_data("workstation")["storage"]["layout"] == {"name": "direct"}


def test_la_phrase_provisoire_va_dans_l_initramfs_avant_le_statut_final():
    commandes = _user_data("workstation", chiffrer=True)["late-commands"]
    cle = next(i for i, c in enumerate(commandes) if "cryptsetup-keys.d" in c)
    assert cle < len(commandes) - 1 and "status=deployed" in commandes[-1]
    assert "set -e" in commandes[cle], "un échec doit faire échouer l'installation"
    assert "dracut -f --regenerate-all" in commandes[cle]
    assert "|| true" not in commandes[cle]


def test_l_installateur_recoit_une_phrase_differente_a_chaque_fois(client, monkeypatch):
    from models import engine, Machine
    from sqlmodel import Session
    with Session(engine) as s:
        p = Profile(name="poste", os="ubuntu", machine_type="workstation", join_domain=False)
        s.add(p); s.commit(); s.refresh(p)
        s.add(Machine(mac="525400000078", hostname="HCKLTEST78", client="test", os="ubuntu",
                      profile_id=p.id, password_hash="$6$x$y")); s.commit()
    monkeypatch.setattr(main, "_exiger_fenetre_de_deploiement", lambda *a: None)
    lire = lambda: yaml.safe_load(client.get("/cloud-init/525400000078/user-data").text)
    a, b = lire()["autoinstall"]["storage"]["layout"], lire()["autoinstall"]["storage"]["layout"]
    assert a["name"] == "lvm" and a["password"] != b["password"]
    assert len(a["password"]) >= 40


@pytest.mark.parametrize("champs, attendu", [
    ({}, True),
    ({"machine_type": "server"}, False),
    ({"enable_bitlocker": False}, False),
    ({"hypervisor": 3}, False),
])
def test_qui_est_chiffre(champs, attendu):
    p = Profile(name="p", os="ubuntu", machine_type=champs.get("machine_type", "workstation"),
                enable_bitlocker=champs.get("enable_bitlocker", True))
    m = SimpleNamespace(hypervisor_id=champs.get("hypervisor"))
    assert main._chiffrer_poste_linux(p, m) is attendu


def _firstboot_chiffre(pin: bool) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "join_domain": False,
           "machine_type": "workstation", "app_ids": "", "tv_suffix": "",
           "vm_data_disk_gb": 0, "set_root_password": True,
           "enable_bitlocker": True, "bitlocker_pin": pin}
    return main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=[], zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True, chiffrer=True)


def test_l_ordre_ne_peut_jamais_laisser_un_disque_sans_cle():
    """Clé de récupération confirmée par OSIRIS, PUIS liaison à la puce, PUIS
    seulement effacement de la phrase provisoire."""
    s = _firstboot_chiffre(pin=True)
    i_recup = s.index("--recovery-key")
    i_osiris = s.index('"$osiris_url/machines/$_osiris_mac/bitlocker-key"')
    i_tpm = s.index("--tpm2-device=auto")
    i_efface = s.index("luksKillSlot")
    assert i_recup < i_osiris < i_tpm < i_efface
    assert "elif ! curl -sf" in s, "sans confirmation d'OSIRIS, on s'arrête"


def test_le_pin_ne_passe_jamais_sur_la_ligne_de_commande():
    s = _firstboot_chiffre(pin=True)
    assert 'NEWPIN="$_luks_pin" systemd-cryptenroll' in s
    assert "--tpm2-with-pin=yes" in s
    assert "shuf -i 100000-999999" in s


def test_sans_pin_la_puce_deverrouille_seule():
    s = _firstboot_chiffre(pin=False)
    assert "--tpm2-with-pin=no" in s and "shuf -i" not in s


def test_le_chiffrement_est_prouve_dans_le_rapport():
    s = _firstboot_chiffre(pin=True)
    assert '_add_test "Chiffrement du disque" true' in s
    assert "for _initrd in /boot/initrd.img-*" in s
    assert "libcryptsetup-token-systemd-tpm2" in s


def test_sans_chiffrement_rien_ne_touche_au_disque():
    assert "cryptenroll" not in _firstboot_durci()


def test_crypttab_gagne_tpm2_device_une_seule_fois():
    import re
    s = _firstboot_chiffre(pin=True)
    sed = re.search(r'sed -i -E "(.*?)" /etc/crypttab', s).group(1).replace("${_luks_nom}", "dm_crypt-0").replace("\\$", "$")
    ligne = "dm_crypt-0 UUID=abcd none luks,discard\nautre UUID=ef none luks\n"
    une = subprocess.run(["sed", "-E", sed], input=ligne, capture_output=True, text=True, check=True).stdout
    assert une.splitlines() == ["dm_crypt-0 UUID=abcd none luks,discard,tpm2-device=auto",
                                "autre UUID=ef none luks"]
    deux = subprocess.run(["sed", "-E", sed], input=une, capture_output=True, text=True, check=True).stdout
    assert deux == une, "relancé, le script n'ajoute pas l'option deux fois"


def test_dracut_travaille_hors_des_dossiers_surveilles_par_l_antivirus():
    """Vu au banc le 26/11 : dracut dans /var/tmp, scanné fichier par fichier,
    15 min au lieu d'une. Chaque mise à jour du noyau relance dracut."""
    s = _firstboot_durci()
    assert 'tmpdir="/var/lib/osiris/dracut-tmp"' in s
    assert s.index("90-osiris-tmpdir.conf") < s.index("systemctl enable --now clamav-clamonacc")


# ── Administrateur local du poste (modèle LAPS) et sudo ─────────────────────

def test_un_poste_n_a_jamais_de_sudo_sans_mot_de_passe():
    """C'était la faiblesse des postes Ubuntu existants, et OSIRIS la reproduisait."""
    s = _firstboot_durci()
    assert "NOPASSWD" not in s.split("# 6. Administrateur local")[0]
    assert "rm -f /etc/sudoers.d/osiris-default-user" in s


def test_un_serveur_garde_son_sudo_par_cle():
    s = _firstboot_poste(machine_type="server")
    assert "NOPASSWD:ALL" in s and "10-osiris-admin-local" not in s


def test_l_administrateur_recoit_30_caracteres_apres_confirmation_d_osiris():
    s = _firstboot_durci()
    assert "LC_ALL=C tr -dc 'A-HJ-NP-Za-km-np-z2-9' < /dev/urandom | head -c 30" in s
    i_osiris = s.index('"$osiris_url/machines/$_osiris_mac/laps-password"')
    i_pose = s.index('printf \'%s:%s\\n\' "$_adm" "$_adm_pw" | chpasswd')
    assert i_osiris < i_pose


def test_le_sudo_de_l_administrateur_est_une_derogation_ecrite_et_validee():
    s = _firstboot_durci()
    assert 'gpasswd -d "$_adm" sudo' in s
    assert "%s ALL=(ALL:ALL) ALL" in s
    assert "visudo -cf /etc/sudoers.d/.10-osiris-admin-local" in s


def test_root_reste_verrouille_sur_un_poste():
    """Même si le profil coche le mot de passe root de secours."""
    assert '"root:$_root_pw"' not in _firstboot_durci(set_root_password=True)


def test_ni_connexion_automatique_ni_liste_des_comptes():
    s = _firstboot_durci()
    assert "AutomaticLoginEnable=false" in s and "disable-user-list=true" in s


def test_le_rapport_prouve_le_mot_de_passe_et_l_absence_de_sudo_sans_mot_de_passe():
    s = _firstboot_durci()
    assert '_add_test "Administrateur local et sudo" true' in s
    assert "crypt($ENV{P}, $ENV{H})" in s
    assert "NOPASSWD' /etc/sudoers /etc/sudoers.d" in s


def test_pas_de_rotation_si_le_profil_n_en_demande_pas():
    assert "osiris-rotation-admin" not in _firstboot_durci(laps_rotation_days=0)


def test_rotation_quotidienne_demandee_a_osiris_et_conservee_avant_d_etre_appliquee():
    s = _firstboot_durci(laps_rotation_days=30)
    assert "OnUnitActiveSec=1d" in s and "laps-due" in s
    script = s.split("cat >> /usr/local/sbin/osiris-rotation-admin <<'OSIRIS_ROT'")[1].split("OSIRIS_ROT")[0]
    assert script.index("/laps-password") < script.index("| chpasswd")


def test_le_script_de_rotation_rendu_est_du_bash_valide(tmp_path):
    s = _firstboot_durci(laps_rotation_days=30)
    script = s.split("cat >> /usr/local/sbin/osiris-rotation-admin <<'OSIRIS_ROT'")[1].split("\nOSIRIS_ROT")[0]
    f = tmp_path / "rot.sh"; f.write_text("#!/bin/bash\n" + script)
    assert subprocess.run(["bash", "-n", str(f)]).returncode == 0


# ── Sudo par groupe AD (27/11 : « sudo est un droit temporaire affecté ») ────

_JOINT = dict(join_domain=True, domain="humans.local",
              domain_join_user="j", domain_join_password="p")


def _bloc_jonction(script: str) -> str:
    return script.split("Jonction AD reussie")[1].split("systemctl restart sssd")[0]


def test_sur_un_poste_les_domain_admins_n_ont_pas_sudo():
    bloc = _bloc_jonction(_firstboot_durci(**_JOINT, linux_sudo_group="hc-g-sudo"))
    assert "domain\\ admins" not in bloc and "NOPASSWD" not in bloc
    assert "rm -f /etc/sudoers.d/domain-admins" in bloc


def test_seul_le_groupe_declare_recoit_sudo_avec_mot_de_passe_valide_par_visudo():
    bloc = _bloc_jonction(_firstboot_durci(**_JOINT, linux_sudo_group="hc-g-sudo"))
    assert "printf '%%%s ALL=(ALL:ALL) ALL\\n' 'hc-g-sudo'" in bloc
    assert bloc.index("visudo -cf") < bloc.index("mv /etc/sudoers.d/.20-osiris-groupe-sudo")


def test_sans_groupe_declare_personne_du_domaine_n_a_sudo():
    bloc = _bloc_jonction(_firstboot_durci(**_JOINT))
    assert "rm -f /etc/sudoers.d/20-osiris-groupe-sudo" in bloc
    assert "ALL=(ALL" not in bloc


def test_le_rapport_verifie_la_regle_du_groupe():
    s = _firstboot_durci(**_JOINT, linux_sudo_group="hc-g-sudo")
    assert "'%hc-g-sudo ALL=(ALL:ALL) ALL'" in s
    assert "regle sudo du groupe AD hc-g-sudo absente" in s


def test_un_serveur_joint_garde_les_domain_admins():
    """Hors poste, rien ne change : on n'a pas statué sur les serveurs."""
    bloc = _bloc_jonction(_firstboot_poste(**_JOINT, linux_sudo_group="hc-g-sudo"))
    assert "%domain\\ admins ALL=(ALL) NOPASSWD:ALL" in bloc


def test_le_rendu_du_poste_joint_est_du_bash_valide(tmp_path):
    f = tmp_path / "fb.sh"
    f.write_text(_firstboot_durci(**_JOINT, linux_sudo_group="hc-g-sudo", laps_rotation_days=30))
    assert subprocess.run(["bash", "-n", str(f)]).returncode == 0


@pytest.mark.parametrize("nom,ok", [
    ("HC-G-SUDO", "hc-g-sudo"), ("", ""), ("a b", None), ("x;rm", None),
    ("%admins", None), ("g\nALL ALL=(ALL) NOPASSWD:ALL", None),
])
def test_le_nom_du_groupe_ne_peut_rien_injecter_dans_sudoers(nom, ok):
    if ok is None:
        with pytest.raises(main.HTTPException):
            main._groupe_sudo_valide(nom)
    else:
        assert main._groupe_sudo_valide(nom) == ok


def test_le_groupe_sudo_du_domaine_arrive_dans_le_script(client):
    from sqlmodel import Session
    from models import DomainConfig
    with Session(main.engine) as s:
        dc = DomainConfig(organization_id=1, name="d", domain="humans.local",
                          linux_sudo_group="hc-g-sudo")
        s.add(dc); s.commit(); s.refresh(dc)
        p = Profile(name="poste", os="ubuntu", machine_type="workstation",
                    join_domain=True, domain_config_id=dc.id)
        s.add(p); s.commit(); s.refresh(p)
        assert main._profile_for_template(p, s)["linux_sudo_group"] == "hc-g-sudo"


# ── Jonction AD sur un vrai PC (27/11) : trois murs trouvés sur le terrain ───

def test_le_domaine_local_est_route_vers_le_dns_et_pas_le_mdns():
    """« No such realm found » : systemd-resolved garde les .local pour le mDNS."""
    s = _firstboot_durci(**_JOINT)
    assert "_dom_routage='~humans.local'" in s
    assert "dispatcher.d/50-osiris-domaine-ad" in s
    assert s.index("_dom_routage=") < s.index("realm join")


def test_la_jonction_passe_en_ldaps_et_la_verification_tls_est_retablie():
    s = _firstboot_durci(**_JOINT)
    assert "realm join --verbose --use-ldaps" in s
    avant, apres = s.index("echo 'TLS_REQCERT never'"), s.index('mv -f "$_ldap_conf.osiris-avant-jonction"')
    assert avant < s.index("realm join") < apres
    # Restauration AVANT le test de réussite : elle a lieu même si la jonction échoue.
    assert apres < s.index('if realm list 2>/dev/null | grep -q "humans.local"; then\n    _log "Jonction AD reussie"')


def test_sssd_passe_en_gssapi_et_le_rapport_exige_qu_il_soit_en_ligne():
    s = _firstboot_durci(**_JOINT)
    assert "ldap_sasl_mech = GSSAPI" in s
    assert "pam-auth-update --enable mkhomedir" in s
    assert "sssd hors ligne" in s


def test_l_echec_de_jonction_remonte_la_reponse_de_realm():
    s = _firstboot_durci(**_JOINT)
    assert '_log "  realm : $_l"' in s and "realm n'y ecrit jamais le mot de passe" in s


def test_la_commande_de_jonction_avec_ou_reste_une_seule_commande(tmp_path):
    s = _firstboot_durci(**_JOINT)
    s2 = main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="OU=Linux,DC=humans,DC=local",
        profile_ctx={"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
                     "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0,
                     "set_root_password": True, **_JOINT},
        linux_apps=[], zabbix=None, osiris_url="http://osiris.test", poste_physique=True)
    for script in (s, s2):
        ligne = script[script.index("_jonction_sortie=$("):script.index("|| true", script.index("_jonction_sortie=$("))]
        assert "\\ " not in ligne.replace("\\\n", "")   # aucune barre suivie d'espace
    assert "--computer-ou='OU=Linux,DC=humans,DC=local' humans.local" in s2


def test_le_poste_demarre_en_graphique_avec_la_case_du_pin():
    """PIN demandé en mode texte au milieu des messages (vrai PC, 27/11)."""
    s = main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="",
        profile_ctx={"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
                     "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0, "join_domain": False,
                     "set_root_password": True, "enable_bitlocker": True, "bitlocker_pin": True},
        linux_apps=[], zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True, chiffrer=True)
    assert 'add_dracutmodules+=" plymouth "' in s and 'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"' in s
    # La configuration précède la reconstruction de l'initramfs du chiffrement.
    assert s.index("50-osiris-plymouth.conf") < s.index("if _dracut_out=$(dracut -f --regenerate-all")
    assert "TimeoutStopSec=5s" in s


def test_un_poste_non_chiffre_reconstruit_quand_meme_son_initramfs():
    s = _firstboot_durci()
    i = s.index("50-osiris-plymouth.conf")
    assert "dracut -f --regenerate-all" in s[i:i + 900]


def test_le_mot_de_passe_de_secours_n_a_aucun_caractere_ambigu():
    """Il se tape à la main en console : 0/O, 1/l/I s'y confondent (30/11, six
    essais ratés). L'alphabet est exécuté tel que le script l'écrit."""
    import subprocess
    s = _firstboot_durci()
    cmd = re.search(r"_adm_pw=\$\((LC_ALL=C tr -dc '[^']+' < /dev/urandom \| head -c 30)\)", s).group(1)
    tirage = subprocess.run(["bash", "-c", cmd.replace("head -c 30", "head -c 20000")],
                            capture_output=True, text=True, check=True).stdout
    assert len(tirage) == 20000
    assert not set(tirage) & set("0O1lI")
    assert len(set(tirage)) == 56, "lettres et chiffres restants : tous utilisés"


def test_jonction_et_compte_de_secours_avant_les_logiciels():
    """Un logiciel bloqué (snap Spotify, 30/11) laissait le poste hors domaine et
    son compte de secours avec un mot de passe que personne ne connaissait."""
    ctx = {"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
           "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0, "set_root_password": True,
           "join_domain": True, "domain": "humans.local", "domain_join_user": "j",
           "domain_join_password": "p"}
    firefox = SimpleNamespace(id=1, name="Firefox", apt_package="firefox", linux_source="apt",
                              linux_repo="", linux_repo_key="", linux_post_install="",
                              linux_user_script="", snap_classic=False)
    s = main._firstboot_linux_content(
        hostname="HCKLTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=[firefox], zabbix=None, osiris_url="http://osiris.test", poste_physique=True)
    i_catalogue = s.index("# ── Logiciels du catalogue")
    assert s.index("realm join") < i_catalogue
    assert s.index('"$osiris_url/machines/$_osiris_mac/laps-password"') < i_catalogue
    # La jonction a besoin d'index apt à jour : plus le catalogue pour les faire.
    assert s.index("_apt_update ||") < s.index("apt-get install -y realmd")
    # Docker reste après : il lui faut le paquet (catalogue) ET le groupe AD.
    assert i_catalogue < s.index("# ── Docker")


def test_un_poste_recoit_les_traductions_de_sa_langue():
    """fr_FR.UTF-8 était réglé mais le bureau restait en anglais : l'ISO Server
    n'apporte aucun paquet de langue (HCKL116, 01/12)."""
    profile = Profile(name="t", os="ubuntu", machine_type="workstation", locale="fr_FR.UTF-8")
    contenu = main.jinja_env.get_template("user-data.j2").render(
        machine=SimpleNamespace(hostname="HCKLTEST01", password_hash="$6$x$y"),
        chiffrer=False, cle_provisoire="", profile=profile, ssh_pubkey="", packages=[],
        mac="525400000001", osiris_url="http://osiris", status_url="http://osiris/s")
    paquets = yaml.safe_load(contenu)["autoinstall"]["packages"]
    assert {"language-pack-fr", "language-pack-gnome-fr"} <= set(paquets)


def test_ni_un_serveur_ni_un_poste_anglais_n_en_recoivent():
    for machine_type, locale in (("server", "fr_FR.UTF-8"), ("workstation", "en_US.UTF-8")):
        profile = Profile(name="t", os="ubuntu", machine_type=machine_type, locale=locale)
        contenu = main.jinja_env.get_template("user-data.j2").render(
            machine=SimpleNamespace(hostname="H", password_hash="$6$x$y"),
            chiffrer=False, cle_provisoire="", profile=profile, ssh_pubkey="", packages=[],
            mac="525400000001", osiris_url="http://osiris", status_url="http://osiris/s")
        assert "language-pack" not in contenu
