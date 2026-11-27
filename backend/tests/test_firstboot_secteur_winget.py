# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Premier démarrage Windows : chargeur obligatoire, winget qui insiste.

Le 25/11, un portable a fait son premier démarrage sur batterie, s'est coupé en
pleine installation des applications, et à la reprise winget refusait de
démarrer (0xC0000135). Plus largement, chaque application winget n'avait droit
qu'à un essai : un catalogue pas encore chargé ou un réseau lent faisait
échouer Chrome ou Office pour de bon.

La logique PowerShell elle-même est vérifiée hors dépôt avec pwsh et des
doublures (pas de Windows sous la main) ; ici on fige les invariants du rendu.
"""
from jinja2 import Environment, FileSystemLoader

from tests.test_premier_demarrage_reprise import _app, _rendre

CHROME = _app(id=1, name="Google Chrome", winget_id="Google.Chrome")


def _rendre_serveur(apps) -> str:
    env = Environment(loader=FileSystemLoader("templates"), trim_blocks=True,
                      lstrip_blocks=True, autoescape=False)
    profil = {
        "locale": "fr-FR", "keyboard": "fr", "timezone": "Europe/Paris",
        "join_domain": False, "domain": "", "domain_join_user": "",
        "domain_join_password": "", "enable_bitlocker": False, "bitlocker_pin": False,
        "laps_rotation_days": 0, "network_drives": "", "printers": "", "post_script": "",
        "wifi_ssid": "", "wifi_password": "", "default_user": "osiris",
        "machine_type": "server",
    }
    return env.get_template("firstboot-windows.ps1.j2").render(
        machine=type("M", (), {"hostname": "X", "mac": "aabbccddeeff", "ou": "",
                               "post_script": ""})(),
        profile=profil, tv_password="", win_apps=apps, osiris_url="http://osiris",
        osiris_ip="10.0.0.1", bios_password="", forced_mac="",
    )


# ── Secteur ───────────────────────────────────────────────────────────────────

def test_un_poste_attend_le_chargeur_avant_tout_le_reste():
    script = _rendre([CHROME])
    attente = script.index('Wait-Secteur "debut du premier demarrage"')
    # Avant le compteur de reprises : attendre le chargeur ne doit pas griller
    # une des 3 tentatives.
    assert attente < script.index("$tentative = 1")
    assert "BRANCHEZ LE CHARGEUR" in script


def test_le_chargeur_est_reverifie_avant_les_applications():
    script = _rendre([CHROME])
    assert script.index('Wait-Secteur "avant l\'installation des applications"') \
        < script.index("Install-WingetApp $appId 3")


def test_un_serveur_n_attend_jamais_de_chargeur():
    script = _rendre_serveur([CHROME])
    assert "Test-SurBatterie" not in script
    # La fonction existe quand même (vide) : l'appel avant les applications reste valide.
    assert "function Wait-Secteur($etape) { }" in script


# ── winget ────────────────────────────────────────────────────────────────────

def test_winget_doit_repondre_avant_d_installer():
    script = _rendre([CHROME])
    assert "& $exe --version" in script
    assert script.index("$script:wingetExe = Initialize-Winget") \
        < script.index("Install-WingetApp $appId 3")


def test_les_echecs_passagers_sont_retentes_puis_ont_une_seconde_chance():
    script = _rendre([CHROME])
    assert "Install-WingetApp $appId 3" in script
    assert "Install-WingetApp $appId 2" in script            # seconde chance
    assert script.index("Seconde chance winget") < script.index("Smoke tests post-deploiement")


def test_le_controle_d_empreinte_n_est_jamais_contourne():
    # Une empreinte qui ne correspond pas = installeur différent de celui vérifié :
    # on attend que le catalogue suive, on ne force pas.
    assert "--ignore-security-hash" not in _rendre([CHROME])


def test_une_application_deja_installee_n_est_pas_rejouee_a_la_reprise():
    script = _rendre([CHROME])
    assert 'Test-EtapeFaite "winget-$appId"' in script
    assert 'Set-EtapeFaite "winget-$appId"' in script


def test_l_echec_est_explique_et_non_plus_un_code_brut():
    script = _rendre([CHROME])
    assert "ECHEC (code $LASTEXITCODE)" not in script
    assert "'0x8A150011'" in script and "'0xC0000135'" in script


def test_sans_application_winget_on_ne_reveille_pas_winget():
    from tests.test_premier_demarrage_reprise import WS
    script = _rendre([WS])
    assert "if ($apps.Count -gt 0) {" in script
