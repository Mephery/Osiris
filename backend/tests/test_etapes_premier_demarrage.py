# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""« On doit toujours savoir ce qu'on attend » (Coline, 01/12).

Pendant le premier démarrage d'un poste, l'écran de connexion apparaissait au
bout d'une minute alors que l'installation durait encore 15 à 20 min, sans rien
qui le dise ; le journal d'OSIRIS, lui, ne disait ni où on en était ni ce qui
restait. Désormais :
- chaque grande étape est numérotée (« Etape 4/10 : Logiciels »), dans le
  journal ET sur l'écran de démarrage du poste, avec le logiciel en cours ;
- l'écran de connexion attend la fin, avec un garde-fou de 40 min.
"""
import re
import subprocess
from types import SimpleNamespace

import yaml

import main
from models import Profile


def _app(i, nom, paquet, source):
    return SimpleNamespace(id=i, name=nom, apt_package=paquet, linux_source=source,
                           linux_repo="", linux_repo_key="", snap_classic=False,
                           linux_post_install="", linux_user_script="echo ok")


_APPS = [_app(1, "VLC", "vlc", "apt"), _app(2, "Spotify", "spotify", "snap"),
         _app(3, "nvm", "nvm", "utilisateur")]


def _poste(apps=_APPS, **profil) -> str:
    ctx = {"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
           "join_domain": True, "domain": "humans.local", "domain_join_user": "j",
           "domain_join_password": "p", "app_ids": "", "tv_suffix": "",
           "vm_data_disk_gb": 0, "set_root_password": True, **profil}
    return main._firstboot_linux_content(
        hostname="PCWSTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=apps, zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True, chiffrer=True)


def _etapes(script: str) -> list[str]:
    return re.findall(r'^_etape "(.*)"$', script, flags=re.MULTILINE)


def test_les_etapes_d_un_poste_sont_numerotees_dans_l_ordre():
    s = _poste()
    assert "__OSIRIS_ETAPES_TOTAL__" not in s
    etapes = _etapes(s)
    assert etapes == [
        "Preparation (nom, reseau, inventaire)",
        "Jonction au domaine humans.local",
        "Comptes et administrateur local",
        "Logiciels (2)",            # nvm s'installe à la connexion : hors compte
        "Securite (mises a jour, antivirus, pare-feu)",
        "Chiffrement du disque",
        "Finalisation",
        "Verifications finales",
    ]
    assert f"_ETAPES_TOTAL={len(etapes)}\n" in s
    assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0


def test_le_total_suit_les_etapes_reellement_rendues():
    """Sans domaine ni logiciel, ces étapes disparaissent et le total avec."""
    s = _poste(apps=[], join_domain=False)
    etapes = _etapes(s)
    assert not any(e.startswith(("Jonction", "Logiciels")) for e in etapes)
    assert f"_ETAPES_TOTAL={len(etapes)}\n" in s


def _executer(tmp_path, script: str, appel: str, plymouth: bool = True) -> tuple[str, str]:
    """Exécute les fonctions d'étape avec un plymouth factice qui note ses messages."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    if plymouth:
        (bin_ / "plymouth").write_text(
            '#!/bin/bash\n[ "$1" = --ping ] && exit 0\necho "$@" >> "$TRACE"\n')
        (bin_ / "plymouth").chmod(0o755)
    debut = script.index("_ETAPE_N=0")
    fin = script.index("\n}\n", script.index("_etape() {")) + 3
    corps = ("_log() { echo \"$*\"; }\n" + script[debut:fin] + "\n" + appel + "\n")
    trace = tmp_path / "trace"
    r = subprocess.run(["bash", "-c", corps], capture_output=True, text=True, timeout=30,
                       env={"PATH": f"{bin_}:/usr/bin:/bin", "TRACE": str(trace)})
    assert r.returncode == 0, r.stderr
    return r.stdout, (trace.read_text() if trace.exists() else "")


