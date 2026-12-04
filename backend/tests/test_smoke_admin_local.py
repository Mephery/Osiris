# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""L'échec de l'étape LAPS doit se voir sur la fiche, pas seulement dans le journal.

Vu sur un poste dont l'horloge BIOS était fausse : l'étape « Administrateur
local » a échoué, osiris-admin a été conservé (garde-fou), mais le smoke test
est sorti « ok » et la dernière ligne du journal annonçait la suppression
d'osiris-admin, juste sous la ligne disant qu'il était conservé.
"""
from jinja2 import Environment, FileSystemLoader


def _rendre(bitlocker_pin: bool) -> str:
    env = Environment(loader=FileSystemLoader("templates"), trim_blocks=True,
                      lstrip_blocks=True, autoescape=False)
    return env.get_template("firstboot-windows.ps1.j2").render(
        machine=type("M", (), {"hostname": "X", "mac": "aabbccddeeff", "ou": ""})(),
        profile={
            "locale": "fr-FR", "keyboard": "fr", "timezone": "Europe/Paris",
            "join_domain": False, "domain": "", "domain_join_user": "",
            "domain_join_password": "", "enable_bitlocker": bitlocker_pin,
            "bitlocker_pin": bitlocker_pin, "laps_rotation_days": 0,
            "network_drives": "", "printers": "", "post_script": "",
            "wifi_ssid": "", "wifi_password": "", "default_user": "osiris",
            "machine_type": "workstation",
        },
        tv_password="", win_apps=[], osiris_url="http://osiris", osiris_ip="10.0.0.1",
        bios_password="", forced_mac="",
    )


def test_le_smoke_test_controle_l_admin_local():
    script = _rendre(bitlocker_pin=False)
    ligne = 'Add-SmokeTest "Administrateur local (LAPS)" $script:localAdminReady'
    assert ligne in script
    # Compté dans les échecs : il doit précéder le calcul de smokeKo.
    assert script.index(ligne) < script.index("$script:smokeKo =")


def test_la_fin_du_journal_ne_promet_plus_une_suppression_conservee():
    script = _rendre(bitlocker_pin=True)
    assert "osiris-admin supprime au demarrage)..." not in script
    assert "osiris-admin CONSERVE : LAPS en echec" in script
    assert "le PIN BitLocker sera demande, $sortAdmin)" in script
