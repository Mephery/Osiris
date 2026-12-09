# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""État d'OSIRIS : le serveur se contrôle lui-même (page admin, voyant, diagnostic).

systemd et le disque sont simulés : on vérifie ce que chaque situation DONNE à
l'écran (état, et quoi faire), et que le diagnostic ne laisse sortir aucun secret.
"""
import json
from collections import namedtuple

import pytest
from sqlmodel import Session, select

import etat
import main
import zabbix
from models import AuditLog, DeployLogLine, Machine, engine

MAINTENANT = 1_800_000_000.0


class FauxSystemd:
    """`systemctl show` simulé : {unité: {propriété: valeur}}."""
    def __init__(self, unites):
        self.unites = unites

    def __call__(self, *args):
        noms = [a[2:] for a in args if a.startswith("-p")]
        props = self.unites.get(args[-1], {"LoadState": "not-found"})
        return "".join(f"{n}={props.get(n, '')}\n" for n in noms)


def _systemd(monkeypatch, unites):
    monkeypatch.setattr(etat, "_systemctl", FauxSystemd(unites))


def _par_libelle(points):
    return {p["libelle"]: p for p in points}


# ── Services ──────────────────────────────────────────────────────────────────

def test_services(monkeypatch):
    _systemd(monkeypatch, {
        "postgresql.service": {"ActiveState": "active", "LoadState": "loaded"},
        "redis-server.service": {"ActiveState": "active", "LoadState": "loaded"},
        "osiris-worker.service": {"ActiveState": "failed", "LoadState": "loaded"},
        "caddy.service": {"ActiveState": "active", "LoadState": "loaded"},
        "dnsmasq.service": {"ActiveState": "active", "UnitFileState": "disabled"},
    })
    pts = _par_libelle(etat.services(base_ok=True))
    worker = pts["Tâches de fond (images, pilotes, captures)"]
    assert worker["etat"] == "echec" and "systemctl restart osiris-worker" in worker["conseil"]
    assert pts["Base de données (PostgreSQL)"]["etat"] == "ok"
    # dnsmasq désactivé = mode « manager seul » : pas un point du tout
    assert not any("dnsmasq" in l for l in pts)


def test_dnsmasq_compte_seulement_en_tout_en_un(monkeypatch):
    _systemd(monkeypatch, {"dnsmasq.service": {"ActiveState": "inactive", "UnitFileState": "enabled"}})
    p = [x for x in etat.services(True) if "dnsmasq" in x["libelle"]][0]
    assert p["etat"] == "echec" and "démarrer sur le réseau" in p["detail"]


def test_service_absent_et_base_injoignable(monkeypatch):
    _systemd(monkeypatch, {})
    pts = etat.services(base_ok=False)
    assert pts[0]["libelle"] == "Connexion à la base" and pts[0]["etat"] == "echec"
    assert all(p["etat"] == "echec" for p in pts)


# ── Sauvegarde ────────────────────────────────────────────────────────────────

@pytest.fixture
def chemins(tmp_path, monkeypatch):
    monkeypatch.setattr(etat, "FICHIER_CLE", tmp_path / "cle-a-l-abri")
    monkeypatch.setattr(etat, "SAUVEGARDES", tmp_path / "absent")
    return tmp_path


def _sauvegardes(monkeypatch, backup, repetition, programmees=True):
    t = "enabled" if programmees else "disabled"
    _systemd(monkeypatch, {
        "osiris-backup.timer": {"UnitFileState": t},
        "osiris-repetition.timer": {"UnitFileState": t},
        "osiris-backup.service": {"LoadState": "loaded", **backup},
        "osiris-repetition.service": {"LoadState": "loaded", **repetition},
    })


def test_sauvegarde_recente_et_cle_a_l_abri(monkeypatch, chemins):
    (chemins / "cle-a-l-abri").write_text("2026-12-05")
    _sauvegardes(monkeypatch,
                 {"Result": "success", "ExecMainExitTimestamp": f"@{int(MAINTENANT - 8 * 3600)}"},
                 {"Result": "success", "ExecMainExitTimestamp": f"@{int(MAINTENANT - 2 * 86400)}"})
    pts = _par_libelle(etat.sauvegarde(MAINTENANT))
    assert pts["Sauvegarde de la nuit"]["etat"] == "ok" and "8 h" in pts["Sauvegarde de la nuit"]["detail"]
    assert pts["Répétition de restauration (dimanche)"]["etat"] == "ok"
    assert pts["Clé de chiffrement à l'abri"]["etat"] == "ok" and "2026-12-05" in pts["Clé de chiffrement à l'abri"]["detail"]
    assert "Programmation" not in pts


@pytest.mark.parametrize("backup,attendu", [
    ({"Result": "exit-code", "ExecMainExitTimestamp": f"@{int(MAINTENANT - 3600)}"}, "echec"),   # échouée
    ({"Result": "success", "ExecMainExitTimestamp": f"@{int(MAINTENANT - 40 * 3600)}"}, "echec"),  # trop vieille
    ({"Result": "success", "ExecMainExitTimestamp": ""}, "attention"),                             # jamais passée
])
def test_sauvegarde_en_defaut(monkeypatch, chemins, backup, attendu):
    _sauvegardes(monkeypatch, backup, {"Result": "success", "ExecMainExitTimestamp": ""})
    p = _par_libelle(etat.sauvegarde(MAINTENANT))["Sauvegarde de la nuit"]
    assert p["etat"] == attendu and "osiris-backup" in p["conseil"]


def test_cle_jamais_a_l_abri_et_sauvegardes_sur_le_disque_systeme(monkeypatch, chemins):
    (chemins / "backup").mkdir()
    monkeypatch.setattr(etat, "SAUVEGARDES", chemins / "backup")      # dossier, pas un point de montage
    _sauvegardes(monkeypatch, {}, {}, programmees=False)
    pts = _par_libelle(etat.sauvegarde(MAINTENANT))
    assert pts["Clé de chiffrement à l'abri"]["etat"] == "attention"
    assert "cle-a-l-abri" in pts["Clé de chiffrement à l'abri"]["conseil"]
    assert pts["Volume des sauvegardes"]["etat"] == "attention"
    assert pts["Programmation"]["etat"] == "echec"


# ── Disque ────────────────────────────────────────────────────────────────────

Usage = namedtuple("Usage", "total used free")


def test_disques_un_point_par_systeme_de_fichiers_et_seuils(monkeypatch, tmp_path):
    a, b = tmp_path / "a", tmp_path / "a" / "meme-disque"
    b.mkdir(parents=True)
    monkeypatch.setattr(etat, "DISQUES", (("Système", str(a)), ("Images", str(b)), ("Absent", "/nexiste/pas")))
    pts = etat.disques(lambda c: Usage(100 * 1024 ** 3, 96 * 1024 ** 3, 4 * 1024 ** 3))
    assert len(pts) == 1 and pts[0]["libelle"] == "Système, images"
    assert pts[0]["etat"] == "echec" and "4 Go libres" in pts[0]["detail"]
    assert etat.disques(lambda c: Usage(100, 90, 10))[0]["etat"] == "attention"
    assert etat.disques(lambda c: Usage(100, 50, 50))[0]["etat"] == "ok"


# ── HTTPS, intégrations, résumé ───────────────────────────────────────────────

def test_https():
    assert etat.https("", "", None)[0]["etat"] == "info"
    ko = lambda v, ip, delai: [{"libelle": "OSIRIS joignable en HTTPS", "etat": "echec", "detail": "rien"}]
    assert etat.https("https://o.example.com", "192.0.2.1", ko)[0]["etat"] == "echec"
    bientot = lambda v, ip, delai: [{"libelle": "Certificat", "etat": "attention", "detail": "expire dans 3 jour(s)"}]
    assert etat.https("https://o.example.com", "192.0.2.1", bientot)[0]["etat"] == "attention"


def test_ce_qui_n_est_pas_configure_n_allume_pas_le_voyant():
    pts = etat.integrations(False, "")
    assert {p["etat"] for p in pts} == {"info"}
    assert etat.resumer(pts) == {"echec": 0, "attention": 0}


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def etat_simule(monkeypatch):
    """Un état fixe, compté : la collecte réelle lancerait systemctl."""
    appels = []

    def collecter():
        appels.append(1)
        return [etat.point("Sauvegarde", "Sauvegarde de la nuit", "echec", "Échouée.", "journalctl -u osiris-backup"),
                etat.point("Disque", "Système", "attention", "8 % libres", "", ),
                etat.point("Intégrations", "Inventaire GLPI", "info")]
    monkeypatch.setattr(main, "_collecter_etat", collecter)
    etat.vider_cache()
    yield appels
    etat.vider_cache()


def test_page_reservee_aux_admins_et_gardee_une_minute(client, admin_headers, technician_headers, etat_simule):
    assert client.get("/etat", headers=technician_headers).status_code == 403
    r = client.get("/etat", headers=admin_headers).json()
    assert r["resume"] == {"echec": 1, "attention": 1} and len(r["points"]) == 3
    client.get("/etat", headers=admin_headers)
    assert len(etat_simule) == 1                                 # gardé en cache
    client.get("/etat?actualiser=true", headers=admin_headers)
    assert len(etat_simule) == 2                                 # « Actualiser » relit


def test_voyant_pour_tous_sans_detail(client, technician_headers, etat_simule):
    r = client.get("/etat/resume", headers=technician_headers)
    assert r.status_code == 200
    assert r.json()["resume"] == {"echec": 1, "attention": 1} and "points" not in r.json()
    assert client.get("/etat/resume").status_code == 401


def test_diagnostic_sans_secret(client, admin_headers, technician_headers, etat_simule, monkeypatch):
    client.put("/reglages/zabbix", headers=admin_headers, json={"valeurs": {"ZABBIX_API_TOKEN": "jeton-zabbix-secret"}})
    with Session(engine) as s:
        s.add(Machine(mac="aa:bb:cc:00:00:01", hostname="PC-ECHEC", client="Acme", os="windows", status="failed"))
        for ligne in ("Étape 3 : jonction au domaine",
                      "curl -H 'Authorization: Bearer abc.def.ghi' https://osiris",
                      "password=MotDePasse123 user=admin",
                      "clé osiris_sk_0123456789abcdef utilisée",
                      "ERREUR : 0x52e"):
            s.add(DeployLogLine(mac="aa:bb:cc:00:00:01", run=1, line=ligne))
        s.commit()

    assert client.get("/etat/diagnostic", headers=technician_headers).status_code == 403
    r = client.get("/etat/diagnostic", headers=admin_headers)
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="osiris-diagnostic-')
    texte = r.text
    for secret in ("jeton-zabbix-secret", "abc.def.ghi", "MotDePasse123", "osiris_sk_0123456789abcdef"):
        assert secret not in texte, secret
    corps = json.loads(texte)
    journal = corps["machines_en_echec"][0]["journal"]
    assert journal[0] == "Étape 3 : jonction au domaine" and journal[-1] == "ERREUR : 0x52e"   # ordre gardé
    assert "[masqué]" in journal[2]
    assert corps["etat"]["resume"]["echec"] == 1
    assert "installer-manager.sh diagnostic" in corps["a_completer"]
    with Session(engine) as s:
        assert s.exec(select(AuditLog).where(AuditLog.action == "diagnostic_exporte")).first()


@pytest.mark.parametrize("ligne,attendu", [
    ("clé osiris_sk_abc123 utilisée", "clé osiris_sk_[masqué] utilisée"),
    ("Authorization: Bearer abc.def", "Authorization: Bearer [masqué]"),
    ("password=Secret1 user=admin", "password=[masqué] user=admin"),
    ("Jeton : xyz", "Jeton : [masqué]"),
    ("Étape 3 : jonction", "Étape 3 : jonction"),
])
def test_expurger(ligne, attendu):
    assert main._expurger(ligne) == attendu


def test_expurger_ne_masque_pas_le_dossier_courant_de_sudo():
    assert main._expurger("root : PWD=/opt/osiris ; USER=postgres") == "root : PWD=/opt/osiris ; USER=postgres"


def test_systemd_muet_ne_fait_pas_de_fausse_panne(monkeypatch, chemins):
    """Livraison du 07/12 : `systemctl` introuvable dans le PATH du service, et
    cinq services tournant annoncés « arrêtés ». Muet = inconnu, pas arrêté."""
    monkeypatch.setattr(etat, "_systemctl", lambda *a: "")
    pts = etat.services(base_ok=True) + etat.sauvegarde(MAINTENANT)
    assert not [p for p in pts if p["etat"] == "echec"]
    assert {p["detail"] for p in pts if p["libelle"] != "Connexion à la base"
            and p["libelle"] != "Clé de chiffrement à l'abri"} == {"État illisible depuis l'interface."}


def test_systemctl_appele_par_son_chemin_complet(monkeypatch):
    vu = []
    monkeypatch.setattr(etat.subprocess, "run", lambda cmd, **k: vu.append(cmd) or type("R", (), {"stdout": ""})())
    monkeypatch.setenv("PATH", "/opt/osiris/backend/venv/bin")
    etat._systemctl("show", "caddy.service")
    assert vu[0][0].startswith("/") and vu[0][0].endswith("systemctl")


# ── WinPE : les PC (boot.wim) d'un côté, les VM (ISO) de l'autre ─────────────

def _deploiement(tmp_path, monkeypatch, *, boot_wim, curl, winpe="absente", hyperviseurs=0):
    bw, cu = tmp_path / "boot.wim", tmp_path / "curl.exe"
    if boot_wim:
        bw.write_bytes(b"x")
    if curl:
        cu.write_bytes(b"x")
    monkeypatch.setattr(etat, "BOOT_WIM", bw)
    monkeypatch.setattr(etat, "CURL_PARTAGE", cu)
    return {p["libelle"]: p for p in etat.deploiement(winpe, 0, hyperviseurs)}


def test_sans_hyperviseur_l_iso_des_vm_ne_fait_pas_d_alerte(tmp_path, monkeypatch):
    points = _deploiement(tmp_path, monkeypatch, boot_wim=True, curl=True, winpe="absente", hyperviseurs=0)
    assert points["WinPE des PC"]["etat"] == "ok"
    assert "ISO WinPE des VM" not in points


def test_avec_hyperviseur_l_iso_absente_est_signalee(tmp_path, monkeypatch):
    points = _deploiement(tmp_path, monkeypatch, boot_wim=True, curl=True, winpe="absente", hyperviseurs=2)
    assert points["ISO WinPE des VM"]["etat"] == "echec"


def test_sans_boot_wim_ni_curl_les_pc_ne_s_installent_pas(tmp_path, monkeypatch):
    points = _deploiement(tmp_path, monkeypatch, boot_wim=False, curl=False)
    assert points["WinPE des PC"]["etat"] == "echec"
    assert points["Identification des PC (curl.exe)"]["etat"] == "echec"
    assert "non reconnue" in points["Identification des PC (curl.exe)"]["detail"]