def test_une_etape_s_affiche_dans_le_journal_et_sur_l_ecran(tmp_path):
    s = _poste()
    n = len(_etapes(s))
    journal, ecran = _executer(tmp_path, s, '_etape "Preparation"; _etape "Logiciels (2)"')
    assert f"=== Etape 1/{n} : Preparation ===" in journal
    assert f"=== Etape 2/{n} : Logiciels (2) ===" in journal
    assert f"display-message --text=Installation du poste, ne pas eteindre - Etape 2/{n} : Logiciels (2)" in ecran


def test_sans_ecran_de_demarrage_rien_n_echoue(tmp_path):
    """VM ou poste sans plymouth : le journal suffit, aucune erreur."""
    journal, ecran = _executer(tmp_path, _poste(), '_etape "Preparation"', plymouth=False)
    assert "Etape 1/" in journal and ecran == ""


def test_le_logiciel_en_cours_est_dit_avant_son_installation():
    s = _poste()
    fonction = s[s.index("_logiciel_en_cours() {"):s.index("\n}\n", s.index("_logiciel_en_cours() {"))]
    assert '_log "Logiciel $_LOGICIEL_N/2 : $1..."' in fonction
    assert '_ecran "$_ETAPE_LIB - $_LOGICIEL_N/2 $1"' in fonction
    for f in ("_apt_logiciel() {", "_snap_logiciel() {"):
        corps = s[s.index(f):s.index("\n}\n", s.index(f))]
        assert corps.index("_logiciel_en_cours") < corps.index("timeout")


def test_le_bandeau_du_garde_fou_est_retire_a_la_fin():
    s = _poste()
    fin = s[s.index("systemctl disable osiris-firstboot.service"):]
    assert "rm -f /etc/dconf/db/gdm.d/90-osiris-installation" in fin
    assert "dconf update" in fin


# ── L'écran de connexion attend la fin (posé par l'installeur) ───────────────

def _late_commands(machine_type: str) -> list[str]:
    profile = Profile(name="t", os="ubuntu", machine_type=machine_type)
    contenu = main.jinja_env.get_template("user-data.j2").render(
        machine=SimpleNamespace(hostname="PCWSTEST01", password_hash="$6$x$y"),
        chiffrer=False, cle_provisoire="", profile=profile, ssh_pubkey="", packages=[],
        mac="52:54:00:00:00:01", osiris_url="http://osiris",
        status_url="http://osiris/machines/52:54:00:00:00:01/status")
    return yaml.safe_load(contenu)["autoinstall"]["late-commands"]


def test_un_serveur_n_attend_rien():
    assert not any("osiris-attente-installation" in c for c in _late_commands("server"))


def _installer_attente(tmp_path) -> str:
    """Joue la late-command dans un faux /target ; rend le script d'attente posé."""
    cmd = next(c for c in _late_commands("workstation") if "OSIRIS_ATTENTE" in c)
    cible = tmp_path / "target"
    subprocess.run(["bash", "-c", cmd.replace("/target", str(cible))], check=True)
    drop_in = (cible / "etc/systemd/system/gdm.service.d/osiris-attente-installation.conf").read_text()
    assert "ExecStartPre=/usr/local/sbin/osiris-attente-installation" in drop_in
    assert "TimeoutStartSec=45min" in drop_in   # au-delà du garde-fou de 40 min
    script = (cible / "usr/local/sbin/osiris-attente-installation").read_text()
    assert script.startswith("#!/bin/bash\n")
    return script


