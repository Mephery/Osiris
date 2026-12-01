# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Écran d'installation Windows (01/12) : « personne ne lit notre gentil terminal ».

Le premier démarrage écrit son état dans ecran.json ; une fenêtre plein écran
(processus séparé) le relit. Ces tests verrouillent le contrat entre les deux.
La fenêtre elle-même (WPF) ne tourne que sous Windows.
"""
import re
import sys

sys.path.insert(0, "tests")
from test_premier_demarrage_reprise import _app, _rendre  # noqa: E402

APPS = [_app(id=1, name="Google Chrome", winget_id="Google.Chrome"),
        _app(id=2, name="Notepad++ l'editeur", winget_id="Notepad++.Notepad++")]


def _etapes(s):
    return re.findall(r'^Set-Etape "(.*)"$', s, flags=re.MULTILINE)


def test_les_etapes_sont_dans_l_ordre_et_le_total_lu_dans_le_script():
    s = _rendre(APPS, bitlocker=True)
    assert _etapes(s) == [
        "Pr&#233;paration (r&#233;seau, inventaire, nom)",
        "Administrateur local",
        "Chiffrement du disque (BitLocker)",
        "Logiciels (2)",
        "Configuration (TeamViewer, r&#233;seau, scripts)",
        "V&#233;rifications finales",
        "Finalisation",
    ]
    # Le total est compté dans le fichier lui-même, avec ce même motif.
    assert "-Pattern '^Set-Etape '" in s
    # Set-EtapeFaite (témoin de reprise) ne doit pas être compté comme une étape.
    assert all(not e.startswith("Faite") for e in _etapes(s))


def test_l_ecran_est_pose_avant_toute_etape_et_avant_l_attente_du_secteur():
    s = _rendre(APPS)
    assert s.index("$ecranScript = @'") < s.index('Set-Etape "Pr&#233;paration')
    assert s.index("function Set-Alerte") < s.index('Wait-Secteur "debut du premier demarrage"')


def test_la_batterie_s_affiche_en_alerte_puis_disparait():
    s = _rendre(APPS)
    attente = s[s.index("function Wait-Secteur($etape) {"):s.index('Wait-Secteur "debut du premier demarrage"')]
    assert 'Set-Alerte "Branchez le chargeur.' in attente
    assert attente.index("Set-Alerte") < attente.index("while (Test-SurBatterie)") < attente.index("Clear-Alerte")


def test_chaque_logiciel_est_annonce_avec_son_nom():
    s = _rendre(APPS)
    assert "\"Google.Chrome\" = 'Google Chrome'" in s
    assert "\"Notepad++.Notepad++\" = 'Notepad++ l''editeur'" in s   # apostrophe doublée
    boucle = s[s.index("foreach ($appId in $apps) {"):]
    assert boucle.index("Set-Detail") < boucle.index("Install-WingetApp $appId")


def test_avec_pin_le_poste_redemarre_seul_sur_la_saisie_du_pin():
    """Décision du 01/12 : le message « redémarrez » n'était jamais vu, la
    session s'étant verrouillée (stratégie du domaine)."""
    s = _rendre(APPS, bitlocker=True)
    fin = s[s.index("$finTexte ="):]
    ligne = next(l for l in fin.splitlines() if l.startswith("Set-Fin "))
    assert "le code PIN BitLocker sera demand&#233;" in ligne
    pin = fin[fin.index("Write-Log \"Deploiement termine - redemarrage final (le PIN BitLocker"):]
    assert pin.index("Start-Sleep -Seconds 10") < pin.index("Restart-Computer -Force")
    assert "Redemarrage manuel requis" not in s


def test_l_ecran_empeche_veille_et_verrouillage():
    s = _rendre(APPS)
    assert 'SetThreadExecutionState([uint32]"0x80000003")' in s


def test_l_etape_1_est_redite_quand_la_mac_est_connue():
    s = _rendre(APPS)
    apres = s[s.index("$script:_mac = $mac\n"):]
    assert apres.index("if ($script:etapeN -ge 1)") < 400


def test_sans_redemarrage_prevu_l_ecran_se_ferme_seul():
    s = _rendre(APPS, bitlocker=False)
    fin = s[s.index("$finTexte ="):]
    assert 'if ($script:localAdminReady -or $script:redemarrageRequis) {' in fin
    assert 'Set-Fin "$finTexte." ($script:smokeKo -gt 0) $true' in fin


def test_un_controle_en_echec_se_voit_a_la_fin():
    s = _rendre(APPS)
    assert "$script:smokeKo = @($smokeTests | Where-Object { -not $_.ok }).Count" in s
    assert s.index("$script:smokeKo =") < s.index("$finTexte =")
    assert "contr&#244;le(s) en &#233;chec : pr&#233;venez le support" in s


def test_la_fenetre_ne_s_ouvre_que_dans_une_session_et_une_seule_fois():
    s = _rendre(APPS)
    assert "[Environment]::UserInteractive -and (Get-Process -Id $PID).SessionId -ne 0" in s
    assert 'Global\\OsirisEcranInstallation' in s
    assert "if (-not $script:fermable) { $e.Cancel = $true }" in s   # ni Alt+F4 ni clic


def test_une_application_deja_presente_n_est_pas_un_echec():
    """Office pose Teams : winget répondait « aucune mise à jour applicable »
    (0x8A15002B) et OSIRIS annonçait un échec, contredit par le contrôle final."""
    s = _rendre([_app(id=1, name="Teams", winget_id="Microsoft.Teams")])
    fn = s[s.index("function Install-WingetApp"):s.index('Wait-Secteur "avant l')]
    assert "@('0x8A15002B', '0x8A150061')" in fn
    bloc = fn[fn.index("@('0x8A15002B'"):fn.index("$diag = Get-WingetDiagnostic $code")]
    # Succès SEULEMENT si l'application est bien là.
    assert "list --id $appId -e" in bloc
    assert bloc.index("if ($LASTEXITCODE -eq 0)") < bloc.index("return $true")
