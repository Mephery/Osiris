# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Agent GLPI posé d'office sur chaque poste (02/12, inventaire 27001).

L'étiquette de l'organisation range la machine dans l'entité du client (règle
d'affectation générique de GLPI). Sans étiquette, la machine tombe dans l'entité
par défaut ET y reste : une fiche existante ne change pas d'entité. D'où deux
invariants verrouillés ici : l'étiquette part dès le PREMIER inventaire, et
l'application du catalogue (qui inventoriait sans étiquette) est écartée.
"""
import subprocess
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

import main

SERVEUR = "https://glpi.example.com/front/inventory.php"
GLPI = {"server": SERVEUR, "tag": "pleiade", "version": "1.21"}


@pytest.mark.parametrize("v", ["pleiade", "orion-nord-clae", "vega", ""])
def test_etiquettes_acceptees(v):
    assert main.normaliser_etiquette_glpi(f" {v} ") == v


@pytest.mark.parametrize("v", ["Pleiade", "acme connexion", "a;reboot", "-x", "é"])
def test_etiquettes_refusees(v):
    with pytest.raises(ValueError):
        main.normaliser_etiquette_glpi(v)


def test_contexte_selon_serveur_et_type(monkeypatch):
    org = SimpleNamespace(glpi_tag="vega")
    monkeypatch.delenv("GLPI_SERVER_URL", raising=False)
    assert main._glpi_context(org, True) is None              # pas de serveur : rien
    monkeypatch.setenv("GLPI_SERVER_URL", SERVEUR)
    assert main._glpi_context(org, True) == {"server": SERVEUR, "tag": "vega", "version": "1.21"}
    assert main._glpi_context(org, False) is None             # serveur : inventorié ailleurs
    assert main._glpi_context(None, True)["tag"] == ""
    monkeypatch.setenv("GLPI_SERVER_URL", 'https://x/"; rm -rf /')
    assert main._glpi_context(org, True) is None              # jamais gravé tel quel


def test_l_etiquette_se_regle_sur_l_organisation(client, admin_token, clean_db):
    h = {"Authorization": f"Bearer {admin_token}"}
    org = client.post("/organizations", json={"name": "Pléiade", "slug": "pleiade"}, headers=h).json()
    r = client.patch(f"/organizations/{org['id']}", json={"glpi_tag": "pleiade"}, headers=h)
    assert r.status_code == 200 and r.json()["glpi_tag"] == "pleiade"
    assert client.patch(f"/organizations/{org['id']}", json={"glpi_tag": "Pleiade"}, headers=h).status_code == 400


# ── Ubuntu ────────────────────────────────────────────────────────────────────

def _ubuntu(glpi, apps=()):
    ctx = {"os": "ubuntu", "default_user": "osiris", "machine_type": "workstation",
           "join_domain": False, "app_ids": "", "tv_suffix": "", "vm_data_disk_gb": 0,
           "set_root_password": True}
    return main._firstboot_linux_content(
        hostname="PCWSTEST01", mac="525400000001", ou="", profile_ctx=ctx,
        linux_apps=list(apps), zabbix=None, osiris_url="http://osiris.test",
        poste_physique=True, glpi=glpi)


def test_ubuntu_pose_l_agent_avec_l_etiquette_des_le_premier_inventaire():
    s = _ubuntu(GLPI)
    bloc = s[s.index("# ── Inventaire GLPI"):s.index("# ── Docker : acces reserve")]
    assert "glpi-agent_1.21-1_all.deb" in bloc
    assert bloc.index("printf 'tag = %s\\n' 'pleiade'") < bloc.index("glpi-agent --force")
    assert "printf 'no-httpd = 1\\n'" in bloc
    assert '_add_test "Inventaire GLPI" true "etiquette pleiade"' in s
    assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0


def test_ubuntu_l_application_du_catalogue_est_ecartee():
    agent = SimpleNamespace(id=60, name="Agent GLPI", apt_package="glpi-agent", linux_source="deb",
                            linux_repo="https://x/glpi-agent_1.21-1_all.deb", linux_repo_key="",
                            snap_classic=False, linux_post_install="glpi-agent --force", linux_user_script="")
    assert "/tmp/osiris-app-60.deb" not in _ubuntu(GLPI, [agent])
    assert "/tmp/osiris-app-60.deb" in _ubuntu(None, [agent])   # sans serveur : inchangé


def test_ubuntu_sans_etiquette_le_dit():
    s = _ubuntu({**GLPI, "tag": ""})
    assert "tag = " not in s
    assert "organisation sans etiquette GLPI" in s


def test_ubuntu_sans_serveur_rien():
    assert "Inventaire GLPI" not in _ubuntu(None)


# ── Windows ───────────────────────────────────────────────────────────────────

def _windows(glpi):
    env = Environment(loader=FileSystemLoader("templates"), trim_blocks=True,
                      lstrip_blocks=True, autoescape=False)
    return env.get_template("firstboot-windows.ps1.j2").render(
        machine=type("M", (), {"hostname": "X", "mac": "aabbccddeeff", "ou": "", "post_script": ""})(),
        profile={"locale": "fr-FR", "keyboard": "fr", "timezone": "Europe/Paris", "join_domain": False,
                 "domain": "", "domain_join_user": "", "domain_join_password": "",
                 "enable_bitlocker": False, "bitlocker_pin": False, "laps_rotation_days": 0,
                 "network_drives": "", "printers": "", "post_script": "", "wifi_ssid": "",
                 "wifi_password": "", "default_user": "osiris", "machine_type": "workstation"},
        tv_password="", win_apps=[], osiris_url="http://osiris", osiris_ip="10.0.0.1",
        bios_password="", forced_mac="", glpi=glpi)


def test_windows_msi_en_service_avec_etiquette_et_sans_serveur_web():
    s = _windows(GLPI)
    assert "GLPI-Agent-1.21-x64.msi" in s
    assert f'"SERVER=`"{SERVEUR}`""' in s
    assert '"TAG=pleiade"' in s
    for p in ('"EXECMODE=1"', '"RUNNOW=1"', '"NO_HTTPD=1"', '"/quiet"'):
        assert p in s
    assert 'Add-SmokeTest "Inventaire GLPI"' in s


def test_windows_sans_etiquette_le_dit_et_sans_serveur_rien():
    s = _windows({**GLPI, "tag": ""})
    assert "TAG=" not in s and "organisation sans etiquette GLPI" in s
    assert "glpi" not in _windows(None).lower().replace("$script:", "")


def test_l_etiquette_du_profil_l_emporte(monkeypatch):
    """Orion : un domaine, deux entités GLPI — une étiquette par profil."""
    monkeypatch.setenv("GLPI_SERVER_URL", SERVEUR)
    org = SimpleNamespace(glpi_tag="orion")
    assert main._glpi_context(org, True, SimpleNamespace(glpi_tag="orion-sud"))["tag"] == "orion-sud"
    assert main._glpi_context(org, True, SimpleNamespace(glpi_tag=""))["tag"] == "orion"


def test_l_etiquette_du_profil_est_validee(client, admin_token, clean_db):
    h = {"Authorization": f"Bearer {admin_token}"}
    p = client.post("/profiles", json={"name": "Orion Occitanie", "os": "windows",
                                       "glpi_tag": "orion-sud"}, headers=h)
    assert p.status_code == 201 and p.json()["glpi_tag"] == "orion-sud"
    assert client.patch(f"/profiles/{p.json()['id']}", json={"glpi_tag": "Orion"}, headers=h).status_code == 400
    assert client.post("/profiles", json={"name": "x", "os": "windows", "glpi_tag": "a b"}, headers=h).status_code == 400