def _attendre(tmp_path, script: str, etats: list[tuple[str, str]], horloge_pas: int = 5):
    """Lance le script d'attente avec un systemctl qui déroule `etats`
    ((is-enabled, ActiveState) successifs) et une horloge factice."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    etat = tmp_path / "etat"
    etat.mkdir()
    (etat / "n").write_text("0")
    (etat / "t").write_text("1000")
    lignes = "\n".join(f"{a} {b}" for a, b in etats)
    (etat / "suite").write_text(lignes + "\n")
    stubs = {
        # Chaque contrôle commence par is-enabled : c'est lui qui avance d'un
        # état (show lit le même) ; le dernier état reste.
        "systemctl": r'''n=$(cat "$ETAT/n")
[ "$1" = is-enabled ] && { n=$(( n + 1 )); echo "$n" > "$ETAT/n"; }
l=$(sed -n "${n}p" "$ETAT/suite"); [ -n "$l" ] || l=$(tail -1 "$ETAT/suite")
case "$1" in is-enabled) echo "${l% *}" ;; show) echo "${l#* }" ;; esac''',
        "date": f't=$(cat "$ETAT/t"); echo $(( t + {horloge_pas} )) > "$ETAT/t"; echo "$t"',
        "sleep": "exit 0",
        "plymouth": 'echo "$@" >> "$ETAT/ecran"',
        "dconf": 'echo dconf "$@" >> "$ETAT/ecran"',
    }
    for nom, corps in stubs.items():
        (bin_ / nom).write_text("#!/bin/bash\n" + corps + "\n")
        (bin_ / nom).chmod(0o755)
    script = script.replace("/etc/dconf", str(tmp_path / "dconf"))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                       env={"PATH": f"{bin_}:/usr/bin:/bin", "ETAT": str(etat)})
    assert r.returncode == 0, r.stderr   # jamais d'échec : GDM doit finir par démarrer
    bandeau = tmp_path / "dconf/db/gdm.d/90-osiris-installation"
    return int((etat / "n").read_text()), (bandeau.read_text() if bandeau.exists() else None)


def test_installation_terminee_l_ecran_de_connexion_vient_tout_de_suite(tmp_path):
    tours, bandeau = _attendre(tmp_path, _installer_attente(tmp_path), [("disabled", "active")])
    assert tours == 1 and bandeau is None


def test_l_ecran_de_connexion_attend_la_fin_du_premier_demarrage(tmp_path):
    etats = [("enabled", "inactive"), ("enabled", "activating"), ("enabled", "activating"),
             ("disabled", "active")]
    tours, bandeau = _attendre(tmp_path, _installer_attente(tmp_path), etats)
    assert tours == 4 and bandeau is None


def test_un_premier_demarrage_plante_ne_bloque_pas_la_connexion(tmp_path):
    tours, bandeau = _attendre(tmp_path, _installer_attente(tmp_path),
                               [("enabled", "activating"), ("enabled", "failed")])
    assert tours == 2 and bandeau is None


def test_garde_fou_apres_40_min_avec_un_bandeau(tmp_path):
    # Horloge qui avance de 10 min à chaque lecture : la limite tombe vite.
    tours, bandeau = _attendre(tmp_path, _installer_attente(tmp_path),
                               [("enabled", "activating")], horloge_pas=600)
    assert bandeau is not None
    assert "banner-message-enable=true" in bandeau
    assert "NON TERMINEE" in bandeau and "Ctrl+Alt+F3" in bandeau


# ── Suivi de l'installeur (webhook subiquity) ─────────────────────────────────

def test_l_autoinstall_envoie_ses_etapes_a_osiris():
    profile = Profile(name="t", os="ubuntu", machine_type="workstation")
    contenu = main.jinja_env.get_template("user-data.j2").render(
        machine=SimpleNamespace(hostname="PCWSTEST01", password_hash="$6$x$y"),
        chiffrer=False, cle_provisoire="", profile=profile, ssh_pubkey="", packages=[],
        mac="525400000001", osiris_url="https://osiris.test",
        status_url="https://osiris.test/machines/525400000001/status")
    rapport = yaml.safe_load(contenu)["autoinstall"]["reporting"]["osiris"]
    assert rapport == {"type": "webhook", "level": "INFO",
                       "endpoint": "https://osiris.test/machines/525400000001/installeur"}


# Descriptions réellement reçues de l'installeur de PCWS116 (01/12), dans l'ordre.
_VRAI_PASSAGE = [
    "curl -sf -X POST 'http://osiris/machines/x/status?status=deploying' || true",
    "NEW enp0s31f6", "CHANGE enp0s31f6", "restricted=False", "curtin command apt-config",
    "configuring apt", "curtin command in-target", "installing system",
    "executing curtin install initial step", "executing curtin install partitioning step",
    "curtin command block-meta", "configuring partition: partition-0", "configuring dm_crypt: dm_crypt-0",
    "executing curtin install extract step", "acquiring and extracting image from cp:///tmp/x/mount",
    "executing curtin install curthooks step", "installing missing packages", "installing kernel",
    "configuring target system bootloader", "installing grub to target devices",
    "final system configuration", "calculating extra packages to install",
    "installing ubuntu-desktop-minimal", "retrieving ubuntu-desktop-minimal",
    "unpacking ubuntu-desktop-minimal", "installing language-pack-fr", "installing language-pack-gnome-fr",
    "installing cryptsetup", "installing systemd-cryptsetup", "installing tpm2-tools",
    "configuring cloud-init", "downloading and installing security updates",
    "restoring apt configuration", "chmod 700 /target/usr/local/bin/osiris-firstboot.sh", "mode=REBOOT",
]


def test_le_vrai_passage_de_l_installeur_se_resume_en_quelques_etapes():
    lignes = []
    for d in _VRAI_PASSAGE:
        l = main._ligne_installeur({"event_type": "start", "name": "subiquity/Install/x", "description": d})
        if l and (not lignes or lignes[-1] != l):
            lignes.append(l)
    assert [l.removeprefix("Installeur : ") for l in lignes] == [
        "debut de l'installation du systeme",
        "partitionnement et chiffrement du disque",
        "copie du systeme sur le disque",
        "configuration du systeme installe",
        "installation du noyau",
        "installation du chargeur de demarrage",
        "configuration finale",
        "installation du bureau Ubuntu (environ 6 min)",
        "installation des traductions",
        "outils de chiffrement du disque",
        "mises a jour de securite (quelques minutes)",
    ]


def test_un_echec_de_l_installeur_passe_toujours():
    assert main._ligne_installeur({"event_type": "finish", "name": "cmd-install/stage-extract",
                                   "result": "FAIL", "description": "acquiring and extracting image"}) \
        == "Installeur : ECHEC - acquiring and extracting image"
    assert main._ligne_installeur({"event_type": "finish", "name": "subiquity/Install/install",
                                   "result": "SUCCESS", "description": "installing system"}) is None


def test_les_etapes_de_l_installeur_arrivent_dans_le_journal_sans_doublon(client, admin_token, clean_db):
    from sqlmodel import Session
    from models import Machine, engine
    mac = "aabbccddee77"
    with Session(engine) as s:
        s.add(Machine(mac=mac, hostname="PC-77", client="c", os="ubuntu", status="deploying",
                      password_hash="$6$x"))
        s.commit()
    ev = {"event_type": "start", "name": "subiquity/Install/install/run_curtin_step",
          "description": "executing curtin install extract step", "origin": "curtin"}
    for _ in range(2):
        assert client.post(f"/machines/{mac}/installeur", json=ev).status_code == 200
    client.post(f"/machines/{mac}/installeur", json={"event_type": "log", "name": "x"})
    client.post(f"/machines/{mac}/installeur", content=b"pas du json")
    logs = client.get(f"/machines/{mac}/logs", headers={"Authorization": f"Bearer {admin_token}"}).json()["logs"]
    lignes = [l for l in logs if "Installeur" in l]
    assert len(lignes) == 1 and lignes[0].endswith("Installeur : copie du systeme sur le disque")


def test_installeur_d_une_machine_inconnue_ignore(client, clean_db):
    r = client.post("/machines/aabbccddee66/installeur",
                    json={"event_type": "start", "name": "subiquity/a", "description": "b"})
    assert r.status_code == 200


def test_le_journal_est_horodate_a_l_heure_locale(monkeypatch):
    """En UTC, le journal avait une heure de retard sur la montre (01/12)."""
    import time
    from datetime import datetime
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    try:
        assert main._stamp("x") == f"[{datetime.now().strftime('%H:%M:%S')}] x"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
