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
            "bitlocker_pin": bitlocker_pin, "laps_rotation_days": 30,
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


# ── 04/12, suite : LAPS en échec ⇒ PC ouvert seul sur osiris-admin ────────────

def test_la_connexion_automatique_est_coupee_meme_si_osiris_admin_reste():
    script = _rendre(bitlocker_pin=True)
    coupure = 'Set-ItemProperty    -Path $winlogon -Name AutoAdminLogon -Value "0"'
    assert script.count(coupure) == 1
    garde = script.index("if ($script:localAdminReady) {\n    try {\n        $cleanup")
    # Avant le garde-fou, donc hors de lui : exécutée que LAPS ait réussi ou non.
    assert script.index(coupure) < garde
    assert script.index('Remove-ItemProperty -Path $winlogon -Name DefaultPassword') < garde


def test_l_envoi_du_mot_de_passe_laps_insiste_au_premier_demarrage_et_en_rotation():
    script = _rendre(bitlocker_pin=False)
    rotation = script[script.index("$lapsScript = @'"):]
    premier = script[script.index("Generation du mot de passe administrateur local"):script.index("$lapsScript = @'")]
    for partie in (premier, rotation):
        assert "$attentes = @(5, 10, 15, 30, 30, 60, 60, 120, 120, 150)" in partie
        # Un refus d'OSIRIS (4xx) arrête tout de suite : réessayer n'y changerait rien.
        assert "($code -ge 400 -and $code -lt 500) -or $i -ge $attentes.Count" in partie
        assert "Start-Sleep -Seconds $attentes[$i]" in partie
    # L'étape n'est validée qu'une fois le mot de passe reçu par OSIRIS.
    assert premier.index('Write-Log "Mot de passe LAPS sauvegarde dans OSIRIS"') \
        < premier.index("$script:localAdminReady = $true\n    Set-EtapeFaite \"laps\"")
