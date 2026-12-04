# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""OSIRIS annonçait « Installé : VLC » sur une machine où apt venait d'échouer.

Constaté le 2026-08-20 en déployant sur un VLAN de Site-A sans route vers les
dépôts : le journal affichait fièrement « Installe : VLC » trois secondes après
« Installation des applications via apt... ». Le `_log` suivait l'appel à
`apt-get install` sans jamais regarder son code de retour.

Et rien ne rattrapait ce mensonge : le smoke test censé vérifier la présence des
paquets bouclait sur `ubuntu_packages`, une variable qu'aucun appelant n'a jamais
passée au gabarit. Le contrôle ne s'est donc **jamais** exécuté, sur aucune
machine, depuis qu'il existe. Les deux défauts se couvraient l'un l'autre : le
compte rendu mentait, et le seul garde-fou était mort-né.
"""
from pathlib import Path

import pytest

import main


class _App:
    """Une application Linux telle que le gabarit la consomme."""
    def __init__(self, name="VLC", apt_package="vlc"):
        self.name = name
        self.apt_package = apt_package
        self.linux_post_install = ""


def _script(apps):
    return main._firstboot_linux_content(
        hostname="srv-paquets", mac="aabbccddeeff", ou="",
        profile_ctx={"os": "ubuntu", "default_user": "humains", "join_domain": False,
                     "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0},
        linux_apps=apps, zabbix=None, osiris_url="http://osiris.test",
    )


@pytest.fixture
def script():
    return _script([_App()])


# Depuis le 01/12, chaque logiciel passe par `_apt_logiciel` (délai maximal
# compris). Son COMPORTEMENT — « Installe » seulement si apt a réussi, échec
# nommé avec ses paquets, déploiement qui continue — est vérifié en l'exécutant
# avec une doublure d'apt-get dans test_catalogue_linux.py. Ici : que le
# catalogue passe bien par elle, et qu'elle ne contient ni annonce
# inconditionnelle ni sortie du script.

def test_le_catalogue_passe_par_l_installation_controlee(script):
    bloc = script.split("Logiciels du catalogue : preparation des depots")[1]
    assert "_apt_logiciel 'VLC' vlc" in bloc
    assert "apt-get install -y vlc" not in bloc, "plus d'appel nu, sans contrôle ni délai"


def test_l_installation_controlee_ne_ment_ni_ne_sort(script):
    fonction = script[script.index("_apt_logiciel() {"):]
    fonction = fonction[:fonction.index("\n}\n")]
    assert '0)       _log "Installe : $_nom"' in fonction
    assert '_log "ECHEC : $_nom ($*) non installe"' in fonction
    assert "exit" not in fonction


def test_la_presence_des_paquets_est_reellement_verifiee(script):
    """Le garde-fou mort-né : il bouclait sur une variable jamais fournie."""
    assert 'dpkg -s vlc' in script, \
        "la présence du paquet doit être vérifiée sur la machine"
    assert '_add_test "Logiciel : VLC"' in script


def test_le_gabarit_ne_boucle_plus_sur_une_variable_fantome():
    """Contrôle sur la SOURCE du gabarit, pas sur le script rendu : c'est là que
    vivait le défaut. `ubuntu_packages` n'était passé par aucun appelant, donc le
    bloc entier était silencieusement sauté à chaque rendu."""
    gabarit = (Path(main.__file__).parent / "templates"
               / "firstboot-ubuntu.sh.j2").read_text(encoding="utf-8")

    assert "{% if ubuntu_packages %}" not in gabarit
    assert "{% for pkg in ubuntu_packages %}" not in gabarit


def test_le_controle_de_paquet_apparait_bien_dans_les_smoke_tests(script):
    """Il doit être rendu dans la section des smoke tests, pas ailleurs."""
    smoke = script.split("Smoke tests post-deploiement")[1]
    assert '_add_test "Logiciel : VLC"' in smoke


def test_aucun_controle_de_paquet_quand_le_profil_nen_demande_aucun():
    """Un profil sans application ne doit pas produire de contrôle vide."""
    script = _script([])
    assert '_add_test "Logiciel' not in script
